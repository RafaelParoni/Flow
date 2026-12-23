"""Binary framing protocol for transferring clipboard data and control messages over TCP."""

from __future__ import annotations

import json
import os
import shutil
import socket
import struct
from pathlib import Path
from typing import Callable, Optional

MAGIC = b"FLOW"
VERSION = 2

TYPE_TEXT = 1
TYPE_FILES = 2
TYPE_IMAGE = 3
TYPE_HELLO = 4

CHUNK_SIZE = 64 * 1024  # 64 KB
HEADER_STRUCT = struct.Struct("!4sB16sBI")  # magic, version, sender_id(16B), msg_type, meta_len


class ProtocolError(Exception):
    """Raised when an incoming message is malformed or invalid."""


def encode_hello_identity(hostname: str, app_version: str) -> str:
    """Pack hostname and app version into a backwards-compatible hello string."""
    clean_host = (hostname or "").replace("\t", " ").strip()
    clean_ver = (app_version or "").replace("\t", "").strip()
    return f"{clean_host}\t{clean_ver}" if clean_ver else clean_host


def decode_hello_identity(raw: str) -> tuple[str, str]:
    """Unpack (hostname, app_version) from a hello string ('' if legacy client)."""
    text = str(raw or "")
    if "\t" in text:
        host, ver = text.split("\t", 1)
        return host.strip(), ver.strip()
    return text.strip(), ""


def recv_exact(sock: socket.socket, n: int) -> bytes:
    """Receive exactly n bytes from a socket or raise ProtocolError on EOF."""
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ProtocolError("Conexão encerrada inesperadamente durante leitura.")
        buf.extend(chunk)
    return bytes(buf)


def _sanitize_rel_path(rel_path: str) -> Path:
    """Validate a relative path from a peer to prevent path traversal."""
    p = Path(rel_path)
    if p.is_absolute() or ".." in p.parts:
        raise ProtocolError(f"Caminho inválido recebido: {rel_path!r}")
    cleaned_parts = [part for part in p.parts if part not in ("", ".")]
    if not cleaned_parts:
        raise ProtocolError(f"Caminho vazio recebido: {rel_path!r}")
    return Path(*cleaned_parts)


def collect_files_for_transfer(paths: list[str]) -> tuple[list[tuple[Path, str, int]], list[str]]:
    """Expand local file/directory paths into (files_to_send, empty_dirs)."""
    files_to_send: list[tuple[Path, str, int]] = []
    empty_dirs: list[str] = []
    used_top_names: set[str] = set()

    for raw in paths:
        p = Path(raw)
        if not p.exists():
            continue

        base_name = p.name
        if base_name in used_top_names:
            idx = 2
            stem = p.stem
            suffix = p.suffix
            while f"{stem}_{idx}{suffix}" in used_top_names:
                idx += 1
            base_name = f"{stem}_{idx}{suffix}"
        used_top_names.add(base_name)

        if p.is_file():
            files_to_send.append((p, base_name, p.stat().st_size))
        elif p.is_dir():
            has_entries = False
            for root, dirs, files in os.walk(p):
                root_path = Path(root)
                rel_from_root = root_path.relative_to(p)
                rel_prefix = Path(base_name) / rel_from_root

                if not dirs and not files:
                    empty_dirs.append(rel_prefix.as_posix())
                    has_entries = True
                for fname in files:
                    fpath = root_path / fname
                    if fpath.is_file():
                        rel_file = (rel_prefix / fname).as_posix()
                        files_to_send.append((fpath, rel_file, fpath.stat().st_size))
                        has_entries = True
            if not has_entries:
                empty_dirs.append(base_name)

    return files_to_send, empty_dirs


def send_hello(sock: socket.socket, sender_id: bytes, hostname: str) -> None:
    """Identify a Client to the Host on a persistent connection."""
    meta = json.dumps({"hostname": hostname}).encode("utf-8")
    header = HEADER_STRUCT.pack(MAGIC, VERSION, sender_id, TYPE_HELLO, len(meta))
    sock.sendall(header + meta)


def send_text(sock: socket.socket, sender_id: bytes, text: str) -> None:
    """Send a UTF-8 text clipboard payload over a connected TCP socket."""
    payload = text.encode("utf-8")
    meta = json.dumps({"size": len(payload)}).encode("utf-8")
    header = HEADER_STRUCT.pack(MAGIC, VERSION, sender_id, TYPE_TEXT, len(meta))
    sock.sendall(header)
    sock.sendall(meta)
    if payload:
        sock.sendall(payload)


def send_image(sock: socket.socket, sender_id: bytes, dib_bytes: bytes) -> None:
    """Send a raw CF_DIB image payload over a connected TCP socket."""
    meta = json.dumps({"size": len(dib_bytes)}).encode("utf-8")
    header = HEADER_STRUCT.pack(MAGIC, VERSION, sender_id, TYPE_IMAGE, len(meta))
    sock.sendall(header)
    sock.sendall(meta)
    view = memoryview(dib_bytes)
    offset = 0
    total = len(dib_bytes)
    while offset < total:
        end = min(offset + CHUNK_SIZE, total)
        sock.sendall(view[offset:end])
        offset = end


def send_files(
    sock: socket.socket,
    sender_id: bytes,
    paths: list[str],
    progress_cb: Optional[Callable[[str, int, int], None]] = None,
) -> list[str]:
    """Stream files and directories over a connected TCP socket."""
    files_to_send, empty_dirs = collect_files_for_transfer(paths)
    if not files_to_send and not empty_dirs:
        return []

    top_names: list[str] = []
    seen_top: set[str] = set()
    for _, rel, _ in files_to_send:
        top = rel.split("/")[0]
        if top not in seen_top:
            seen_top.add(top)
            top_names.append(top)
    for d in empty_dirs:
        top = d.split("/")[0]
        if top not in seen_top:
            seen_top.add(top)
            top_names.append(top)

    meta_obj = {
        "files": [{"rel_path": rel, "size": size} for _, rel, size in files_to_send],
        "empty_dirs": empty_dirs,
        "top_names": top_names,
    }
    meta = json.dumps(meta_obj).encode("utf-8")
    header = HEADER_STRUCT.pack(MAGIC, VERSION, sender_id, TYPE_FILES, len(meta))
    sock.sendall(header)
    sock.sendall(meta)

    for fpath, rel, size in files_to_send:
        sent = 0
        with open(fpath, "rb") as f:
            while sent < size:
                chunk = f.read(min(CHUNK_SIZE, size - sent))
                if not chunk:
                    raise ProtocolError(f"Arquivo truncado durante leitura: {fpath}")
                sock.sendall(chunk)
                sent += len(chunk)
                if progress_cb:
                    progress_cb(rel, sent, size)

    return top_names


def receive_message(
    sock: socket.socket,
    dest_dir: Path,
) -> tuple[bytes, int, object]:
    """
    Receive a single framed message from a connected TCP socket.
    Returns (sender_id, msg_type, data).
    """
    raw_header = recv_exact(sock, HEADER_STRUCT.size)
    magic, version, sender_id, msg_type, meta_len = HEADER_STRUCT.unpack(raw_header)

    if magic != MAGIC:
        raise ProtocolError(f"Cabeçalho inválido: {magic!r}")
    if version != VERSION:
        raise ProtocolError(f"Versão de protocolo não suportada: {version}")
    if meta_len > 10 * 1024 * 1024:
        raise ProtocolError("Metadados excedem o limite permitido.")

    meta_bytes = recv_exact(sock, meta_len)
    meta = json.loads(meta_bytes.decode("utf-8"))

    if msg_type == TYPE_HELLO:
        return sender_id, TYPE_HELLO, str(meta.get("hostname", ""))

    if msg_type == TYPE_TEXT:
        size = int(meta["size"])
        payload = recv_exact(sock, size) if size > 0 else b""
        return sender_id, TYPE_TEXT, payload.decode("utf-8")

    if msg_type == TYPE_IMAGE:
        size = int(meta["size"])
        payload = recv_exact(sock, size) if size > 0 else b""
        return sender_id, TYPE_IMAGE, payload

    if msg_type == TYPE_FILES:
        dest_dir.mkdir(parents=True, exist_ok=True)
        files_meta = meta.get("files", [])
        empty_dirs = meta.get("empty_dirs", [])
        top_names = meta.get("top_names", [])

        for rel_dir in empty_dirs:
            safe_rel = _sanitize_rel_path(rel_dir)
            (dest_dir / safe_rel).mkdir(parents=True, exist_ok=True)

        for entry in files_meta:
            safe_rel = _sanitize_rel_path(entry["rel_path"])
            size = int(entry["size"])
            target = dest_dir / safe_rel
            target.parent.mkdir(parents=True, exist_ok=True)

            remaining = size
            with open(target, "wb") as f:
                while remaining > 0:
                    chunk = recv_exact(sock, min(CHUNK_SIZE, remaining))
                    f.write(chunk)
                    remaining -= len(chunk)

        result_paths: list[str] = []
        for top in top_names:
            safe_top = _sanitize_rel_path(top)
            p = dest_dir / safe_top
            if p.exists():
                result_paths.append(str(p.resolve()))
        return sender_id, TYPE_FILES, result_paths

    raise ProtocolError(f"Tipo de mensagem desconhecido: {msg_type}")


def cleanup_old_transfers(base_dir: Path, keep_latest: int = 5) -> None:
    """Keep only the most recent received transfer directories to avoid disk bloat."""
    if not base_dir.exists():
        return
    dirs = sorted(
        (d for d in base_dir.iterdir() if d.is_dir()),
        key=lambda d: d.stat().st_mtime,
        reverse=True,
    )
    for old_dir in dirs[keep_latest:]:
        shutil.rmtree(old_dir, ignore_errors=True)
