"""Persistent configuration management for Flow."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import os
from pathlib import Path
import socket
import sys

RUN_REG_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_REG_NAME = "Flow"

LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "Nenhum")
LANGUAGES = ("English", "Português (BR)", "Español")


def get_config_dir() -> Path:
    """Return the directory where Flow saves config.json and logs."""
    appdata = os.environ.get("APPDATA")
    if appdata:
        base = Path(appdata) / "Flow"
    else:
        base = Path.home() / ".flow"
    base.mkdir(parents=True, exist_ok=True)
    return base


def get_config_path() -> Path:
    return get_config_dir() / "config.json"


def get_log_path() -> Path:
    return get_config_dir() / "flow.log"


def get_shared_config_path() -> Path:
    """Shared ProgramData config path readable by the SYSTEM boot service."""
    program_data = os.environ.get("PROGRAMDATA")
    base = Path(program_data) / "Flow" if program_data else get_config_dir()
    return base / "config.json"


@dataclass
class FlowConfig:
    pc_name: str = ""
    language: str = "English"
    language_selected: bool = False
    port: int = 50505  # Clipboard TCP; UDP = port+1, Audio = port+2, Input = port+3
    auto_start: bool = False
    start_minimized: bool = False
    auto_start_service: bool = False
    log_level: str = "INFO"

    role: str = "host"  # "host" or "client"
    host_ip: str = ""
    use_existing_config: bool = False
    config_file_path: str = ""

    enable_inputs: bool = True
    enable_audio: bool = True
    enable_clipboard: bool = True

    # Grade 3x6 de telas: chave "linha,coluna" (ex.: "1,2") -> nome do PC
    input_grid: dict[str, str] = field(default_factory=dict)
    known_clients: list[str] = field(default_factory=list)
    # Preferências por cliente: nome -> {"ip": str, "volume": int, "muted": bool, "clipboard_enabled": bool}
    client_prefs: dict[str, dict] = field(default_factory=dict)
    # Atalhos (hotkeys) e ações configuradas no servidor
    hotkeys: list[dict] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.pc_name:
            self.pc_name = socket.gethostname()
        if not isinstance(self.input_grid, dict):
            self.input_grid = {}
        if not isinstance(self.known_clients, list):
            self.known_clients = []
        if not isinstance(self.client_prefs, dict):
            self.client_prefs = {}
        if not isinstance(self.hotkeys, list):
            self.hotkeys = []
        if not self.input_grid:
            # Host começa no centro da grade 3x6 (linha 1, coluna 2)
            self.input_grid = {"1,2": self.pc_name}
        if self.log_level not in LOG_LEVELS:
            self.log_level = "INFO"
        if self.language not in LANGUAGES:
            self.language = "English"
        self.language_selected = bool(self.language_selected)
        if self.role not in ("host", "client"):
            self.role = "host"
        try:
            self.port = int(self.port)
        except (TypeError, ValueError):
            self.port = 50505
        if not (1024 <= self.port <= 65530):
            self.port = 50505

    @property
    def tcp_port(self) -> int:
        return self.port

    @property
    def udp_port(self) -> int:
        return self.port + 1

    @property
    def audio_port(self) -> int:
        return self.port + 2

    @property
    def input_port(self) -> int:
        return self.port + 3


def load_config(path: Path | None = None) -> FlowConfig:
    cfg_path = path or get_config_path()
    if not cfg_path.exists():
        shared = get_shared_config_path()
        if path is None and shared.exists():
            cfg_path = shared
        else:
            cfg = FlowConfig()
            save_config(cfg, cfg_path)
            return cfg
    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return FlowConfig()
        valid_keys = set(FlowConfig.__dataclass_fields__.keys())
        filtered = {k: v for k, v in raw.items() if k in valid_keys}
        return FlowConfig(**filtered)
    except (OSError, json.JSONDecodeError, TypeError):
        return FlowConfig()


def load_shared_config() -> FlowConfig:
    """Load config for the SYSTEM boot service (prefers ProgramData copy)."""
    shared = get_shared_config_path()
    if shared.exists():
        return load_config(shared)
    return load_config()


def save_config(cfg: FlowConfig, path: Path | None = None) -> Path:
    cfg_path = path or get_config_path()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(asdict(cfg), indent=2, ensure_ascii=False)
    cfg_path.write_text(payload, encoding="utf-8")
    # Mirror to ProgramData so the SYSTEM boot service sees the latest settings
    if path is None:
        try:
            shared = get_shared_config_path()
            if shared.resolve() != cfg_path.resolve():
                shared.parent.mkdir(parents=True, exist_ok=True)
                shared.write_text(payload, encoding="utf-8")
        except OSError:
            pass
    return cfg_path


def apply_autostart(enabled: bool) -> bool:
    """
    Register or remove Flow from Windows Startup.
    Also registers the SYSTEM boot service (ONSTART) when running as Admin
    so Flow works on the lock screen and over elevated windows.
    """
    if sys.platform != "win32":
        return False
    ok = False
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_KEY, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                if getattr(sys, "frozen", False):
                    cmd = f'"{Path(sys.executable).resolve()}"'
                else:
                    main_script = (Path(__file__).resolve().parent.parent / "main.py").resolve()
                    python_exe = Path(sys.executable)
                    pythonw = python_exe.with_name("pythonw.exe")
                    exe = pythonw if pythonw.exists() else python_exe
                    cmd = f'"{exe}" "{main_script}"'
                winreg.SetValueEx(key, RUN_REG_NAME, 0, winreg.REG_SZ, cmd)
            else:
                try:
                    winreg.DeleteValue(key, RUN_REG_NAME)
                except FileNotFoundError:
                    pass
        ok = True
    except OSError:
        pass

    try:
        from flow.win_service import install_boot_service, is_admin, uninstall_boot_service

        if is_admin():
            if enabled:
                install_boot_service()
            else:
                uninstall_boot_service()
    except Exception:
        pass
    return ok
