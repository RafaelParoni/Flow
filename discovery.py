"""Automatic LAN peer discovery using UDP broadcast."""

from __future__ import annotations

import json
import socket
import threading
import time
from typing import Callable, Optional

DISCOVERY_MAGIC = "SYNCS_DISCOVER_V1"


def _get_local_ipv4s() -> list[str]:
    ips: list[str] = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127.") and ip not in ips:
                ips.append(ip)
    except OSError:
        pass
    return ips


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
        self.hostname = socket.gethostname()
        self.on_peer_found = on_peer_found
        self._stop_event = threading.Event()
        # node_id -> (ip, tcp_port, hostname, last_seen)
        self._peers: dict[str, tuple[str, int, str, float]] = {}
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

    def register_peer(
        self, peer_id: str, ip: str, port: int, hostname: str = ""
    ) -> None:
        """Manually register or refresh a peer (e.g. learned from an incoming TCP connection)."""
        if not peer_id or peer_id == self.node_id or not isinstance(port, int) or port <= 0:
            return
        is_new = False
        with self._lock:
            if peer_id not in self._peers:
                is_new = True
            prev_host = self._peers[peer_id][2] if peer_id in self._peers else ""
            self._peers[peer_id] = (ip, port, hostname or prev_host, time.time())
        if is_new and self.on_peer_found:
            self.on_peer_found(peer_id, ip, port)

    def get_discovered_list(self, ttl: float = 15.0) -> list[tuple[str, int, str]]:
        """Return list of (ip, tcp_port, hostname) for peers seen within ttl seconds."""
        now = time.time()
        with self._lock:
            expired = [nid for nid, (_, _, _, ts) in self._peers.items() if now - ts > ttl]
            for nid in expired:
                del self._peers[nid]
            return [(ip, port, host) for ip, port, host, _ in self._peers.values()]

    def get_active_peers(self, ttl: float = 15.0) -> list[tuple[str, int]]:
        """Return list of (ip, tcp_port) for peers seen within ttl seconds."""
        return [(ip, port) for ip, port, _ in self.get_discovered_list(ttl=ttl)]

    def _make_payload(self) -> bytes:
        return json.dumps(
            {
                "magic": DISCOVERY_MAGIC,
                "node_id": self.node_id,
                "tcp_port": self.tcp_port,
                "hostname": self.hostname,
            }
        ).encode("utf-8")

    def _send_unicast_hello(self, ip: str) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.sendto(self._make_payload(), (ip, self.udp_port))
        except OSError:
            pass
        finally:
            sock.close()

    def _broadcast_loop(self) -> None:
        payload = self._make_payload()
        while not self._stop_event.is_set():
            # Send on default interface
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                sock.sendto(payload, ("255.255.255.255", self.udp_port))
            except OSError:
                pass
            finally:
                sock.close()

            # Also broadcast explicitly from each local IPv4 interface
            # (handles machines with VPN/WSL/VirtualBox adapters)
            for local_ip in _get_local_ipv4s():
                iface_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                try:
                    iface_sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                    iface_sock.bind((local_ip, 0))
                    iface_sock.sendto(payload, ("255.255.255.255", self.udp_port))
                except OSError:
                    pass
                finally:
                    iface_sock.close()

            self._stop_event.wait(3.0)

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
                peer_host = str(msg.get("hostname") or "")
                was_known = peer_id in self._peers
                self.register_peer(peer_id, peer_ip, peer_port, peer_host)
                if not was_known:
                    self._send_unicast_hello(peer_ip)
        finally:
            sock.close()
