"""LAN discovery for Flow Hosts (UDP broadcast)."""

from __future__ import annotations

import json
import socket
import threading
import time
from typing import Callable, Optional

DISCOVERY_MAGIC = "FLOW_HOST_V2"


def get_local_ipv4s() -> list[str]:
    """Return non-loopback local IPv4 addresses."""
    ips: list[str] = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127.") and ip not in ips:
                ips.append(ip)
    except OSError:
        pass
    return ips


def get_default_ipv4() -> Optional[str]:
    """Return the OS default-route local IPv4 address (no packets are sent)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        ip = sock.getsockname()[0]
        return ip if ip and not ip.startswith("127.") else None
    except OSError:
        return None
    finally:
        sock.close()


class HostAnnouncer:
    """Runs on the Host to broadcast its availability on the LAN."""

    def __init__(
        self,
        node_id: str,
        tcp_port: int,
        audio_port: int,
        udp_port: int = 50506,
        input_port: int = 50508,
        hostname: Optional[str] = None,
    ) -> None:
        self.node_id = node_id
        self.tcp_port = tcp_port
        self.audio_port = audio_port
        self.udp_port = udp_port
        self.input_port = input_port
        self.hostname = hostname or socket.gethostname()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._broadcast_loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()

    def _make_payload(self) -> bytes:
        return json.dumps(
            {
                "magic": DISCOVERY_MAGIC,
                "node_id": self.node_id,
                "hostname": self.hostname,
                "tcp_port": self.tcp_port,
                "audio_port": self.audio_port,
                "input_port": self.input_port,
            }
        ).encode("utf-8")

    def _broadcast_loop(self) -> None:
        payload = self._make_payload()
        while not self._stop_event.is_set():
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                sock.sendto(payload, ("255.255.255.255", self.udp_port))
            except OSError:
                pass
            finally:
                sock.close()

            for local_ip in get_local_ipv4s():
                iface_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                try:
                    iface_sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                    iface_sock.bind((local_ip, 0))
                    iface_sock.sendto(payload, ("255.255.255.255", self.udp_port))
                except OSError:
                    pass
                finally:
                    iface_sock.close()

            self._stop_event.wait(2.0)


class HostListener:
    """Runs on Clients to discover available Hosts on the LAN."""

    def __init__(
        self,
        udp_port: int = 50506,
        on_host_found: Optional[Callable[[str, str, int, int, str], None]] = None,
    ) -> None:
        self.udp_port = udp_port
        self.on_host_found = on_host_found
        self._stop_event = threading.Event()
        # node_id -> (ip, tcp_port, audio_port, hostname, last_seen)
        self._hosts: dict[str, tuple[str, int, int, str, float]] = {}
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._listen_loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()

    def get_hosts_list(self, ttl: float = 10.0) -> list[tuple[str, int, int, str]]:
        """Return list of (ip, tcp_port, audio_port, hostname) for active Hosts."""
        now = time.time()
        with self._lock:
            expired = [nid for nid, (_, _, _, _, ts) in self._hosts.items() if now - ts > ttl]
            for nid in expired:
                del self._hosts[nid]
            return [(ip, tp, ap, host) for ip, tp, ap, host, _ in self._hosts.values()]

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
                host_id = msg.get("node_id")
                tcp_port = msg.get("tcp_port")
                audio_port = msg.get("audio_port")
                hostname = str(msg.get("hostname") or "")
                if not host_id or not isinstance(tcp_port, int) or not isinstance(audio_port, int):
                    continue

                ip = addr[0]
                is_new = False
                with self._lock:
                    if host_id not in self._hosts:
                        is_new = True
                    self._hosts[host_id] = (ip, tcp_port, audio_port, hostname, time.time())

                if is_new and self.on_host_found:
                    self.on_host_found(host_id, ip, tcp_port, audio_port, hostname)
        finally:
            sock.close()
