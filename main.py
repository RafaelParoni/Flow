"""
Flow - Ponto de entrada principal (Host / Cliente).

Execute em cada computador:
    python main.py
"""

from __future__ import annotations

import argparse
import socket
import sys
import time
from typing import Optional

from flow.audio_stream import AudioReceiver, AudioSender
from flow.clipboard_hub import ClipboardClient, ClipboardHost
from flow.discovery import HostAnnouncer, HostListener, get_local_ipv4s
from flow.input_kvm import InputClient, InputHost

DEFAULT_TCP_PORT = 50505
DEFAULT_UDP_PORT = 50506
DEFAULT_AUDIO_PORT = 50507
DEFAULT_INPUT_PORT = 50508


def parse_host_arg(raw: str, default_port: int) -> tuple[str, int]:
    if ":" in raw:
        host, port_str = raw.rsplit(":", 1)
        return host.strip(), int(port_str)
    return raw.strip(), default_port


def _choose_role() -> Optional[str]:
    while True:
        print("Escolha o modo deste computador:")
        print("  1) Host    (recebe/compartilha Copiar e Colar entre todos + ouve áudio dos Clientes)")
        print("  2) Cliente (conecta ao Host para Copiar e Colar + envia o som do alto-falante)")
        try:
            choice = input("Digite 1 ou 2: ").strip()
        except EOFError:
            return None
        if choice == "1":
            return "host"
        if choice == "2":
            return "client"
        print("Opção inválida. Digite 1 ou 2.\n")


def _prompt_for_host(
    udp_port: int, default_tcp_port: int, default_audio_port: int
) -> Optional[tuple[str, int, int]]:
    listener = HostListener(udp_port=udp_port)
    listener.start()
    print("\nProcurando Hosts na mesma rede...")
    time.sleep(1.5)

    try:
        while True:
            hosts = listener.get_hosts_list()
            print("\n--- Hosts encontrados na rede ---")
            if hosts:
                for idx, (ip, tp, ap, host) in enumerate(hosts, start=1):
                    name = f"{ip} ({host})" if host else ip
                    print(f"  {idx}) {name} [clipboard:{tp}, áudio:{ap}]")
            else:
                print("  (Nenhum Host encontrado automaticamente ainda)")
            print("---------------------------------")

            try:
                choice = input(
                    "Digite o número da lista ou o IP do Host (Enter para atualizar): "
                ).strip()
            except EOFError:
                return None

            if not choice:
                continue

            if choice.isdigit():
                idx = int(choice)
                if 1 <= idx <= len(hosts):
                    ip, tp, ap, _ = hosts[idx - 1]
                    return ip, tp, ap
                print(f"Opção inválida: {choice}.")
                continue

            try:
                ip, tp = parse_host_arg(choice, default_tcp_port)
                return ip, tp, default_audio_port
            except ValueError:
                print("IP inválido. Exemplo: 192.168.1.50")
    finally:
        listener.stop()


def run_host(
    tcp_port: int,
    udp_port: int,
    audio_port: int,
    input_port: int,
    enable_audio: bool,
    enable_input: bool,
    relative_mouse: bool = False,
) -> int:
    clip_host = ClipboardHost(tcp_port=tcp_port)
    clip_host.start()

    announcer = HostAnnouncer(
        node_id=clip_host.node_id_str,
        tcp_port=tcp_port,
        audio_port=audio_port,
        udp_port=udp_port,
        input_port=input_port,
    )
    announcer.start()

    audio_recv: Optional[AudioReceiver] = None
    if enable_audio:
        audio_recv = AudioReceiver(audio_port=audio_port)
        audio_recv.start()

    input_host: Optional[InputHost] = None
    if enable_input:
        input_host = InputHost(input_port=input_port, relative_mouse=relative_mouse)
        input_host.start()

    ips = get_local_ipv4s()
    print("\n=== MODO HOST ATIVO ===")
    print(f"IP(s) para os Clientes conectarem: {', '.join(ips) if ips else 'desconhecido'}")
    print(
        f"Portas: Clipboard TCP={tcp_port} | Descoberta UDP={udp_port} | "
        f"Áudio TCP={audio_port} | Mouse/Teclado TCP={input_port}"
    )
    if enable_input:
        print("Dica Mouse/Teclado: leve o mouse até a borda DIREITA para entrar no Cliente (ScrollLock/Pause volta ao Host).")
    print("Aguardando Clientes... Pressione Ctrl+C para encerrar.\n")

    try:
        while True:
            time.sleep(1.0)
    except KeyboardInterrupt:
        print("\nEncerrando Host...")
    finally:
        if input_host:
            input_host.stop()
        if audio_recv:
            audio_recv.stop()
        announcer.stop()
        clip_host.stop()
    return 0


def run_client(
    host_ip: str,
    tcp_port: int,
    audio_port: int,
    input_port: int,
    enable_audio: bool,
    enable_input: bool,
    mousekeys_mode: str = "always",
) -> int:
    clip_client = ClipboardClient(host_ip=host_ip, tcp_port=tcp_port)
    clip_client.start()

    audio_sender: Optional[AudioSender] = None
    if enable_audio:
        audio_sender = AudioSender(host_ip=host_ip, audio_port=audio_port)
        audio_sender.start()

    input_client: Optional[InputClient] = None
    if enable_input:
        input_client = InputClient(
            host_ip=host_ip, input_port=input_port, mousekeys_mode=mousekeys_mode
        )
        input_client.start()

    print(f"\n=== MODO CLIENTE ATIVO (Host: {host_ip}) ===")
    print("Copie texto, imagem, arquivos ou pastas (Ctrl+C). Pressione Ctrl+C para sair.\n")

    try:
        while True:
            time.sleep(1.0)
    except KeyboardInterrupt:
        print("\nEncerrando Cliente...")
    finally:
        if input_client:
            input_client.stop()
        if audio_sender:
            audio_sender.stop()
        clip_client.stop()
    return 0


def main() -> int:
    if sys.platform != "win32":
        print("Este programa utiliza APIs nativas do Windows (Clipboard e WASAPI).")
        return 1

    parser = argparse.ArgumentParser(
        description="Flow: Copiar/Colar multi-PC e streaming de áudio (Host + Clientes)."
    )
    parser.add_argument("--cli", action="store_true", help="Executa no modo terminal (sem interface gráfica).")
    parser.add_argument("--role", choices=["host", "client"], help="Define o modo (host ou client).")
    parser.add_argument("--host", help="IP do Host (usado no modo client).")
    parser.add_argument("--port", type=int, default=DEFAULT_TCP_PORT, help="Porta TCP do Clipboard.")
    parser.add_argument("--udp-port", type=int, default=DEFAULT_UDP_PORT, help="Porta UDP de descoberta.")
    parser.add_argument("--audio-port", type=int, default=DEFAULT_AUDIO_PORT, help="Porta TCP do Áudio.")
    parser.add_argument("--input-port", type=int, default=DEFAULT_INPUT_PORT, help="Porta TCP de Mouse/Teclado.")
    parser.add_argument("--no-audio", action="store_true", help="Desativa o compartilhamento de áudio.")
    parser.add_argument("--no-input", action="store_true", help="Desativa o compartilhamento de mouse e teclado.")
    parser.add_argument(
        "--mousekeys",
        choices=["always", "auto", "never"],
        default="always",
        help="(Cliente) Força o cursor nativo visível sem mouse físico via MouseKeys (padrão: always).",
    )
    parser.add_argument(
        "--relative-mouse",
        action="store_true",
        help="(Host) Envia movimento relativo aos Clientes (útil para jogos/apps 3D).",
    )
    parser.add_argument(
        "--boot-service",
        action="store_true",
        help="Executa o serviço SYSTEM de boot (Winlogon / tela de bloqueio).",
    )
    parser.add_argument(
        "--input-worker",
        action="store_true",
        help="Executa o worker headless de Input no desktop especificado.",
    )
    parser.add_argument(
        "--desktop",
        default="default",
        help="Desktop alvo para --input-worker (winlogon ou default).",
    )
    parser.add_argument(
        "--register-startup",
        action="store_true",
        help="Registra FlowBootService e FlowLogon no Agendador de Tarefas.",
    )
    parser.add_argument(
        "--unregister-startup",
        action="store_true",
        help="Remove FlowBootService e FlowLogon do Agendador de Tarefas.",
    )
    args = parser.parse_args()

    if args.register_startup:
        from flow.win_service import register_startup_tasks

        return 0 if register_startup_tasks() else 1

    if args.unregister_startup:
        from flow.win_service import unregister_startup_tasks

        unregister_startup_tasks()
        return 0

    if args.boot_service:
        from flow.win_service import run_boot_service_loop

        return run_boot_service_loop()

    if args.input_worker:
        from flow.win_service import run_input_worker

        return run_input_worker()

    # Sem flags de CLI, abre a interface gráfica:
    # usa o visual HTML/CSS exato via pywebview (se instalado), senão Tkinter.
    if not args.cli and not args.role and not args.host:
        from flow.win_service import set_high_priority
        from flow.webview_gui import is_webview_available, run_webview_gui

        set_high_priority()
        if is_webview_available():
            return run_webview_gui()
        from flow.gui import run_gui

        return run_gui()

    local_ips = get_local_ipv4s()
    print("=== Flow ===")
    print(f"Este PC: {socket.gethostname()} | IP(s): {', '.join(local_ips) if local_ips else 'desconhecido'}\n")

    role = args.role or _choose_role()
    if role is None:
        return 0

    if role == "host":
        return run_host(
            tcp_port=args.port,
            udp_port=args.udp_port,
            audio_port=args.audio_port,
            input_port=args.input_port,
            enable_audio=not args.no_audio,
            enable_input=not args.no_input,
            relative_mouse=args.relative_mouse,
        )

    if args.host:
        host_ip, tcp_port = parse_host_arg(args.host, args.port)
        audio_port = args.audio_port
    else:
        picked = _prompt_for_host(args.udp_port, args.port, args.audio_port)
        if not picked:
            return 0
        host_ip, tcp_port, audio_port = picked

    return run_client(
        host_ip=host_ip,
        tcp_port=tcp_port,
        audio_port=audio_port,
        input_port=args.input_port,
        enable_audio=not args.no_audio,
        enable_input=not args.no_input,
        mousekeys_mode=args.mousekeys,
    )


if __name__ == "__main__":
    raise SystemExit(main())
