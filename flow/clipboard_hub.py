"""Hub-and-spoke multi-PC clipboard synchronization (Host + unlimited Clients)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import socket
import tempfile
import threading
import time
import uuid
from typing import Optional

from flow import APP_VERSION
from flow.clipboard_crypto import (
    CRYPTO_AVAILABLE,
    ClipboardCryptoError,
    SecureStream,
    perform_client_handshake,
    perform_host_handshake,
)
from flow.clipboard_win import (
    ClipboardError,
    get_sequence_number,
    read_clipboard,
    set_files,
    set_image_dib,
    set_text,
)
from flow.protocol import (
    ProtocolError,
    TYPE_FILES,
    TYPE_HELLO,
    TYPE_IMAGE,
    TYPE_TEXT,
    cleanup_old_transfers,
    decode_hello_identity,
    encode_hello_identity,
    receive_message,
    send_files,
    send_hello,
    send_image,
    send_text,
)


def _send_payload(sock: socket.socket, sender_id: bytes, kind: str, data: object) -> None:
    if kind == "text":
        send_text(sock, sender_id, str(data))
    elif kind == "image":
        send_image(sock, sender_id, bytes(data))  # type: ignore[arg-type]
    elif kind == "files":
        send_files(sock, sender_id, list(data))  # type: ignore[arg-type]


class _ClipboardWatcherMixin:
    """Shared local clipboard monitoring and update logic."""

    node_id_bytes: bytes
    recv_base_dir: Path
    poll_interval: float
    _stop_event: threading.Event
    _clip_lock: threading.Lock
    _last_seq: int
    _ignore_seq: Optional[int]

    def _apply_received_to_clipboard(self, source_label: str, msg_type: int, data: object) -> None:
        with self._clip_lock:
            if msg_type == TYPE_TEXT:
                text = str(data)
                new_seq = set_text(text)
                self._ignore_seq = new_seq
                self._last_seq = new_seq
                preview = text.replace("\r", " ").replace("\n", " ")
                if len(preview) > 50:
                    preview = preview[:50] + "..."
                print(f"[CLIPBOARD <- {source_label}] Texto ({len(text)} chars): {preview!r}")

            elif msg_type == TYPE_IMAGE:
                dib_bytes = bytes(data)  # type: ignore[arg-type]
                if dib_bytes:
                    new_seq = set_image_dib(dib_bytes)
                    self._ignore_seq = new_seq
                    self._last_seq = new_seq
                    print(f"[CLIPBOARD <- {source_label}] Imagem ({len(dib_bytes) / 1024:.1f} KB)")

            elif msg_type == TYPE_FILES:
                paths = list(data)  # type: ignore[arg-type]
                if paths:
                    new_seq = set_files(paths)
                    self._ignore_seq = new_seq
                    self._last_seq = new_seq
                    names = ", ".join(Path(p).name for p in paths)
                    print(f"[CLIPBOARD <- {source_label}] {len(paths)} item(ns): {names}")
                    cleanup_old_transfers(self.recv_base_dir, keep_latest=5)

    def _watch_clipboard_loop(self, on_local_copy) -> None:
        while not self._stop_event.is_set():
            time.sleep(self.poll_interval)
            seq = get_sequence_number()
            if seq == self._last_seq:
                continue

            with self._clip_lock:
                if self._ignore_seq is not None and seq == self._ignore_seq:
                    self._last_seq = seq
                    self._ignore_seq = None
                    continue

                try:
                    item = read_clipboard()
                except ClipboardError:
                    continue

                self._last_seq = seq

            if item is None:
                continue

            kind, data = item
            on_local_copy(kind, data)


@dataclass
class _ClientConn:
    client_id: bytes
    ip: str
    hostname: str
    sock: socket.socket
    version: str = ""
    send_lock: threading.Lock = field(default_factory=threading.Lock)


class ClipboardHost(_ClipboardWatcherMixin):
    """Central Host that syncs clipboard with unlimited connected Clients."""

    def __init__(
        self,
        tcp_port: int = 50505,
        poll_interval: float = 0.25,
        initial_prefs: Optional[dict[str, dict]] = None,
    ) -> None:
        self.tcp_port = tcp_port
        self.poll_interval = poll_interval
        self.node_uuid = uuid.uuid4()
        self.node_id_bytes = self.node_uuid.bytes
        self.node_id_str = str(self.node_uuid)

        self.recv_base_dir = Path(tempfile.gettempdir()) / "Flow_Clipboard"
        self.recv_base_dir.mkdir(parents=True, exist_ok=True)

        self._stop_event = threading.Event()
        self._clip_lock = threading.Lock()
        self._last_seq = get_sequence_number()
        self._ignore_seq: Optional[int] = None

        self._server_sock: Optional[socket.socket] = None
        self._clients: dict[bytes, _ClientConn] = {}
        self._clients_lock = threading.Lock()
        # Per-client clipboard sync toggle: name_or_ip_lower -> enabled
        self._prefs_lock = threading.Lock()
        self._clipboard_prefs: dict[str, bool] = {}
        if initial_prefs:
            for name, pref in initial_prefs.items():
                if isinstance(pref, dict) and "clipboard_enabled" in pref:
                    self.set_client_clipboard(name, bool(pref["clipboard_enabled"]))

    def set_client_clipboard(self, client_name: str, enabled: bool) -> None:
        """Enable or disable clipboard sync for a client in real time."""
        key = client_name.strip().lower()
        with self._prefs_lock:
            self._clipboard_prefs[key] = bool(enabled)

    def is_client_enabled(self, client_name: str, ip: str = "") -> bool:
        """Return True if clipboard sync is enabled for this client (defaults to True)."""
        with self._prefs_lock:
            val = self._clipboard_prefs.get(client_name.strip().lower())
            if val is None and ip:
                val = self._clipboard_prefs.get(ip.strip().lower())
        return True if val is None else val

    def start(self) -> None:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("0.0.0.0", self.tcp_port))
        srv.listen(32)
        srv.settimeout(1.0)
        self._server_sock = srv

        threading.Thread(target=self._accept_loop, daemon=True).start()
        threading.Thread(
            target=self._watch_clipboard_loop,
            args=(self._on_host_local_copy,),
            daemon=True,
        ).start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._server_sock:
            try:
                self._server_sock.close()
            except OSError:
                pass
        with self._clients_lock:
            for c in self._clients.values():
                try:
                    c.sock.close()
                except OSError:
                    pass
            self._clients.clear()

    def client_count(self) -> int:
        with self._clients_lock:
            return len(self._clients)

    def get_client_versions(self) -> dict[str, str]:
        """Return {hostname: version} for connected clipboard clients."""
        with self._clients_lock:
            return {c.hostname: (c.version or "desconhecida") for c in self._clients.values()}

    def _accept_loop(self) -> None:
        assert self._server_sock is not None
        while not self._stop_event.is_set():
            try:
                conn, addr = self._server_sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(
                target=self._handle_client,
                args=(conn, addr),
                daemon=True,
            ).start()

    def _handle_client(self, conn: socket.socket, addr: tuple[str, int]) -> None:
        ip = addr[0]
        client_id: Optional[bytes] = None
        stream: Optional[SecureStream] = None
        try:
            conn.settimeout(10.0)
            stream = perform_host_handshake(conn)
            stream.settimeout(None)
            enc_label = "AES-256-GCM" if stream.is_encrypted else "sem criptografia"
            if not stream.is_encrypted and not CRYPTO_AVAILABLE:
                print(
                    "[AVISO] Pacote 'cryptography' não instalado; Clipboard operando sem "
                    "criptografia. Execute: pip install cryptography"
                )
            while not self._stop_event.is_set():
                transfer_dir = (
                    self.recv_base_dir / f"{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}"
                )
                sender_id, msg_type, data = receive_message(stream, transfer_dir)  # type: ignore[arg-type]

                if msg_type == TYPE_HELLO:
                    client_id = sender_id
                    hostname, version = decode_hello_identity(str(data))
                    hostname = hostname or ip
                    with self._clients_lock:
                        self._clients[client_id] = _ClientConn(
                            client_id=client_id,
                            ip=ip,
                            hostname=hostname,
                            sock=stream,  # type: ignore[arg-type]
                            version=version,
                        )
                    ver_tag = f" v{version}" if version else " (versão desconhecida)"
                    print(
                        f"[REDE] Cliente conectado para Clipboard: {hostname}{ver_tag} "
                        f"({ip}) [{enc_label}]"
                    )
                    if version != APP_VERSION:
                        print(
                            f"[AVISO] {hostname} está em versão diferente do Host "
                            f"(cliente={version or 'desconhecida'}, host={APP_VERSION}). "
                            "Atualize todos os clientes para a mesma versão do host."
                        )
                    continue

                if client_id is None:
                    client_id = sender_id

                label = ip
                client_hostname = ""
                with self._clients_lock:
                    c = self._clients.get(client_id)
                    if c and c.hostname:
                        client_hostname = c.hostname
                        label = f"{c.hostname} ({ip})"

                if not self.is_client_enabled(client_hostname, ip):
                    continue

                try:
                    self._apply_received_to_clipboard(label, msg_type, data)
                except ClipboardError as exc:
                    print(f"[ERRO clipboard local] {exc}")

                # Relay to all OTHER connected clients
                self._relay_message(sender_id, msg_type, data)

        except (OSError, ProtocolError, ClipboardCryptoError):
            pass
        finally:
            if client_id is not None:
                with self._clients_lock:
                    removed = self._clients.pop(client_id, None)
                if removed:
                    print(f"[REDE] Cliente desconectado: {removed.hostname} ({removed.ip})")
            try:
                conn.close()
            except OSError:
                pass

    def _relay_message(self, origin_id: bytes, msg_type: int, data: object) -> None:
        if msg_type == TYPE_TEXT:
            kind = "text"
        elif msg_type == TYPE_IMAGE:
            kind = "image"
        elif msg_type == TYPE_FILES:
            kind = "files"
        else:
            return
        self._broadcast(origin_id, kind, data)

    def _on_host_local_copy(self, kind: str, data: object) -> None:
        if self.client_count() == 0:
            print(f"[CLIPBOARD] Copiado ({kind}), aguardando clientes conectarem...")
            return
        print(f"[CLIPBOARD -> {self.client_count()} cliente(s)] Enviando ({kind})...")
        self._broadcast(self.node_id_bytes, kind, data)

    def _broadcast(self, origin_id: bytes, kind: str, data: object) -> None:
        with self._clients_lock:
            targets = [
                c
                for cid, c in self._clients.items()
                if cid != origin_id and self.is_client_enabled(c.hostname, c.ip)
            ]

        for client in targets:
            threading.Thread(
                target=self._send_to_client,
                args=(client, origin_id, kind, data),
                daemon=True,
            ).start()

    def _send_to_client(
        self, client: _ClientConn, origin_id: bytes, kind: str, data: object
    ) -> None:
        try:
            with client.send_lock:
                _send_payload(client.sock, origin_id, kind, data)
        except OSError as exc:
            print(f"[ERRO ao enviar clipboard para {client.ip}] {exc}")


class ClipboardClient(_ClipboardWatcherMixin):
    """Client that connects to a Host to sync clipboard with Host and all other Clients."""

    def __init__(
        self,
        host_ip: str,
        tcp_port: int = 50505,
        poll_interval: float = 0.25,
    ) -> None:
        self.host_ip = host_ip
        self.tcp_port = tcp_port
        self.poll_interval = poll_interval
        self.node_uuid = uuid.uuid4()
        self.node_id_bytes = self.node_uuid.bytes
        self.hostname = socket.gethostname()

        self.recv_base_dir = Path(tempfile.gettempdir()) / "Flow_Clipboard"
        self.recv_base_dir.mkdir(parents=True, exist_ok=True)

        self._stop_event = threading.Event()
        self._clip_lock = threading.Lock()
        self._last_seq = get_sequence_number()
        self._ignore_seq: Optional[int] = None

        self._sock: Optional[socket.socket] = None
        self._send_lock = threading.Lock()

    def start(self) -> None:
        threading.Thread(target=self._connection_loop, daemon=True).start()
        threading.Thread(
            target=self._watch_clipboard_loop,
            args=(self._on_client_local_copy,),
            daemon=True,
        ).start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._sock:
            try:
                self._sock.close()
            except OSError:
                pass

    def _connection_loop(self) -> None:
        while not self._stop_event.is_set():
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            stream: Optional[SecureStream] = None
            sock.settimeout(10.0)
            try:
                sock.connect((self.host_ip, self.tcp_port))
                stream = perform_client_handshake(sock)
                stream.settimeout(None)
                with self._send_lock:
                    self._sock = stream  # type: ignore[assignment]
                    send_hello(
                        stream,  # type: ignore[arg-type]
                        self.node_id_bytes,
                        encode_hello_identity(self.hostname, APP_VERSION),
                    )
                enc_label = "AES-256-GCM" if stream.is_encrypted else "sem criptografia"
                print(
                    f"[CLIPBOARD] Conectado ao Host {self.host_ip}:{self.tcp_port} [{enc_label}]"
                )

                while not self._stop_event.is_set():
                    transfer_dir = (
                        self.recv_base_dir / f"{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}"
                    )
                    sender_id, msg_type, data = receive_message(stream, transfer_dir)  # type: ignore[arg-type]
                    if sender_id == self.node_id_bytes:
                        continue
                    try:
                        self._apply_received_to_clipboard("Host", msg_type, data)
                    except ClipboardError as exc:
                        print(f"[ERRO clipboard local] {exc}")

            except (OSError, ProtocolError, ClipboardCryptoError) as exc:
                if not self._stop_event.is_set():
                    print(f"[CLIPBOARD] Conexão com Host perdida ({exc}). Reconectando em 3s...")
            finally:
                with self._send_lock:
                    if self._sock is stream or self._sock is sock:
                        self._sock = None
                try:
                    sock.close()
                except OSError:
                    pass
                self._stop_event.wait(3.0)

    def _on_client_local_copy(self, kind: str, data: object) -> None:
        with self._send_lock:
            sock = self._sock
            if sock is None:
                print(f"[AVISO] Copiado ({kind}), mas ainda sem conexão com o Host.")
                return
            try:
                _send_payload(sock, self.node_id_bytes, kind, data)
                print(f"[CLIPBOARD -> Host] Enviado ({kind})")
            except OSError as exc:
                print(f"[ERRO ao enviar clipboard para Host] {exc}")
