"""Automatic LAN peer discovery using UDP broadcast."""

from __future__ import annotations

import json
import socket
import threading
import time
from typing import Callable, Optional

DISCOVERY_MAGIC = "SYNCS_DISCOVER_V1"


class PeerDiscovery:
    """Broadcasts presence on the LAN and listens for other Syncs peers."""

    def __init__(
        self,
        node_id: str,
        tcp_port: int,
        udp_port: int = 50506,
        on_peer_found: Optional[Callable[[str, str, int], None]] = None,
    ) -> None:
        self.node_id = node_id
        self.tcp_port = tcp_port
        self.udp_port = udp_port
        self.on_peer_found = on_peer_found
        self._stop_event = threading.Event()
        self._peers: dict[str, tuple[str, int, float]] = {}  # node_id -> (ip, tcp_port, last_seen)
        self._lock = threading.Lock()
        self._threads: list[threading.Thread] = []

    def start(self) -> None:
        t_listen = threading.Thread(target=self._listen_loop, daemon=True)
        t_bcast = threading.Thread(target=self._broadcast_loop, daemon=True)
        self._threads = [t_listen, t_bcast]
        t_listen.start()
        t_bcast.start()

    def stop(self) -> None:
        self._stop_event.set()

    def get_active_peers(self, ttl: float = 15.0) -> list[tuple[str, int]]:
        """Return list of (ip, tcp_port) for peers seen within ttl seconds."""
        now = time.time()
        with self._lock:
            expired = [nid for nid, (_, _, ts) in self._peers.items() if now - ts > ttl]
            for nid in expired:
                del self._peers[nid]
            return [(ip, port) for ip, port, _ in self._peers.values()]

    def _broadcast_loop(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            payload = json.dumps(
                {
                    "magic": DISCOVERY_MAGIC,
                    "node_id": self.node_id,
                    "tcp_port": self.tcp_port,
                }
            ).encode("utf-8")

            while not self._stop_event.is_set():
                try:
                    sock.sendto(payload, ("255.255.255.255", self.udp_port))
                except OSError:
                    pass
                self._stop_event.wait(3.0)
        finally:
            sock.close()

    def _listen_loop(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("", self.udp_port))
            sock.settimeout(1.0)

            while not self._stop_event.is_set():
                try:
                    data, addr = sock.recvfrom(4096)
                except socket.timeout:
                    continue
                except OSError:
                    break

                try:
                    msg = json.loads(data.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    continue

                if msg.get("magic") != DISCOVERY_MAGIC:
                    continue
                peer_id = msg.get("node_id")
                peer_port = msg.get("tcp_port")
                if not peer_id or peer_id == self.node_id or not isinstance(peer_port, int):
                    continue

                peer_ip = addr[0]
                is_new = False
                with self._lock:
                    if peer_id not in self._peers:
                        is_new = True
                    self._peers[peer_id] = (peer_ip, peer_port, time.time())

                if is_new and self.on_peer_found:
                    self.on_peer_found(peer_id, peer_ip, peer_port)
        finally:
            sock.close()
