"""
Syncs - Sincronização de área de transferência (texto e arquivos) na rede local.
Execute nos dois computadores da mesma rede:
    python sync_clipboard.py
Ou informando o IP do outro computador manualmente:
    python sync_clipboard.py --peer 192.168.1.50
"""

from __future__ import annotations

import argparse
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import uuid
from typing import Optional

from clipboard_win import (
    ClipboardError,
    get_sequence_number,
    read_clipboard,
    set_files,
    set_image_dib,
    set_text,
)
from discovery import PeerDiscovery
from protocol import (
    ProtocolError,
    TYPE_FILES,
    TYPE_IMAGE,
    TYPE_TEXT,
    cleanup_old_transfers,
    receive_message,
    send_files,
    send_image,
    send_text,
)

DEFAULT_TCP_PORT = 50505
DEFAULT_UDP_PORT = 50506


def get_local_ips() -> list[str]:
    """Return non-loopback local IPv4 addresses for display."""
    ips: list[str] = []
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127.") and ip not in ips:
                ips.append(ip)
    except OSError:
        pass
    if not ips:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            ips.append(s.getsockname()[0])
            s.close()
        except OSError:
            pass
    return ips


def parse_peer_arg(raw: str, default_port: int) -> tuple[str, int]:
    if ":" in raw:
        host, port_str = raw.rsplit(":", 1)
        return host.strip(), int(port_str)
    return raw.strip(), default_port


class ClipboardSyncNode:
    """Bidirectional peer-to-peer clipboard synchronization node."""

    def __init__(
        self,
        tcp_port: int = DEFAULT_TCP_PORT,
        udp_port: int = DEFAULT_UDP_PORT,
        manual_peer: Optional[tuple[str, int]] = None,
        enable_discovery: bool = True,
        poll_interval: float = 0.25,
    ) -> None:
        self.tcp_port = tcp_port
        self.udp_port = udp_port
        self.manual_peer = manual_peer
        self.enable_discovery = enable_discovery
        self.poll_interval = poll_interval

        self.node_uuid = uuid.uuid4()
        self.node_id_bytes = self.node_uuid.bytes
        self.node_id_str = str(self.node_uuid)

        self.recv_base_dir = Path(tempfile.gettempdir()) / "Syncs_Clipboard"
        self.recv_base_dir.mkdir(parents=True, exist_ok=True)

        self._stop_event = threading.Event()
        self._clip_lock = threading.Lock()
        self._last_seq = get_sequence_number()
        self._ignore_seq: Optional[int] = None

        self._server_sock: Optional[socket.socket] = None
        self._discovery: Optional[PeerDiscovery] = None
        self._learned_peers: dict[str, tuple[str, int]] = {}

    def start(self) -> None:
        self._start_tcp_server()

        if self.enable_discovery:
            self._discovery = PeerDiscovery(
                node_id=self.node_id_str,
                tcp_port=self.tcp_port,
                udp_port=self.udp_port,
                on_peer_found=self._on_peer_found,
            )
            self._discovery.start()

        local_ips = get_local_ips()
        print("=== Syncs: Compartilhamento de Copiar e Colar ===")
        print(f"Este PC ({socket.gethostname()}):")
        print(f"  IP(s) local(is): {', '.join(local_ips) if local_ips else 'desconhecido'}")
        print(f"  Porta TCP: {self.tcp_port}\n")

        try:
            if not self.manual_peer:
                self.manual_peer = self._prompt_for_peer()
                if not self.manual_peer:
                    return

            print(f"\n[CONECTADO] Sincronizando com {self.manual_peer[0]}:{self.manual_peer[1]}")
            print(
                "Copie qualquer texto, imagem, arquivo ou pasta (Ctrl+C). "
                "Pressione Ctrl+C no terminal para sair.\n"
            )
            self._watch_clipboard_loop()
        except KeyboardInterrupt:
            print("\nEncerrando Syncs...")
        finally:
            self.stop()

    def _prompt_for_peer(self) -> Optional[tuple[str, int]]:
        """Show discovered PCs on the LAN and ask the user to pick one or enter an IP."""
        if self._discovery:
            print("Procurando computadores na mesma rede...")
            time.sleep(1.5)

        while not self._stop_event.is_set():
            discovered = self._discovery.get_discovered_list() if self._discovery else []
            print("\n--- Computadores encontrados na rede ---")
            if discovered:
                for idx, (ip, port, host) in enumerate(discovered, start=1):
                    label = f"{ip}:{port}"
                    if host:
                        label = f"{ip} ({host}) [porta {port}]"
                    print(f"  {idx}) {label}")
            else:
                print("  (Nenhum computador encontrado automaticamente ainda)")
            print("----------------------------------------")

            try:
                choice = input(
                    "Digite o número da lista ou o IP do outro PC (Enter para atualizar): "
                ).strip()
            except EOFError:
                return None

            if not choice:
                continue

            if choice.isdigit():
                idx = int(choice)
                if 1 <= idx <= len(discovered):
                    ip, port, _ = discovered[idx - 1]
                    return (ip, port)
                print(f"Opção inválida: {choice}. Tente novamente.")
                continue

            try:
                return parse_peer_arg(choice, self.tcp_port)
            except ValueError:
                print("IP/porta inválido. Exemplo: 192.168.1.50 ou 192.168.1.50:50505")
        return None

    def stop(self) -> None:
        self._stop_event.set()
        if self._discovery:
            self._discovery.stop()
        if self._server_sock:
            try:
                self._server_sock.close()
            except OSError:
                pass

    def _on_peer_found(self, _peer_id: str, ip: str, port: int) -> None:
        print(f"[REDE] Outro computador encontrado: {ip}:{port}")

    def _start_tcp_server(self) -> None:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("0.0.0.0", self.tcp_port))
        srv.listen(8)
        srv.settimeout(1.0)
        self._server_sock = srv

        t = threading.Thread(target=self._accept_loop, daemon=True)
        t.start()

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
                target=self._handle_incoming_connection,
                args=(conn, addr),
                daemon=True,
            ).start()

    def _handle_incoming_connection(
        self, conn: socket.socket, addr: tuple[str, int]
    ) -> None:
        peer_ip = addr[0]
        transfer_dir = self.recv_base_dir / f"{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}"
        try:
            conn.settimeout(60.0)
            sender_id, msg_type, data = receive_message(conn, transfer_dir)
            if sender_id == self.node_id_bytes:
                return

            sender_hex = sender_id.hex()
            if self._discovery:
                self._discovery.register_peer(sender_hex, peer_ip, self.tcp_port)
            elif sender_hex not in self._learned_peers:
                self._learned_peers[sender_hex] = (peer_ip, self.tcp_port)

            with self._clip_lock:
                if msg_type == TYPE_TEXT:
                    text = str(data)
                    new_seq = set_text(text)
                    self._ignore_seq = new_seq
                    self._last_seq = new_seq
                    preview = text.replace("\r", " ").replace("\n", " ")
                    if len(preview) > 50:
                        preview = preview[:50] + "..."
                    print(f"[RECEBIDO de {peer_ip}] Texto ({len(text)} chars): {preview!r}")

                elif msg_type == TYPE_IMAGE:
                    dib_bytes = bytes(data)  # type: ignore[arg-type]
                    if dib_bytes:
                        new_seq = set_image_dib(dib_bytes)
                        self._ignore_seq = new_seq
                        self._last_seq = new_seq
                        kb = len(dib_bytes) / 1024
                        print(f"[RECEBIDO de {peer_ip}] Imagem ({kb:.1f} KB)")

                elif msg_type == TYPE_FILES:
                    paths = list(data)  # type: ignore[arg-type]
                    if paths:
                        new_seq = set_files(paths)
                        self._ignore_seq = new_seq
                        self._last_seq = new_seq
                        names = ", ".join(Path(p).name for p in paths)
                        print(f"[RECEBIDO de {peer_ip}] {len(paths)} item(ns): {names}")
                        cleanup_old_transfers(self.recv_base_dir, keep_latest=5)

        except (OSError, ProtocolError, ClipboardError) as exc:
            print(f"[ERRO ao receber de {peer_ip}] {exc}")
        finally:
            conn.close()

    def _get_target_peers(self) -> list[tuple[str, int]]:
        if self.manual_peer:
            return [self.manual_peer]
        targets: list[tuple[str, int]] = []
        if self._discovery:
            for peer in self._discovery.get_active_peers():
                if peer not in targets:
                    targets.append(peer)
        for peer in self._learned_peers.values():
            if peer not in targets:
                targets.append(peer)
        return targets

    def _send_to_peers(self, kind: str, data: object) -> None:
        peers = self._get_target_peers()
        if not peers:
            print(
                f"[AVISO] Copiado localmente ({kind}), mas nenhum outro PC foi encontrado ainda. "
                "Verifique o firewall ou use --peer <IP>."
            )
            return

        for ip, port in peers:
            threading.Thread(
                target=self._send_to_one_peer,
                args=(ip, port, kind, data),
                daemon=True,
            ).start()

    def _send_to_one_peer(self, ip: str, port: int, kind: str, data: object) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(10.0)
        try:
            sock.connect((ip, port))
            sock.settimeout(120.0)
            if kind == "text":
                text = str(data)
                send_text(sock, self.node_id_bytes, text)
                print(f"[ENVIADO para {ip}:{port}] Texto ({len(text)} chars)")
            elif kind == "image":
                dib_bytes = bytes(data)  # type: ignore[arg-type]
                send_image(sock, self.node_id_bytes, dib_bytes)
                kb = len(dib_bytes) / 1024
                print(f"[ENVIADO para {ip}:{port}] Imagem ({kb:.1f} KB)")
            elif kind == "files":
                paths = list(data)  # type: ignore[arg-type]
                sent_names = send_files(sock, self.node_id_bytes, paths)
                if sent_names:
                    print(
                        f"[ENVIADO para {ip}:{port}] {len(sent_names)} item(ns): "
                        f"{', '.join(sent_names)}"
                    )
        except OSError as exc:
            print(f"[ERRO ao enviar para {ip}:{port}] {exc}")
        finally:
            sock.close()

    def _watch_clipboard_loop(self) -> None:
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
                    # Another process is still holding the clipboard; retry next tick
                    continue

                self._last_seq = seq

            if item is None:
                continue

            kind, data = item
            self._send_to_peers(kind, data)


def main() -> int:
    if sys.platform != "win32":
        print("Este programa utiliza a API nativa do Windows para arquivos no Ctrl+C/Ctrl+V.")
        return 1

    parser = argparse.ArgumentParser(
        description="Compartilha texto e arquivos entre 2 PCs na mesma rede via Ctrl+C / Ctrl+V."
    )
    parser.add_argument(
        "--peer",
        help="IP (ou IP:PORTA) do outro computador. Opcional se a descoberta automática funcionar.",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_TCP_PORT,
        help=f"Porta TCP para escuta (padrão: {DEFAULT_TCP_PORT}).",
    )
    parser.add_argument(
        "--udp-port",
        type=int,
        default=DEFAULT_UDP_PORT,
        help=f"Porta UDP para descoberta automática (padrão: {DEFAULT_UDP_PORT}).",
    )
    parser.add_argument(
        "--no-discovery",
        action="store_true",
        help="Desativa a descoberta automática UDP (use junto com --peer).",
    )

    args = parser.parse_args()
    manual_peer = parse_peer_arg(args.peer, args.port) if args.peer else None

    node = ClipboardSyncNode(
        tcp_port=args.port,
        udp_port=args.udp_port,
        manual_peer=manual_peer,
        enable_discovery=not args.no_discovery,
    )
    node.start()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
