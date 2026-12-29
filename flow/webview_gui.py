"""
Native HTML/CSS GUI launcher for Flow using pywebview (Edge WebView2 on Windows).

Renders flow/ui/index.html pixel-for-pixel with all real Flow Host/Client services,
system tray icon, taskbar support, and secondary dialogs wired via FlowWebAPI.
"""

from __future__ import annotations

from pathlib import Path
import ctypes
import json
import os
import sys
import threading
import tkinter as tk
from typing import Optional

from flow import APP_VERSION
from flow.config import (
    LANGUAGES,
    FlowConfig,
    apply_autostart,
    get_config_dir,
    load_config,
    save_config,
)
from flow.discovery import get_default_ipv4, get_local_ipv4s
from flow.input_injector import list_monitors
from flow.logger import FlowLogger, StdoutLogStream
from flow.service import FlowServiceManager
from flow.tray import SystemTrayIcon
from flow.updater import (
    UpdateInfo,
    check_for_update,
    download_and_apply_exe_update,
    download_and_apply_update,
    relaunch_app,
)

try:
    import webview  # type: ignore[import-not-found]
except ImportError:
    webview = None  # type: ignore[assignment]

UI_HTML_PATH = Path(__file__).resolve().parent / "ui" / "index.html"
CONFIG_HTML_PATH = Path(__file__).resolve().parent / "ui" / "config.html"
SERVER_HTML_PATH = Path(__file__).resolve().parent / "ui" / "server_config.html"
PROJECT_ROOT = (
    Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    if getattr(sys, "frozen", False)
    else Path(__file__).resolve().parent.parent
)
FAVICON_PATH = PROJECT_ROOT / "favicon.ico"
FAVICON_OFF_PATH = PROJECT_ROOT / "faviconOff.ico"
FAVICON_LOCK_PATH = PROJECT_ROOT / "faviconCursorBlock.ico"

STATE_FAVICONS = {
    "normal": FAVICON_PATH,
    "off": FAVICON_OFF_PATH,
    "locked": FAVICON_LOCK_PATH,
}


def is_webview_available() -> bool:
    return webview is not None


def _set_windows_app_id(app_id: str = "RafaelParoni.Flow") -> None:
    """Separates the taskbar button/icon from python.exe on Windows."""
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(app_id)
    except Exception:
        pass


def _apply_taskbar_icon(window_title: str, ico_path: Path) -> None:
    """Force ICON_BIG and ICON_SMALL on the native HWND via WM_SETICON."""
    if sys.platform != "win32" or not ico_path.exists():
        return
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.FindWindowW(None, window_title)
        if not hwnd:
            return
        IMAGE_ICON = 1
        LR_LOADFROMFILE = 0x00000010
        WM_SETICON = 0x0080
        ICON_SMALL = 0
        ICON_BIG = 1
        hicon_big = user32.LoadImageW(None, str(ico_path), IMAGE_ICON, 256, 256, LR_LOADFROMFILE)
        hicon_sm = user32.LoadImageW(None, str(ico_path), IMAGE_ICON, 32, 32, LR_LOADFROMFILE)
        if hicon_big:
            user32.SendMessageW(hwnd, WM_SETICON, ICON_BIG, hicon_big)
        if hicon_sm:
            user32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL, hicon_sm)
    except Exception:
        pass


class _FlowWebAPI:
    """JavaScript <-> Python bridge exposed at window.pywebview.api."""

    def __init__(self, window, cfg: FlowConfig, logger: FlowLogger, service: FlowServiceManager, tray: SystemTrayIcon) -> None:
        self._window = window
        self._config_window = None
        self._server_window = None
        self.cfg = cfg
        self.logger = logger
        self.service = service
        self.tray = tray
        self._orig_stdout = sys.stdout
        self._orig_stderr = sys.stderr
        self._pending_update: Optional[UpdateInfo] = None

    def set_window(self, window) -> None:
        self._window = window

    def get_initial_state(self) -> dict:
        local_ips = get_local_ipv4s()
        default_ip = get_default_ipv4()
        if default_ip and default_ip not in local_ips:
            local_ips.insert(0, default_ip)
        return {
            "pc_name": self.cfg.pc_name,
            "language": self.cfg.language,
            "language_selected": self.cfg.language_selected,
            "role": self.cfg.role,
            "host_ip": self.cfg.host_ip,
            "use_existing_config": self.cfg.use_existing_config,
            "config_file_path": self.cfg.config_file_path,
            "enable_inputs": self.cfg.enable_inputs,
            "enable_audio": self.cfg.enable_audio,
            "enable_clipboard": self.cfg.enable_clipboard,
            "auto_start_service": self.cfg.auto_start_service,
            "local_ips": local_ips,
            "default_ip": default_ip,
            "running": self.service.is_running,
        }

    def _broadcast_language(self, lang: str) -> None:
        self.tray.set_language(lang)
        js = f"window.onLanguageFromHost && window.onLanguageFromHost({json.dumps(lang)})"
        for win in (self._window, self._config_window, self._server_window):
            if self._window_alive(win):
                try:
                    win.evaluate_js(js)
                except Exception:
                    pass

    def set_language(self, language: str, mark_selected: bool = True) -> dict:
        lang = str(language)
        if lang not in LANGUAGES:
            lang = "English"
        self.cfg.language = lang
        if mark_selected:
            self.cfg.language_selected = True
        save_config(self.cfg)
        self._broadcast_language(lang)
        return {"ok": True, "language": lang}

    def save_ui_state(self, state: dict) -> dict:
        self.cfg.role = str(state.get("role", self.cfg.role))
        self.cfg.host_ip = str(state.get("host_ip", self.cfg.host_ip)).strip()
        self.cfg.use_existing_config = bool(state.get("use_existing_config", self.cfg.use_existing_config))
        self.cfg.config_file_path = str(state.get("config_file_path", self.cfg.config_file_path)).strip()
        self.cfg.enable_inputs = bool(state.get("enable_inputs", self.cfg.enable_inputs))
        self.cfg.enable_audio = bool(state.get("enable_audio", self.cfg.enable_audio))
        self.cfg.enable_clipboard = bool(state.get("enable_clipboard", self.cfg.enable_clipboard))
        save_config(self.cfg)
        return {"ok": True}

    def browse_config_file(self) -> str:
        if self._window is None:
            return ""
        result = self._window.create_file_dialog(
            webview.OPEN_DIALOG,
            directory=str(get_config_dir()),
            allow_multiple=False,
            file_types=("Arquivos JSON (*.json)", "Todos os arquivos (*.*)"),
        )
        if result and len(result) > 0:
            return str(result[0])
        return ""

    def _emit_startup_progress(self, step_id: str, label: str, state: str) -> None:
        win = self._window
        if win is None:
            return
        try:
            js = (
                "window.onStartupProgress && window.onStartupProgress("
                f"{json.dumps(step_id)}, {json.dumps(label)}, {json.dumps(state)})"
            )
            win.evaluate_js(js)
        except Exception:
            pass

    def _emit_startup_done(self, kind: str, ok: bool, error: str = "") -> None:
        win = self._window
        if win is None:
            return
        try:
            js = (
                "window.onStartupDone && window.onStartupDone("
                f"{json.dumps(kind)}, {json.dumps(ok)}, {json.dumps(error)})"
            )
            win.evaluate_js(js)
        except Exception:
            pass

    def start_service_async(self, state: dict) -> dict:
        self.save_ui_state(state)

        def _worker() -> None:
            try:
                self.service.start(self.cfg, on_progress=self._emit_startup_progress)
                self._emit_startup_done("start", True)
            except Exception as exc:
                self._emit_startup_done("start", False, str(exc))

        threading.Thread(target=_worker, name="FlowStartWorker", daemon=True).start()
        return {"started": True}

    def restart_service_async(self, state: dict) -> dict:
        self.save_ui_state(state)

        def _worker() -> None:
            try:
                self.service.restart(self.cfg, on_progress=self._emit_startup_progress)
                self._emit_startup_done("restart", True)
            except Exception as exc:
                self._emit_startup_done("restart", False, str(exc))

        threading.Thread(target=_worker, name="FlowRestartWorker", daemon=True).start()
        return {"started": True}

    def start_service(self, state: dict) -> dict:
        self.save_ui_state(state)
        try:
            self.service.start(self.cfg, on_progress=self._emit_startup_progress)
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def stop_service(self) -> dict:
        self.service.stop()
        return {"ok": True}

    def restart_service(self, state: dict) -> dict:
        self.save_ui_state(state)
        try:
            self.service.restart(self.cfg, on_progress=self._emit_startup_progress)
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def _run_tk_dialog(self, builder_name: str) -> None:
        def _worker() -> None:
            try:
                from flow.gui import FlowApp
                from flow.theme import apply_theme

                root = tk.Tk()
                root.withdraw()
                app = FlowApp.__new__(FlowApp)
                app.root = root
                app.cfg = self.cfg
                app.logger = self.logger
                app.service = self.service
                app._log_window = None
                app._log_text = None
                app._host_cfg_window = None
                app._pc_cfg_window = None
                apply_theme(root)
                getattr(app, builder_name)()
                win = getattr(app, {
                    "open_pc_settings": "_pc_cfg_window",
                    "open_host_settings": "_host_cfg_window",
                    "open_log_window": "_log_window",
                }[builder_name])
                if win is not None:
                    win.protocol("WM_DELETE_WINDOW", lambda: (win.destroy(), root.quit()))
                    win.bind("<Destroy>", lambda e: root.quit() if e.widget is win else None)
                root.mainloop()
                root.destroy()
                if self._window is not None:
                    try:
                        self._window.evaluate_js(
                            f"document.getElementById('pc-name-badge').textContent = {self.cfg.pc_name!r};"
                        )
                    except Exception:
                        pass
            except Exception as exc:
                print(f"[ERRO ao abrir janela '{builder_name}'] {exc}")

        threading.Thread(target=_worker, daemon=True).start()

    def get_config(self) -> dict:
        return {
            "pc_name": self.cfg.pc_name,
            "language": self.cfg.language,
            "port": self.cfg.port,
            "auto_start": self.cfg.auto_start,
            "start_minimized": self.cfg.start_minimized,
            "auto_start_service": self.cfg.auto_start_service,
            "log_level": self.cfg.log_level,
            "app_version": APP_VERSION,
        }

    def save_pc_config(self, data: dict) -> dict:
        try:
            port_val = int(data.get("port", self.cfg.port))
            if not (1024 <= port_val <= 65530):
                return {"ok": False, "error": "Porta inválida (use entre 1024 e 65530)."}
        except (TypeError, ValueError):
            return {"ok": False, "error": "Porta inválida."}

        self.cfg.pc_name = str(data.get("pc_name", "")).strip() or self.cfg.pc_name
        lang = str(data.get("language", self.cfg.language))
        self.cfg.language = lang if lang in LANGUAGES else "English"
        self.cfg.language_selected = True
        self.cfg.port = port_val
        self.cfg.auto_start = bool(data.get("auto_start", self.cfg.auto_start))
        self.cfg.start_minimized = bool(data.get("start_minimized", self.cfg.start_minimized))
        self.cfg.auto_start_service = bool(data.get("auto_start_service", self.cfg.auto_start_service))
        self.cfg.log_level = str(data.get("log_level", self.cfg.log_level))
        self.logger.set_level(self.cfg.log_level)

        save_config(self.cfg)
        apply_autostart(self.cfg.auto_start)
        self.logger.log("Configuração salva.", level="INFO")
        self._broadcast_language(self.cfg.language)

        if self._window is not None:
            try:
                self._window.evaluate_js(
                    f"document.getElementById('pc-name-badge').textContent = {self.cfg.pc_name!r};"
                )
            except Exception:
                pass
        return {"ok": True}

    def _destroy_window_async(self, win) -> None:
        def _do_destroy() -> None:
            try:
                win.destroy()
            except Exception:
                pass

        t = threading.Timer(0.05, _do_destroy)
        t.daemon = True
        t.start()

    def _window_alive(self, win) -> bool:
        if win is None or webview is None:
            return False
        try:
            return win in webview.windows
        except Exception:
            return False

    def close_config_window(self) -> None:
        win = self._config_window
        self._config_window = None
        if win is not None:
            self._destroy_window_async(win)

    def open_pc_settings(self) -> None:
        if self._window_alive(self._config_window):
            try:
                self._config_window.show()
                return
            except Exception:
                self._config_window = None
        else:
            self._config_window = None

        win = webview.create_window(
            "Flow — Configuração",
            url=CONFIG_HTML_PATH.as_uri(),
            width=510,
            height=575,
            resizable=False,
            frameless=True,
            easy_drag=False,
            background_color="#181816",
            js_api=self,
        )

        def _on_closed() -> None:
            if self._config_window is win:
                self._config_window = None

        try:
            win.events.closed += _on_closed
        except Exception:
            pass
        self._config_window = win

    def get_version_status(self) -> dict:
        return self.service.get_version_status()

    def check_update(self) -> dict:
        info = check_for_update(APP_VERSION)
        if info is None:
            self._pending_update = None
            return {"available": False, "current_version": APP_VERSION}
        self._pending_update = info
        return info.to_dict()

    def install_update(self) -> dict:
        info = self._pending_update
        if info is None:
            info = check_for_update(APP_VERSION)
            if info is None:
                return {"ok": False, "error": "Nenhuma atualização disponível."}

        def _emit(msg: str, done: bool = False, ok: bool = True) -> None:
            win = self._window
            if win is None:
                return
            try:
                win.evaluate_js(
                    "window.onUpdateStatus && window.onUpdateStatus("
                    f"{json.dumps(msg)}, {json.dumps(done)}, {json.dumps(ok)})"
                )
            except Exception:
                pass

        def _worker() -> None:
            try:
                is_frozen = bool(getattr(sys, "frozen", False))
                if is_frozen and info.exe_url:
                    download_and_apply_exe_update(
                        info.exe_url,
                        exe_name=info.exe_name or "Flow.exe",
                        on_progress=lambda m: _emit(m),
                    )
                    _emit("Atualização concluída! Reiniciando o Flow...", done=True, ok=True)
                    self.logger.log(f"Flow atualizado (.exe) para v{info.version}. Reiniciando...", level="INFO")
                    self.service.stop()
                    self.tray.stop()
                    if self._window is not None:
                        self._destroy_window_async(self._window)
                    threading.Timer(0.45, lambda: os._exit(0)).start()
                    return

                download_and_apply_update(info.zip_url, on_progress=lambda m: _emit(m))
                _emit("Atualização concluída! Reiniciando o Flow...", done=True, ok=True)
                self.logger.log(f"Flow atualizado para v{info.version}. Reiniciando...", level="INFO")
                self.service.stop()
                self.tray.stop()
                relaunch_app()
                if self._window is not None:
                    self._destroy_window_async(self._window)
            except Exception as exc:
                _emit(f"Erro ao atualizar: {exc}", done=True, ok=False)

        threading.Thread(target=_worker, name="FlowUpdater", daemon=True).start()
        return {"started": True}

    def get_server_settings(self) -> dict:
        monitors = [
            {
                "index": m.index,
                "width": m.width,
                "height": m.height,
                "is_primary": m.is_primary,
            }
            for m in list_monitors()
        ]
        ver_status = self.service.get_version_status()
        host_version = ver_status.get("host_version", APP_VERSION)
        client_versions = ver_status.get("client_versions", {})

        # Combine known_clients, connected clients, and any names placed in the grid
        client_names: list[str] = []
        for name in self.cfg.known_clients:
            if name != self.cfg.pc_name and name not in client_names:
                client_names.append(name)
        for name in self.cfg.input_grid.values():
            if name != self.cfg.pc_name and name not in client_names:
                client_names.append(name)
        for name in client_versions.keys():
            if name != self.cfg.pc_name and name not in client_names:
                client_names.append(name)

        clients = []
        for name in client_names:
            pref = self.cfg.client_prefs.get(name, {})
            ver = client_versions.get(name, "")
            clients.append(
                {
                    "id": name,
                    "ip": str(pref.get("ip", "")),
                    "volume": int(pref.get("volume", 80)),
                    "muted": bool(pref.get("muted", False)),
                    "clipboardEnabled": bool(pref.get("clipboard_enabled", True)),
                    "version": ver,
                    "versionMismatch": bool(ver) and ver != host_version,
                }
            )
        return {
            "host_id": self.cfg.pc_name,
            "host_version": host_version,
            "language": self.cfg.language,
            "monitors": monitors,
            "input_grid": dict(self.cfg.input_grid),
            "clients": clients,
            "hotkeys": list(self.cfg.hotkeys),
        }

    def save_server_settings(self, payload: dict) -> dict:
        input_grid = payload.get("input_grid")
        clients = payload.get("clients")
        hotkeys = payload.get("hotkeys")
        if isinstance(input_grid, dict):
            self.cfg.input_grid = {str(k): str(v) for k, v in input_grid.items()}
        if isinstance(clients, list):
            names: list[str] = []
            prefs: dict[str, dict] = {}
            for c in clients:
                if not isinstance(c, dict) or not c.get("id"):
                    continue
                cid = str(c["id"]).strip()
                if not cid or cid == self.cfg.pc_name:
                    continue
                names.append(cid)
                prefs[cid] = {
                    "ip": str(c.get("ip", "")).strip(),
                    "volume": max(0, min(100, int(c.get("volume", 80)))),
                    "muted": bool(c.get("muted", False)),
                    "clipboard_enabled": bool(c.get("clipboardEnabled", True)),
                }
            self.cfg.known_clients = names
            self.cfg.client_prefs = prefs
            for cid, p in prefs.items():
                self.service.set_client_audio(cid, p["volume"], p["muted"])
                self.service.set_client_clipboard(cid, p["clipboard_enabled"])
        if isinstance(hotkeys, list):
            self.cfg.hotkeys = [hk for hk in hotkeys if isinstance(hk, dict)]
            self.service.set_hotkeys(self.cfg.hotkeys)
        save_config(self.cfg)
        self.logger.log("Configurações do servidor (Input/Atalhos/Áudio/Clipboard) salvas.", level="INFO")
        return {"ok": True}

    def set_hotkeys(self, hotkeys: list) -> dict:
        if isinstance(hotkeys, list):
            self.cfg.hotkeys = [hk for hk in hotkeys if isinstance(hk, dict)]
            self.service.set_hotkeys(self.cfg.hotkeys)
        return {"ok": True}

    def set_client_audio(self, client_name: str, volume: int, muted: bool) -> dict:
        cid = str(client_name).strip()
        vol = max(0, min(100, int(volume)))
        is_muted = bool(muted)
        if cid:
            pref = dict(self.cfg.client_prefs.get(cid, {}))
            pref["volume"] = vol
            pref["muted"] = is_muted
            self.cfg.client_prefs[cid] = pref
            self.service.set_client_audio(cid, vol, is_muted)
        return {"ok": True}

    def set_client_clipboard(self, client_name: str, enabled: bool) -> dict:
        cid = str(client_name).strip()
        is_enabled = bool(enabled)
        if cid:
            pref = dict(self.cfg.client_prefs.get(cid, {}))
            pref["clipboard_enabled"] = is_enabled
            self.cfg.client_prefs[cid] = pref
            self.service.set_client_clipboard(cid, is_enabled)
        return {"ok": True}

    def minimize_server_window(self) -> None:
        if self._server_window is not None:
            try:
                self._server_window.minimize()
            except Exception:
                pass

    def close_server_window(self) -> None:
        win = self._server_window
        self._server_window = None
        if win is not None:
            self._destroy_window_async(win)

    def open_server_settings(self) -> None:
        if self._window_alive(self._server_window):
            try:
                self._server_window.show()
                return
            except Exception:
                self._server_window = None
        else:
            self._server_window = None

        win = webview.create_window(
            "Flow — Configurações do servidor",
            url=SERVER_HTML_PATH.as_uri(),
            width=840,
            height=640,
            resizable=False,
            frameless=True,
            easy_drag=False,
            background_color="#181816",
            js_api=self,
        )

        def _on_closed() -> None:
            if self._server_window is win:
                self._server_window = None

        try:
            win.events.closed += _on_closed
        except Exception:
            pass
        self._server_window = win

    def open_logs(self) -> None:
        self._run_tk_dialog("open_log_window")

    def minimize_window(self) -> None:
        if self._window is not None:
            self._window.minimize()

    def hide_window(self) -> None:
        if self._window is not None:
            self._window.hide()

    def show_window(self) -> None:
        if self._window is not None:
            self._window.show()

    def bring_to_front_briefly(self, duration: float = 2.2) -> dict:
        """Temporarily raises the main window above others while starting/restarting."""
        win = self._window
        if win is None:
            return {"ok": False}
        try:
            win.show()
            try:
                win.restore()
            except Exception:
                pass
            win.on_top = True
            self._top_seq = getattr(self, "_top_seq", 0) + 1
            seq = self._top_seq

            def _release() -> None:
                if getattr(self, "_top_seq", 0) == seq and self._window is win:
                    try:
                        win.on_top = False
                    except Exception:
                        pass

            t = threading.Timer(max(0.5, float(duration)), _release)
            t.daemon = True
            t.start()
            return {"ok": True}
        except Exception:
            return {"ok": False}

    def exit_app(self) -> None:
        save_config(self.cfg)
        self.service.stop()
        self.tray.stop()
        sys.stdout = self._orig_stdout
        sys.stderr = self._orig_stderr
        if self._window is not None:
            self._window.destroy()


def run_webview_gui() -> int:
    if webview is None:
        raise RuntimeError("pywebview não instalado. Execute: pip install pywebview")

    _set_windows_app_id("RafaelParoni.Flow")

    cfg = load_config()
    if cfg.auto_start:
        # Garante que o espelho em %PROGRAMDATA% e o FlowBootService estejam registrados
        # assim que o Flow abrir com permissão de Administrador.
        save_config(cfg)
        apply_autostart(True)
    logger = FlowLogger(log_level=cfg.log_level)
    sys.stdout = StdoutLogStream(logger, sys.stdout)  # type: ignore[assignment]
    sys.stderr = StdoutLogStream(logger, sys.stderr)  # type: ignore[assignment]
    api_holder: dict[str, Optional[_FlowWebAPI]] = {"api": None}
    tray = SystemTrayIcon(
        tooltip="Flow",
        on_open=lambda: api_holder["api"].show_window() if api_holder["api"] else None,
        on_exit=lambda: api_holder["api"].exit_app() if api_holder["api"] else None,
        language=cfg.language,
    )
    tray.start()

    window_holder: dict[str, object] = {"window": None}
    current_icon_state: dict[str, str] = {"state": "off"}

    def _on_service_state(state: str) -> None:
        normalized = state if state in STATE_FAVICONS else "normal"
        current_icon_state["state"] = normalized
        tray.set_state(normalized)
        _apply_taskbar_icon("Flow", STATE_FAVICONS[normalized])
        win = window_holder["window"]
        if win is not None:
            try:
                win.evaluate_js(
                    f"window.onAppIconState && window.onAppIconState({json.dumps(normalized)})"
                )
            except Exception:
                pass

    service = FlowServiceManager(on_state_change=_on_service_state)

    api = _FlowWebAPI(None, cfg, logger, service, tray)
    api_holder["api"] = api

    window = webview.create_window(
        "Flow",
        url=UI_HTML_PATH.as_uri(),
        width=790,
        height=545,
        resizable=False,
        frameless=True,
        easy_drag=False,
        background_color="#181816",
        js_api=api,
        hidden=cfg.start_minimized,
    )
    window_holder["window"] = window
    api.set_window(window)

    def _on_shown() -> None:
        _apply_taskbar_icon("Flow", STATE_FAVICONS.get(current_icon_state["state"], FAVICON_OFF_PATH))

    try:
        window.events.shown += _on_shown
    except Exception:
        pass

    # Se estiver configurado para iniciar minimizado E já dar start nos serviços,
    # inicia direto no Python (sem esperar o usuário abrir a janela).
    if cfg.auto_start_service and cfg.start_minimized:
        def _autostart_worker() -> None:
            try:
                service.start(cfg)
            except Exception as exc:
                logger.log(f"Erro ao iniciar serviços automaticamente: {exc}", level="ERROR")

        threading.Thread(target=_autostart_worker, name="FlowAutoStart", daemon=True).start()

    start_kwargs = {"debug": False}
    if FAVICON_PATH.exists():
        start_kwargs["icon"] = str(FAVICON_PATH)
    webview.start(**start_kwargs)
    tray.stop()
    service.stop()
    return 0
