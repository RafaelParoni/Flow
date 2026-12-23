"""Lifecycle manager for Flow Host and Client services."""

from __future__ import annotations

import threading
import time
import uuid
from typing import Optional

from flow.audio_stream import AudioReceiver, AudioSender
from flow.clipboard_hub import ClipboardClient, ClipboardHost
from flow.config import FlowConfig
from flow.discovery import HostAnnouncer
from flow.input_kvm import InputClient, InputHost


class FlowServiceManager:
    """Starts, stops, and restarts Flow services according to FlowConfig."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._running = False
        self._active_role: Optional[str] = None
        self._components: list[object] = []
        self._audio_recv: Optional[AudioReceiver] = None
        self._clip_host: Optional[ClipboardHost] = None
        self._input_host: Optional[InputHost] = None

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._running

    @property
    def active_role(self) -> Optional[str]:
        with self._lock:
            return self._active_role

    def start(self, cfg: FlowConfig) -> None:
        with self._lock:
            if self._running:
                return

            components: list[object] = []
            node_id = str(uuid.uuid4())

            if cfg.role == "host":
                if cfg.enable_clipboard:
                    clip_host = ClipboardHost(
                        tcp_port=cfg.tcp_port, initial_prefs=cfg.client_prefs
                    )
                    clip_host.start()
                    node_id = clip_host.node_id_str
                    self._clip_host = clip_host
                    components.append(clip_host)

                announcer = HostAnnouncer(
                    node_id=node_id,
                    tcp_port=cfg.tcp_port,
                    audio_port=cfg.audio_port,
                    udp_port=cfg.udp_port,
                    input_port=cfg.input_port,
                    hostname=cfg.pc_name,
                )
                announcer.start()
                components.append(announcer)

                if cfg.enable_audio:
                    audio_recv = AudioReceiver(
                        audio_port=cfg.audio_port, initial_prefs=cfg.client_prefs
                    )
                    audio_recv.start()
                    self._audio_recv = audio_recv
                    components.append(audio_recv)

                if cfg.enable_inputs:
                    input_host = InputHost(
                        input_port=cfg.input_port,
                        layout_grid=cfg.input_grid,
                        host_name=cfg.pc_name,
                        hotkeys=cfg.hotkeys,
                    )
                    input_host.start()
                    self._input_host = input_host
                    components.append(input_host)

                print(
                    f"[FLOW] Host '{cfg.pc_name}' iniciado "
                    f"(TCP:{cfg.tcp_port}, UDP:{cfg.udp_port}, Áudio:{cfg.audio_port}, Input:{cfg.input_port})"
                )
            else:
                host_ip = cfg.host_ip.strip()
                if not host_ip:
                    raise ValueError("Informe o IP do Host antes de iniciar no modo Cliente.")

                if cfg.enable_clipboard:
                    clip_client = ClipboardClient(host_ip=host_ip, tcp_port=cfg.tcp_port)
                    clip_client.hostname = cfg.pc_name
                    clip_client.start()
                    components.append(clip_client)

                if cfg.enable_audio:
                    audio_sender = AudioSender(host_ip=host_ip, audio_port=cfg.audio_port)
                    audio_sender.hostname = cfg.pc_name
                    audio_sender.start()
                    components.append(audio_sender)

                if cfg.enable_inputs:
                    input_client = InputClient(host_ip=host_ip, input_port=cfg.input_port)
                    input_client.hostname = cfg.pc_name
                    input_client.start()
                    components.append(input_client)

                print(f"[FLOW] Cliente '{cfg.pc_name}' iniciado -> Host {host_ip}")

            self._components = components
            self._active_role = cfg.role
            self._running = True

    def stop(self) -> None:
        with self._lock:
            components = list(reversed(self._components))
            self._components.clear()
            self._audio_recv = None
            self._clip_host = None
            self._input_host = None
            self._running = False
            self._active_role = None

        for comp in components:
            try:
                stop_fn = getattr(comp, "stop", None)
                if callable(stop_fn):
                    stop_fn()
            except Exception as exc:
                print(f"[ERRO ao parar serviço] {exc}")

        if components:
            print("[FLOW] Serviços encerrados.")

    def set_client_audio(self, client_name: str, volume: int, muted: bool) -> None:
        """Apply live volume (0..100) and mute state to the running AudioReceiver."""
        with self._lock:
            audio_recv = self._audio_recv
        if audio_recv is not None:
            audio_recv.set_client_audio(client_name, volume, muted)

    def set_client_clipboard(self, client_name: str, enabled: bool) -> None:
        """Enable or disable clipboard sync for a client on the running ClipboardHost."""
        with self._lock:
            clip_host = self._clip_host
        if clip_host is not None:
            clip_host.set_client_clipboard(client_name, enabled)

    def set_hotkeys(self, hotkeys: list[dict]) -> None:
        """Apply updated hotkeys live to the running InputHost."""
        with self._lock:
            input_host = self._input_host
        if input_host is not None:
            input_host.set_hotkeys(hotkeys)

    def restart(self, cfg: FlowConfig) -> None:
        self.stop()
        # Pequena pausa para o Windows liberar as portas TCP/UDP e encerrar hooks antigos
        time.sleep(0.25)
        last_exc: Optional[Exception] = None
        for attempt in range(3):
            try:
                self.start(cfg)
                return
            except OSError as exc:
                last_exc = exc
                time.sleep(0.25 * (attempt + 1))
        if last_exc is not None:
            raise last_exc
