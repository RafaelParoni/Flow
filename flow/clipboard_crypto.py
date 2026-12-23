"""
AES-256-GCM encrypted transport for the Flow Clipboard channel only.

Uses ephemeral X25519 ECDH key exchange + HKDF-SHA256 to derive a unique
256-bit session key per TCP connection. Input and Audio channels are untouched.
"""

from __future__ import annotations

import socket
import struct
import threading
from typing import Optional

try:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric.x25519 import (
        X25519PrivateKey,
        X25519PublicKey,
    )
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    CRYPTO_AVAILABLE = True
except ImportError:
    InvalidTag = Exception  # type: ignore[assignment,misc]
    CRYPTO_AVAILABLE = False

_HS_MAGIC = b"FSEC"
_HS_MODE_PLAIN = 0
_HS_MODE_AESGCM = 1
_HS_HEADER = struct.Struct("!4sB")
_FRAME_LEN = struct.Struct("!I")
_MAX_CHUNK = 64 * 1024  # 64 KB per GCM frame (low memory, zero lag)
_DIR_HOST_TO_CLIENT = 1
_DIR_CLIENT_TO_HOST = 2


class ClipboardCryptoError(Exception):
    """Raised when the encrypted clipboard handshake or frame authentication fails."""


def _recv_exact_raw(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ClipboardCryptoError("Conexão encerrada durante leitura cifrada.")
        buf.extend(chunk)
    return bytes(buf)


def _derive_session_key(private_key, peer_pub_bytes: bytes) -> bytes:
    peer_pub = X25519PublicKey.from_public_bytes(peer_pub_bytes)
    shared = private_key.exchange(peer_pub)
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=None,
        info=b"flow-clipboard-aes256gcm-v1",
    )
    return hkdf.derive(shared)


class SecureStream:
    """
    Socket-like wrapper that transparently encrypts/decrypts framed chunks
    with AES-256-GCM (when key is provided) or passes through raw TCP bytes.
    """

    def __init__(
        self,
        sock: socket.socket,
        key: Optional[bytes] = None,
        is_host: bool = False,
    ) -> None:
        self._sock = sock
        self._is_host = is_host
        self._encrypted = key is not None and CRYPTO_AVAILABLE
        self._aead = AESGCM(key) if self._encrypted and key is not None else None
        self._send_dir = _DIR_HOST_TO_CLIENT if is_host else _DIR_CLIENT_TO_HOST
        self._recv_dir = _DIR_CLIENT_TO_HOST if is_host else _DIR_HOST_TO_CLIENT
        self._send_seq = 0
        self._recv_seq = 0
        self._send_lock = threading.Lock()
        self._recv_buf = bytearray()

    @property
    def is_encrypted(self) -> bool:
        return self._encrypted

    def settimeout(self, value: Optional[float]) -> None:
        self._sock.settimeout(value)

    def close(self) -> None:
        self._sock.close()

    def _make_nonce(self, direction: int, seq: int) -> bytes:
        return struct.pack("!B3xQ", direction, seq)

    def sendall(self, data: bytes | bytearray | memoryview) -> None:
        if not self._encrypted or self._aead is None:
            self._sock.sendall(data)
            return

        raw = bytes(data)
        with self._send_lock:
            offset = 0
            total = len(raw)
            while offset < total:
                chunk = raw[offset : offset + _MAX_CHUNK]
                nonce = self._make_nonce(self._send_dir, self._send_seq)
                self._send_seq += 1
                ct = self._aead.encrypt(nonce, chunk, None)
                self._sock.sendall(_FRAME_LEN.pack(len(ct)) + ct)
                offset += len(chunk)

    def recv(self, n: int) -> bytes:
        if not self._encrypted or self._aead is None:
            return self._sock.recv(n)

        if not self._recv_buf:
            hdr = _recv_exact_raw(self._sock, _FRAME_LEN.size)
            (ct_len,) = _FRAME_LEN.unpack(hdr)
            if ct_len <= 0 or ct_len > _MAX_CHUNK + 64:
                raise ClipboardCryptoError(f"Tamanho de frame cifrado inválido: {ct_len}")
            ct = _recv_exact_raw(self._sock, ct_len)
            nonce = self._make_nonce(self._recv_dir, self._recv_seq)
            self._recv_seq += 1
            try:
                pt = self._aead.decrypt(nonce, ct, None)
            except InvalidTag as exc:
                raise ClipboardCryptoError("Falha de autenticação AES-256-GCM.") from exc
            self._recv_buf.extend(pt)

        out = bytes(self._recv_buf[:n])
        del self._recv_buf[:n]
        return out


def perform_host_handshake(sock: socket.socket) -> SecureStream:
    """
    Host-side X25519 handshake for the Clipboard TCP channel.
    Falls back cleanly to plaintext only if `cryptography` is missing on either side.
    """
    raw_hdr = _recv_exact_raw(sock, _HS_HEADER.size)
    magic, mode = _HS_HEADER.unpack(raw_hdr)
    if magic != _HS_MAGIC:
        raise ClipboardCryptoError("Cabeçalho de segurança inválido.")

    if mode == _HS_MODE_AESGCM and CRYPTO_AVAILABLE:
        client_pub = _recv_exact_raw(sock, 32)
        priv = X25519PrivateKey.generate()
        pub_bytes = priv.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        sock.sendall(_HS_HEADER.pack(_HS_MAGIC, _HS_MODE_AESGCM) + pub_bytes)
        key = _derive_session_key(priv, client_pub)
        return SecureStream(sock, key=key, is_host=True)

    # Plain fallback if client requested plain or host lacks `cryptography`
    if mode == _HS_MODE_AESGCM:
        _recv_exact_raw(sock, 32)
    sock.sendall(_HS_HEADER.pack(_HS_MAGIC, _HS_MODE_PLAIN))
    return SecureStream(sock, key=None, is_host=True)


def perform_client_handshake(sock: socket.socket) -> SecureStream:
    """
    Client-side X25519 handshake for the Clipboard TCP channel.
    """
    if CRYPTO_AVAILABLE:
        priv = X25519PrivateKey.generate()
        pub_bytes = priv.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        sock.sendall(_HS_HEADER.pack(_HS_MAGIC, _HS_MODE_AESGCM) + pub_bytes)
        resp_hdr = _recv_exact_raw(sock, _HS_HEADER.size)
        magic, resp_mode = _HS_HEADER.unpack(resp_hdr)
        if magic != _HS_MAGIC:
            raise ClipboardCryptoError("Resposta de segurança inválida do Host.")
        if resp_mode == _HS_MODE_AESGCM:
            host_pub = _recv_exact_raw(sock, 32)
            key = _derive_session_key(priv, host_pub)
            return SecureStream(sock, key=key, is_host=False)
        return SecureStream(sock, key=None, is_host=False)

    sock.sendall(_HS_HEADER.pack(_HS_MAGIC, _HS_MODE_PLAIN))
    resp_hdr = _recv_exact_raw(sock, _HS_HEADER.size)
    magic, _resp_mode = _HS_HEADER.unpack(resp_hdr)
    if magic != _HS_MAGIC:
        raise ClipboardCryptoError("Resposta de segurança inválida do Host.")
    return SecureStream(sock, key=None, is_host=False)
