"""Lifecycle manager for Flow Host and Client services."""

from __future__ import annotations

import threading
import time
import uuid
from typing import Callable, Optional

from flow import APP_VERSION
from flow.audio_stream import AudioReceiver, AudioSender
from flow.clipboard_hub import ClipboardClient, ClipboardHost
from flow.config import FlowConfig
from flow.discovery import HostAnnouncer
from flow.input_kvm import InputClient, InputHost


class FlowServiceManager:
    """Starts, stops, and restarts Flow services according to FlowConfig."""

    def __init__(self, on_state_change: Optional[Callable[[str], None]] = None) -> None:
        self._lock = threading.Lock()
        self._running = False
        self._active_role: Optional[str] = None
        self._components: list[object] = []
        self._audio_recv: Optional[AudioReceiver] = None
        self._clip_host: Optional[ClipboardHost] = None
        self._input_host: Optional[InputHost] = None
        self._on_state_change = on_state_change

    def _emit_state(self, state: str) -> None:
        cb = self._on_state_change
        if cb is not None:
            try:
                cb(state)
            except Exception:
                pass

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._running

    @property
    def active_role(self) -> Optional[str]:
        with self._lock:
            return self._active_role

    def _emit_progress(
        self,
        on_progress: Optional[Callable[[str, str, str], None]],
        step_id: str,
        label: str,
        state: str,
    ) -> None:
        if on_progress is None:
            return
        try:
            on_progress(step_id, label, state)
        except Exception:
            pass

    def start(
        self,
        cfg: FlowConfig,
        on_progress: Optional[Callable[[str, str, str], None]] = None,
    ) -> None:
        with self._lock:
            if self._running:
                return

            components: list[object] = []
            node_id = str(uuid.uuid4())

            if cfg.role == "host":
                if cfg.enable_clipboard:
                    self._emit_progress(on_progress, "clipboard", "Clipboard", "starting")
                    clip_host = ClipboardHost(
                        tcp_port=cfg.tcp_port, initial_prefs=cfg.client_prefs
                    )
                    clip_host.start()
                    node_id = clip_host.node_id_str
                    self._clip_host = clip_host
                    components.append(clip_host)
                    print(f"[CLIPBOARD] Pronto (TCP:{cfg.tcp_port})")
                    self._emit_progress(on_progress, "clipboard", "Clipboard", "done")

                self._emit_progress(on_progress, "network", "Rede e descoberta", "starting")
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
                print(f"[REDE] Descoberta ativa (UDP:{cfg.udp_port})")
                self._emit_progress(on_progress, "network", "Rede e descoberta", "done")

                if cfg.enable_audio:
                    self._emit_progress(on_progress, "audio", "Áudio", "starting")
                    audio_recv = AudioReceiver(
                        audio_port=cfg.audio_port, initial_prefs=cfg.client_prefs
                    )
                    audio_ok = audio_recv.start()
                    self._audio_recv = audio_recv
                    components.append(audio_recv)
                    if audio_ok:
                        print(f"[ÁUDIO] Pronto (TCP:{cfg.audio_port})")
                    self._emit_progress(on_progress, "audio", "Áudio", "done")

                if cfg.enable_inputs:
                    self._emit_progress(on_progress, "inputs", "Inputs (Mouse e Teclado)", "starting")
                    input_host = InputHost(
                        input_port=cfg.input_port,
                        layout_grid=cfg.input_grid,
                        host_name=cfg.pc_name,
                        hotkeys=cfg.hotkeys,
                        on_cursor_lock_changed=lambda locked: self._emit_state(
                            "locked" if locked else "normal"
                        ),
                    )
                    input_host.start()
                    self._input_host = input_host
                    components.append(input_host)
                    print(f"[INPUT] Hooks ativos e pronto (TCP:{cfg.input_port})")
                    self._emit_progress(on_progress, "inputs", "Inputs (Mouse e Teclado)", "done")

                print(
                    f"[FLOW] Host '{cfg.pc_name}' iniciado "
                    f"(TCP:{cfg.tcp_port}, UDP:{cfg.udp_port}, Áudio:{cfg.audio_port}, Input:{cfg.input_port})"
                )
            else:
                host_ip = cfg.host_ip.strip()
                if not host_ip:
                    raise ValueError("Informe o IP do Host antes de iniciar no modo Cliente.")

                if cfg.enable_clipboard:
                    self._emit_progress(on_progress, "clipboard", "Clipboard", "starting")
                    clip_client = ClipboardClient(host_ip=host_ip, tcp_port=cfg.tcp_port)
                    clip_client.hostname = cfg.pc_name
                    clip_client.start()
                    components.append(clip_client)
                    self._emit_progress(on_progress, "clipboard", "Clipboard", "done")

                if cfg.enable_audio:
                    self._emit_progress(on_progress, "audio", "Áudio", "starting")
                    audio_sender = AudioSender(host_ip=host_ip, audio_port=cfg.audio_port)
                    audio_sender.hostname = cfg.pc_name
                    audio_sender.start()
                    components.append(audio_sender)
                    self._emit_progress(on_progress, "audio", "Áudio", "done")

                if cfg.enable_inputs:
                    self._emit_progress(on_progress, "inputs", "Inputs (Mouse e Teclado)", "starting")
                    input_client = InputClient(host_ip=host_ip, input_port=cfg.input_port)
                    input_client.hostname = cfg.pc_name
                    input_client.start()
                    components.append(input_client)
                    self._emit_progress(on_progress, "inputs", "Inputs (Mouse e Teclado)", "done")

                print(f"[FLOW] Cliente '{cfg.pc_name}' iniciado -> Host {host_ip}")

            self._components = components
            self._active_role = cfg.role
            self._running = True
        self._emit_state("normal")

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
        self._emit_state("off")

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

    def get_version_status(self) -> dict:
        """Return host version, connected client versions, and any mismatched clients."""
        with self._lock:
            clip_host = self._clip_host
            input_host = self._input_host
            role = self._active_role

        versions: dict[str, str] = {}
        if role == "host":
            if clip_host is not None:
                versions.update(clip_host.get_client_versions())
            if input_host is not None:
                for name, ver in input_host.get_client_versions().items():
                    # Prefer explicit version over 'desconhecida'
                    if name not in versions or versions[name] == "desconhecida":
                        versions[name] = ver

        mismatched = [
            name for name, ver in versions.items() if ver != APP_VERSION
        ]
        return {
            "host_version": APP_VERSION,
            "client_versions": versions,
            "mismatched_clients": mismatched,
        }

    def restart(
        self,
        cfg: FlowConfig,
        on_progress: Optional[Callable[[str, str, str], None]] = None,
    ) -> None:
        self._emit_progress(on_progress, "stopping", "Encerrando serviços anteriores", "starting")
        self.stop()
        # Pequena pausa para o Windows liberar as portas TCP/UDP e encerrar hooks antigos
        time.sleep(0.25)
        last_exc: Optional[Exception] = None
        for attempt in range(3):
            try:
                self.start(cfg, on_progress=on_progress)
                return
            except OSError as exc:
                last_exc = exc
                time.sleep(0.25 * (attempt + 1))
        if last_exc is not None:
            raise last_exc
