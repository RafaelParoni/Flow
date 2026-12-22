"""Flow desktop GUI styled exactly after the dark-slate + cyan mockup."""

from __future__ import annotations

import os
import subprocess
import sys
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, simpledialog, ttk
from typing import Optional

from flow.config import (
    FlowConfig,
    LANGUAGES,
    LOG_LEVELS,
    apply_autostart,
    get_config_dir,
    load_config,
    save_config,
)
from flow.discovery import get_default_ipv4, get_local_ipv4s
from flow.input_injector import list_monitors
from flow.logger import FlowLogger, StdoutLogStream
from flow.service import FlowServiceManager
from flow.theme import (
    ACCENT,
    ACCENT_TEXT,
    BG_APP,
    BG_BUTTON,
    BG_CARD,
    BG_CARD_ACTIVE,
    BG_HOVER,
    BG_INPUT,
    BG_IP_PILL,
    BG_PILL,
    BORDER,
    BORDER_ACTIVE,
    BORDER_IP_PILL,
    BORDER_SUBTLE,
    FONT_FAMILY,
    FONT_MONO,
    GRID_CLIENT_BG,
    GRID_CLIENT_FG,
    GRID_EMPTY_BG,
    GRID_EMPTY_BORDER,
    GRID_HOST_BG,
    GRID_HOST_FG,
    ModernCheckbox,
    ModernRadio,
    ModernTogglePill,
    SUCCESS,
    TEXT_MUTED,
    TEXT_PRIMARY,
    TEXT_SECONDARY,
    apply_dark_titlebar,
    apply_theme,
    ensure_taskbar_icon,
    make_card,
    minimize_window,
)
from flow.tray import SystemTrayIcon

WIN_W = 760
WIN_H = 490
CFG_PLACEHOLDER = "Nenhum arquivo selecionado"
IP_PLACEHOLDER = "Ex: 192.168.15.114"


def _open_folder(path) -> None:
    try:
        if sys.platform == "win32":
            os.startfile(str(path))
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(path)])
        else:
            subprocess.Popen(["xdg-open", str(path)])
    except OSError as exc:
        messagebox.showerror("Flow", f"Não foi possível abrir a pasta:\n{exc}")


class _StyledEntry(ttk.Entry):
    """Entry with clean placeholder text that doesn't pollute real values."""

    def __init__(self, parent: tk.Misc, variable: tk.StringVar, placeholder: str = "", **kw) -> None:
        self._real_var = variable
        self._placeholder = placeholder
        self._showing_placeholder = False
        super().__init__(parent, **kw)

        self.bind("<FocusIn>", self._on_focus_in)
        self.bind("<FocusOut>", self._on_focus_out)
        self._refresh_from_var()

    def _refresh_from_var(self) -> None:
        val = self._real_var.get()
        if val:
            self._showing_placeholder = False
            self.delete(0, "end")
            self.insert(0, val)
        else:
            self._show_placeholder()

    def _show_placeholder(self) -> None:
        self._showing_placeholder = True
        was_disabled = str(self.cget("state")) == "disabled"
        if was_disabled:
            super().configure(state="normal")
        self.delete(0, "end")
        if self._placeholder:
            self.insert(0, self._placeholder)
        if was_disabled:
            super().configure(state="disabled")

    def _on_focus_in(self, _e: tk.Event) -> None:
        if self._showing_placeholder:
            self.delete(0, "end")
            self._showing_placeholder = False

    def _on_focus_out(self, _e: tk.Event) -> None:
        text = self.get().strip()
        if not text:
            self._real_var.set("")
            self._show_placeholder()
        else:
            self._showing_placeholder = False
            self._real_var.set(text)

    def get_real_value(self) -> str:
        if self._showing_placeholder:
            return ""
        return self.get().strip()

    def set_real_value(self, value: str) -> None:
        self._real_var.set(value)
        was_disabled = str(self.cget("state")) == "disabled"
        if was_disabled:
            super().configure(state="normal")
        self.delete(0, "end")
        if value:
            self._showing_placeholder = False
            self.insert(0, value)
        else:
            self._show_placeholder()
        if was_disabled:
            super().configure(state="disabled")


class FlowApp:
    """Flow main window matching the mockup and background tray controller."""

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("Flow")
        self.root.resizable(False, False)
        self.root.overrideredirect(True)
        self.root.protocol("WM_DELETE_WINDOW", self.hide_to_tray)

        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        self.root.geometry(f"{WIN_W}x{WIN_H}+{(sw - WIN_W) // 2}+{(sh - WIN_H) // 2}")

        apply_theme(self.root)

        self.cfg: FlowConfig = load_config()
        self.logger = FlowLogger(log_level=self.cfg.log_level)
        self._orig_stdout = sys.stdout
        self._orig_stderr = sys.stderr
        sys.stdout = StdoutLogStream(self.logger, self._orig_stdout)  # type: ignore[assignment]
        sys.stderr = StdoutLogStream(self.logger, self._orig_stderr)  # type: ignore[assignment]

        self.service = FlowServiceManager()
        self.tray = SystemTrayIcon(
            tooltip="Flow",
            on_open=lambda: self.root.after(0, self.show_window),
            on_exit=lambda: self.root.after(0, self.exit_app),
        )
        self.tray.start()

        self._log_window: Optional[tk.Toplevel] = None
        self._log_text: Optional[scrolledtext.ScrolledText] = None
        self._host_cfg_window: Optional[tk.Toplevel] = None
        self._pc_cfg_window: Optional[tk.Toplevel] = None
        self._drag_offset = (0, 0)

        # Tk variables
        self.role_var = tk.StringVar(value=self.cfg.role)
        self.host_ip_var = tk.StringVar(value=self.cfg.host_ip)
        self.use_existing_cfg_var = tk.BooleanVar(value=self.cfg.use_existing_config)
        self.cfg_file_path_var = tk.StringVar(value=self.cfg.config_file_path)
        self.inputs_var = tk.BooleanVar(value=self.cfg.enable_inputs)
        self.audio_var = tk.BooleanVar(value=self.cfg.enable_audio)
        self.clipboard_var = tk.BooleanVar(value=self.cfg.enable_clipboard)
        self.status_var = tk.StringVar(value="Parado")

        self._build_ui()
        self._on_role_changed()
        self.logger.add_listener(self._on_log_line)
        apply_dark_titlebar(self.root)
        ensure_taskbar_icon(self.root)
        self.root.after(20, lambda: ensure_taskbar_icon(self.root))

        if self.cfg.start_minimized:
            self.root.after(50, self.hide_to_tray)

    def _start_drag(self, event: tk.Event) -> None:
        self._drag_offset = (event.x_root - self.root.winfo_x(), event.y_root - self.root.winfo_y())

    def _do_drag(self, event: tk.Event) -> None:
        x = event.x_root - self._drag_offset[0]
        y = event.y_root - self._drag_offset[1]
        self.root.geometry(f"+{x}+{y}")

    def _set_status(self, text: str, running: bool) -> None:
        self.status_var.set(text)
        if text == "Reiniciando...":
            pill_bg, pill_border, dot_fg, text_fg = "#2c271c", "#6b5620", "#fbbf24", "#fde68a"
        elif running:
            pill_bg, pill_border, dot_fg, text_fg = "#112a3d", "#1c5772", SUCCESS, TEXT_PRIMARY
        else:
            pill_bg, pill_border, dot_fg, text_fg = "#192434", "#253445", TEXT_MUTED, TEXT_SECONDARY
        self._status_dot.configure(bg=pill_bg, fg=dot_fg)
        self._status_text.configure(bg=pill_bg, fg=text_fg)
        parent = self._status_dot.master
        if isinstance(parent, tk.Frame):
            parent.configure(bg=pill_bg, highlightbackground=pill_border)

    def _paint_bg_recursive(self, widget: tk.Misc, bg: str) -> None:
        for child in widget.winfo_children():
            if isinstance(child, (ModernCheckbox, ModernRadio)):
                child.set_bg(bg)
            elif isinstance(child, tk.Frame) and child not in (self._host_ip_pill, self._client_name_pill):
                child.configure(bg=bg)
                self._paint_bg_recursive(child, bg)
            elif isinstance(child, tk.Label) and child not in (
                self._default_ip_lbl,
                self._client_name_lbl,
            ):
                child.configure(bg=bg)

    def _build_ui(self) -> None:
        outer = tk.Frame(
            self.root,
            bg=BG_APP,
            highlightbackground="#1C2938",
            highlightthickness=1,
            bd=0,
        )
        outer.pack(fill="both", expand=True)

        # --- Top header bar ---
        top_bar = tk.Frame(outer, bg=BG_APP, padx=22, pady=16)
        top_bar.pack(fill="x")
        top_bar.bind("<ButtonPress-1>", self._start_drag)
        top_bar.bind("<B1-Motion>", self._do_drag)

        flow_menubtn = tk.Menubutton(
            top_bar,
            text="Flow ▾",
            bg=BG_APP,
            fg=TEXT_PRIMARY,
            activebackground=BG_HOVER,
            activeforeground=TEXT_PRIMARY,
            font=(FONT_FAMILY, 11, "bold"),
            bd=0,
            highlightthickness=0,
            padx=6,
            pady=2,
            cursor="hand2",
            relief="flat",
        )
        flow_menu = tk.Menu(flow_menubtn, tearoff=False)
        flow_menu.add_command(label="Configuração", command=self.open_pc_settings)
        flow_menu.add_command(label="Log", command=self.open_log_window)
        flow_menu.add_separator()
        flow_menu.add_command(label="Esconder", command=self.hide_to_tray)
        flow_menu.add_command(label="Sair", command=self.exit_app)
        flow_menubtn.configure(menu=flow_menu)
        flow_menubtn.pack(side="left", padx=(0, 14))

        # Status pill right next to Flow ▾
        status_pill = tk.Frame(
            top_bar,
            bg=BG_PILL,
            highlightbackground="#253445",
            highlightthickness=1,
            padx=12,
            pady=4,
        )
        status_pill.pack(side="left")
        status_pill.bind("<ButtonPress-1>", self._start_drag)
        status_pill.bind("<B1-Motion>", self._do_drag)

        self._status_dot = tk.Label(
            status_pill, text="●", bg=BG_PILL, fg="#64748B", font=(FONT_FAMILY, 8)
        )
        self._status_dot.pack(side="left", padx=(0, 6))
        self._status_dot.bind("<ButtonPress-1>", self._start_drag)
        self._status_dot.bind("<B1-Motion>", self._do_drag)

        self._status_text = tk.Label(
            status_pill,
            textvariable=self.status_var,
            bg=BG_PILL,
            fg=TEXT_SECONDARY,
            font=(FONT_FAMILY, 9),
        )
        self._status_text.pack(side="left")
        self._status_text.bind("<ButtonPress-1>", self._start_drag)
        self._status_text.bind("<B1-Motion>", self._do_drag)

        # Window controls on top-right: Minimize (—) and Hide/Close (×)
        win_btns = tk.Frame(top_bar, bg=BG_APP)
        win_btns.pack(side="right")

        min_btn = tk.Label(
            win_btns,
            text="—",
            bg=BG_APP,
            fg=TEXT_SECONDARY,
            font=(FONT_FAMILY, 10),
            cursor="hand2",
            width=3,
            pady=2,
        )
        min_btn.pack(side="left", padx=(0, 4))
        min_btn.bind("<Button-1>", lambda _e: self.minimize_to_taskbar())
        min_btn.bind("<Enter>", lambda _e: min_btn.configure(bg=BG_HOVER, fg=TEXT_PRIMARY))
        min_btn.bind("<Leave>", lambda _e: min_btn.configure(bg=BG_APP, fg=TEXT_SECONDARY))

        close_btn = tk.Label(
            win_btns,
            text="✕",
            bg=BG_APP,
            fg=TEXT_SECONDARY,
            font=(FONT_FAMILY, 10),
            cursor="hand2",
            width=3,
            pady=2,
        )
        close_btn.pack(side="left")
        close_btn.bind("<Button-1>", lambda _e: self.hide_to_tray())
        close_btn.bind("<Enter>", lambda _e: close_btn.configure(bg="#B91C1C", fg="#FFFFFF"))
        close_btn.bind("<Leave>", lambda _e: close_btn.configure(bg=BG_APP, fg=TEXT_SECONDARY))

        # --- Content wrapper ---
        content = tk.Frame(outer, bg=BG_APP, padx=22)
        content.pack(fill="both", expand=True)

        # --- Card 1: Host | Cliente split card ---
        mode_card = tk.Frame(
            content,
            bg=BG_CARD,
            highlightbackground=BORDER,
            highlightthickness=1,
            bd=0,
        )
        mode_card.pack(fill="x", pady=(4, 16))
        mode_card.columnconfigure(0, weight=1, uniform="half")
        mode_card.columnconfigure(1, weight=0)
        mode_card.columnconfigure(2, weight=1, uniform="half")

        # Left column wrapper with top accent bar
        self._host_wrapper = tk.Frame(mode_card, bg=BG_CARD_ACTIVE)
        self._host_wrapper.grid(row=0, column=0, sticky="nsew")
        self._host_accent = tk.Frame(self._host_wrapper, bg=BORDER_ACTIVE, height=2)
        self._host_accent.pack(fill="x")

        self._host_col = tk.Frame(self._host_wrapper, bg=BG_CARD_ACTIVE, padx=22, pady=18)
        self._host_col.pack(fill="both", expand=True)
        self._host_col.columnconfigure(0, weight=1)

        host_rb = ModernRadio(
            self._host_col,
            text="Host",
            variable=self.role_var,
            value="host",
            command=self._on_role_changed,
            bg=BG_CARD_ACTIVE,
        )
        host_rb.grid(row=0, column=0, sticky="w", pady=(0, 12))

        local_ips = get_local_ipv4s()
        default_ip = get_default_ipv4()
        if default_ip and default_ip not in local_ips:
            local_ips.insert(0, default_ip)

        ip_row = tk.Frame(self._host_col, bg=BG_CARD_ACTIVE)
        ip_row.grid(row=1, column=0, sticky="w", pady=(0, 14))
        self._host_ip_labels: list[tuple[tk.Label, bool]] = []
        self._host_ip_pill = tk.Frame(
            ip_row,
            bg=BG_IP_PILL,
            highlightbackground=BORDER_IP_PILL,
            highlightthickness=1,
            padx=9,
            pady=3,
        )
        self._default_ip_lbl = tk.Label(
            self._host_ip_pill,
            text="",
            bg=BG_IP_PILL,
            fg=ACCENT_TEXT,
            font=(FONT_MONO, 9, "bold"),
        )

        prefix = tk.Label(
            ip_row, text="IP deste PC: ", bg=BG_CARD_ACTIVE, fg=TEXT_SECONDARY, font=(FONT_FAMILY, 9)
        )
        prefix.pack(side="left")
        self._host_ip_labels.append((prefix, False))

        if local_ips:
            for i, ip in enumerate(local_ips):
                if i > 0:
                    sep = tk.Label(
                        ip_row, text=",  ", bg=BG_CARD_ACTIVE, fg=TEXT_MUTED, font=(FONT_MONO, 9)
                    )
                    sep.pack(side="left")
                    self._host_ip_labels.append((sep, False))
                is_default = ip == default_ip or (default_ip is None and i == 0)
                if is_default:
                    self._default_ip_lbl.configure(text=ip)
                    self._host_ip_pill.pack(side="left")
                    self._default_ip_lbl.pack()
                else:
                    ip_lbl = tk.Label(
                        ip_row, text=ip, bg=BG_CARD_ACTIVE, fg=TEXT_SECONDARY, font=(FONT_MONO, 9)
                    )
                    ip_lbl.pack(side="left")
                    self._host_ip_labels.append((ip_lbl, False))
        else:
            none_lbl = tk.Label(
                ip_row, text="não encontrado", bg=BG_CARD_ACTIVE, fg=TEXT_MUTED, font=(FONT_MONO, 9)
            )
            none_lbl.pack(side="left")
            self._host_ip_labels.append((none_lbl, False))

        self.host_config_btn = ttk.Button(
            self._host_col, text="Configuração do servidor", command=self.open_host_settings
        )
        self.host_config_btn.grid(row=2, column=0, sticky="w", pady=(0, 14))

        self.host_use_cfg_cb = ModernCheckbox(
            self._host_col,
            text="Usar configuração existente:",
            variable=self.use_existing_cfg_var,
            command=self._on_role_changed,
            bg=BG_CARD_ACTIVE,
        )
        self.host_use_cfg_cb.grid(row=3, column=0, sticky="w", pady=(0, 10))

        self.host_cfg_file_lbl = tk.Label(
            self._host_col,
            text="Arquivo de configuração:",
            bg=BG_CARD_ACTIVE,
            fg=TEXT_SECONDARY,
            font=(FONT_FAMILY, 9),
        )
        self.host_cfg_file_lbl.grid(row=4, column=0, sticky="w", pady=(0, 5))

        file_row = tk.Frame(self._host_col, bg=BG_CARD_ACTIVE)
        file_row.grid(row=5, column=0, sticky="ew")
        file_row.columnconfigure(0, weight=1)

        self.host_cfg_file_entry = _StyledEntry(
            file_row, self.cfg_file_path_var, placeholder=CFG_PLACEHOLDER
        )
        self.host_cfg_file_entry.grid(row=0, column=0, sticky="ew", padx=(0, 8))

        self.host_browse_btn = ttk.Button(
            file_row, text="Procurar...", command=self.browse_config_file
        )
        self.host_browse_btn.grid(row=0, column=1, sticky="e")

        # Vertical divider
        tk.Frame(mode_card, bg=BORDER, width=1).grid(row=0, column=1, sticky="ns")

        # Right column wrapper with top accent bar
        self._client_wrapper = tk.Frame(mode_card, bg=BG_CARD)
        self._client_wrapper.grid(row=0, column=2, sticky="nsew")
        self._client_accent = tk.Frame(self._client_wrapper, bg=BG_CARD, height=2)
        self._client_accent.pack(fill="x")

        self._client_col = tk.Frame(self._client_wrapper, bg=BG_CARD, padx=22, pady=18)
        self._client_col.pack(fill="both", expand=True)
        self._client_col.columnconfigure(0, weight=1)

        client_rb = ModernRadio(
            self._client_col,
            text="Cliente",
            variable=self.role_var,
            value="client",
            command=self._on_role_changed,
            bg=BG_CARD,
        )
        client_rb.grid(row=0, column=0, sticky="w", pady=(0, 12))

        name_row = tk.Frame(self._client_col, bg=BG_CARD)
        name_row.grid(row=1, column=0, sticky="w", pady=(0, 16))

        self.client_name_prefix = tk.Label(
            name_row, text="Nome deste PC:  ", bg=BG_CARD, fg=TEXT_MUTED, font=(FONT_FAMILY, 9)
        )
        self.client_name_prefix.pack(side="left")

        self._client_name_pill = tk.Frame(
            name_row,
            bg="#172331",
            highlightbackground="#26374A",
            highlightthickness=1,
            padx=8,
            pady=3,
        )
        self._client_name_pill.pack(side="left")
        self._client_name_lbl = tk.Label(
            self._client_name_pill,
            text=self.cfg.pc_name,
            bg="#172331",
            fg=TEXT_SECONDARY,
            font=(FONT_MONO, 9, "bold"),
        )
        self._client_name_lbl.pack()

        self.client_ip_lbl = tk.Label(
            self._client_col,
            text="IP do Host:",
            bg=BG_CARD,
            fg=TEXT_MUTED,
            font=(FONT_FAMILY, 9),
        )
        self.client_ip_lbl.grid(row=2, column=0, sticky="w", pady=(0, 6))

        self.client_ip_entry = _StyledEntry(
            self._client_col, self.host_ip_var, placeholder=IP_PLACEHOLDER
        )
        self.client_ip_entry.grid(row=3, column=0, sticky="ew")

        # --- Card 2: FUNÇÕES (toggle pills) ---
        func_card = tk.Frame(
            content,
            bg=BG_CARD,
            highlightbackground=BORDER,
            highlightthickness=1,
            bd=0,
        )
        func_card.pack(fill="x", pady=(0, 18))

        func_inner = tk.Frame(func_card, bg=BG_CARD, padx=22, pady=14)
        func_inner.pack(fill="both", expand=True)

        tk.Label(
            func_inner,
            text="FUNÇÕES",
            bg=BG_CARD,
            fg=TEXT_SECONDARY,
            font=(FONT_FAMILY, 8, "bold"),
            anchor="w",
        ).pack(anchor="w", pady=(0, 10))

        pills_row = tk.Frame(func_inner, bg=BG_CARD)
        pills_row.pack(anchor="w")

        ModernTogglePill(pills_row, "Inputs (Mouse e Teclado)", self.inputs_var).pack(
            side="left", padx=(0, 12)
        )
        ModernTogglePill(pills_row, "Áudio", self.audio_var).pack(side="left", padx=(0, 12))
        ModernTogglePill(pills_row, "Clipboard", self.clipboard_var).pack(side="left")

        # --- Bottom footer: INICIAR | Reiniciar ---
        actions = tk.Frame(content, bg=BG_APP)
        actions.pack(fill="x", pady=(2, 16))

        self.start_stop_btn = ttk.Button(
            actions,
            text="INICIAR",
            style="Start.TButton",
            command=self.toggle_start_stop,
        )
        self.start_stop_btn.pack(side="left")

        # Subtle vertical separator between INICIAR and Reiniciar
        tk.Frame(actions, bg=BORDER, width=1, height=26).pack(side="left", padx=18)

        self.restart_lbl = tk.Label(
            actions,
            text="Reiniciar",
            bg=BG_APP,
            fg=TEXT_SECONDARY,
            font=(FONT_FAMILY, 9, "bold"),
            cursor="hand2",
            padx=8,
            pady=6,
        )
        self.restart_lbl.pack(side="left")
        self.restart_lbl.bind("<Button-1>", lambda _e: self.restart_service())
        self.restart_lbl.bind("<Enter>", lambda _e: self.restart_lbl.configure(fg=TEXT_PRIMARY))
        self.restart_lbl.bind("<Leave>", lambda _e: self.restart_lbl.configure(fg=TEXT_SECONDARY))

    def _on_role_changed(self) -> None:
        is_host = self.role_var.get() == "host"
        host_state = "normal" if is_host else "disabled"
        client_state = "disabled" if is_host else "normal"
        use_file_state = (
            "normal" if (is_host and self.use_existing_cfg_var.get()) else "disabled"
        )

        host_bg = BG_CARD_ACTIVE if is_host else BG_CARD
        client_bg = BG_CARD_ACTIVE if not is_host else BG_CARD

        self._host_wrapper.configure(bg=host_bg)
        self._host_col.configure(bg=host_bg)
        self._host_accent.configure(bg=BORDER_ACTIVE if is_host else host_bg)
        self._paint_bg_recursive(self._host_col, host_bg)

        self._client_wrapper.configure(bg=client_bg)
        self._client_col.configure(bg=client_bg)
        self._client_accent.configure(bg=BORDER_ACTIVE if not is_host else client_bg)
        self._paint_bg_recursive(self._client_col, client_bg)

        # Update Host foregrounds & states
        for lbl, _ in self._host_ip_labels:
            lbl.configure(fg=TEXT_SECONDARY if is_host else TEXT_MUTED)
        if is_host:
            self._host_ip_pill.configure(bg=BG_IP_PILL, highlightbackground=BORDER_IP_PILL)
            self._default_ip_lbl.configure(bg=BG_IP_PILL, fg=ACCENT_TEXT)
        else:
            self._host_ip_pill.configure(bg="#15212E", highlightbackground="#223244")
            self._default_ip_lbl.configure(bg="#15212E", fg=TEXT_MUTED)

        self.host_config_btn.configure(state=host_state)
        self.host_use_cfg_cb.configure(state=host_state)
        self.host_cfg_file_lbl.configure(fg=TEXT_SECONDARY if use_file_state == "normal" else TEXT_MUTED)
        self.host_cfg_file_entry.configure(state=use_file_state)
        self.host_browse_btn.configure(state=use_file_state)

        # Update Client foregrounds & states
        self.client_name_prefix.configure(fg=TEXT_SECONDARY if not is_host else TEXT_MUTED)
        if not is_host:
            self._client_name_pill.configure(bg=BG_IP_PILL, highlightbackground=BORDER_IP_PILL)
            self._client_name_lbl.configure(bg=BG_IP_PILL, fg=ACCENT_TEXT)
        else:
            self._client_name_pill.configure(bg="#172331", highlightbackground="#26374A")
            self._client_name_lbl.configure(bg="#172331", fg=TEXT_SECONDARY)

        self.client_ip_lbl.configure(fg=TEXT_SECONDARY if not is_host else TEXT_MUTED)
        self.client_ip_entry.configure(state=client_state)

    def _sync_cfg_from_ui(self) -> None:
        self.cfg.role = self.role_var.get()
        self.cfg.host_ip = self.client_ip_entry.get_real_value()
        self.cfg.use_existing_config = bool(self.use_existing_cfg_var.get())
        self.cfg.config_file_path = self.host_cfg_file_entry.get_real_value()
        self.cfg.enable_inputs = bool(self.inputs_var.get())
        self.cfg.enable_audio = bool(self.audio_var.get())
        self.cfg.enable_clipboard = bool(self.clipboard_var.get())
        save_config(self.cfg)

    def browse_config_file(self) -> None:
        chosen = filedialog.askopenfilename(
            parent=self.root,
            title="Selecionar arquivo de configuração",
            initialdir=str(get_config_dir()),
            filetypes=[("Arquivos JSON", "*.json"), ("Todos os arquivos", "*.*")],
        )
        if chosen:
            self.host_cfg_file_entry.set_real_value(chosen)
            self._sync_cfg_from_ui()

    def toggle_start_stop(self) -> None:
        if self.service.is_running:
            self.service.stop()
            self.start_stop_btn.configure(text="INICIAR", style="Start.TButton")
            self._set_status("Parado", running=False)
            return

        self._sync_cfg_from_ui()
        try:
            self.service.start(self.cfg)
        except Exception as exc:
            messagebox.showerror("Flow", str(exc))
            return

        self.start_stop_btn.configure(text="PARAR", style="Danger.TButton")
        role_label = "Host" if self.cfg.role == "host" else "Cliente"
        self._set_status(f"Rodando • {role_label}", running=True)

    def restart_service(self) -> None:
        if getattr(self, "_restarting", False):
            return
        self._restarting = True
        self._sync_cfg_from_ui()
        self.start_stop_btn.configure(text="PARAR", style="Danger.TButton")
        self._set_status("Reiniciando...", running=True)

        def _worker() -> None:
            err: Optional[Exception] = None
            try:
                self.service.restart(self.cfg)
            except Exception as exc:
                err = exc

            def _done() -> None:
                self._restarting = False
                if err is not None:
                    self.start_stop_btn.configure(text="INICIAR", style="Start.TButton")
                    self._set_status("Parado", running=False)
                    messagebox.showerror("Flow", f"Erro ao reiniciar:\n{err}")
                else:
                    self.start_stop_btn.configure(text="PARAR", style="Danger.TButton")
                    role_label = "Host" if self.cfg.role == "host" else "Cliente"
                    self._set_status(f"Rodando • {role_label}", running=True)

            try:
                self.root.after(0, _done)
            except Exception:
                self._restarting = False

        import threading

        threading.Thread(target=_worker, name="FlowRestartWorker", daemon=True).start()

    # ---------------- Janelas secundárias ---------------- #
    def _center_on_parent(self, win: tk.Toplevel) -> None:
        win.update_idletasks()
        self.root.update_idletasks()
        ww = win.winfo_width()
        wh = win.winfo_height()
        if ww <= 1:
            ww = win.winfo_reqwidth()
        if wh <= 1:
            wh = win.winfo_reqheight()

        if self.root.winfo_viewable():
            pw = self.root.winfo_width()
            ph = self.root.winfo_height()
            px = self.root.winfo_rootx()
            py = self.root.winfo_rooty()
            x = px + (pw - ww) // 2
            y = py + (ph - wh) // 2
        else:
            sw = win.winfo_screenwidth()
            sh = win.winfo_screenheight()
            x = (sw - ww) // 2
            y = (sh - wh) // 2

        win.geometry(f"+{max(0, x)}+{max(0, y)}")

    def open_config_folder(self) -> None:
        save_config(self.cfg)
        _open_folder(get_config_dir())

    def open_host_settings(self) -> None:
        if self._host_cfg_window is not None and self._host_cfg_window.winfo_exists():
            self._host_cfg_window.lift()
            self._host_cfg_window.focus_force()
            return

        win = tk.Toplevel(self.root)
        win.title("Flow — Configurações do servidor")
        win.configure(bg=BG_APP)
        win.resizable(False, False)
        if self.root.winfo_viewable():
            win.transient(self.root)
        else:
            win.attributes("-topmost", True)
        self._host_cfg_window = win

        notebook = ttk.Notebook(win)
        notebook.pack(fill="both", expand=True, padx=16, pady=16)

        input_tab = tk.Frame(notebook, bg=BG_APP, padx=12, pady=12)
        notebook.add(input_tab, text="Input (Mouse e Teclado)")

        monitors = list_monitors()
        mon_summary = ", ".join(
            f"#{m.index} {m.width}×{m.height}{' (Principal)' if m.is_primary else ''}"
            for m in monitors
        )

        info_card = make_card(input_tab, title="Monitores deste Host", padding=12)
        info_card.pack(fill="x", pady=(0, 10))
        ttk.Label(
            info_card.body,  # type: ignore[attr-defined]
            text=f"{len(monitors)} monitor(es) detectado(s): {mon_summary}",
        ).pack(anchor="w")

        working_grid: dict[str, str] = dict(self.cfg.input_grid)
        working_clients: list[str] = list(self.cfg.known_clients)
        for name in working_grid.values():
            if name != self.cfg.pc_name and name not in working_clients:
                working_clients.append(name)

        ctrl_card = make_card(input_tab, title="Telas", padding=12)
        ctrl_card.pack(fill="x", pady=(0, 10))
        ctrl_frame = ctrl_card.body  # type: ignore[attr-defined]

        ttk.Label(ctrl_frame, text="Tela para posicionar:").pack(side="left", padx=(0, 8))
        selected_pc_var = tk.StringVar(value=self.cfg.pc_name)
        pc_combo = ttk.Combobox(ctrl_frame, textvariable=selected_pc_var, state="readonly", width=22)
        pc_combo.pack(side="left", padx=(0, 10))

        def refresh_pc_list() -> None:
            values = [self.cfg.pc_name] + working_clients
            pc_combo.configure(values=values)
            if selected_pc_var.get() not in values:
                selected_pc_var.set(self.cfg.pc_name)

        def add_client() -> None:
            name = simpledialog.askstring(
                "Adicionar Cliente", "Nome do computador Cliente:", parent=win
            )
            if not name:
                return
            name = name.strip()
            if not name or name == self.cfg.pc_name:
                return
            if name not in working_clients:
                working_clients.append(name)
            refresh_pc_list()
            selected_pc_var.set(name)

        def remove_client() -> None:
            name = selected_pc_var.get()
            if not name or name == self.cfg.pc_name:
                messagebox.showinfo("Flow", "O Host não pode ser removido da lista.", parent=win)
                return
            if name in working_clients:
                working_clients.remove(name)
            for k in [k for k, v in working_grid.items() if v == name]:
                del working_grid[k]
            refresh_pc_list()
            render_grid()

        ttk.Button(ctrl_frame, text="+ Adicionar Cliente", command=add_client).pack(
            side="left", padx=(0, 6)
        )
        ttk.Button(ctrl_frame, text="Remover", command=remove_client).pack(side="left")
        refresh_pc_list()

        grid_card = make_card(input_tab, title="Posição das telas (3×6)", padding=12)
        grid_card.pack(fill="x", pady=(0, 12))
        grid_frame = tk.Frame(grid_card.body, bg=BG_CARD)  # type: ignore[attr-defined]
        grid_frame.pack()

        rows, cols = 3, 6
        cells: dict[tuple[int, int], tk.Label] = {}
        drag_state: dict[str, Optional[tuple[int, int]]] = {"source": None}

        def render_grid() -> None:
            for (r, c), lbl in cells.items():
                key = f"{r},{c}"
                name = working_grid.get(key)
                if not name:
                    lbl.configure(
                        text="",
                        bg=GRID_EMPTY_BG,
                        fg=TEXT_MUTED,
                        highlightbackground=GRID_EMPTY_BORDER,
                        highlightcolor=GRID_EMPTY_BORDER,
                    )
                elif name == self.cfg.pc_name:
                    lbl.configure(
                        text=f"{name}\nHOST • {len(monitors)} mon.",
                        bg=GRID_HOST_BG,
                        fg=GRID_HOST_FG,
                        highlightbackground=ACCENT_TEXT,
                        highlightcolor=ACCENT_TEXT,
                    )
                else:
                    lbl.configure(
                        text=f"{name}\nCLIENTE",
                        bg=GRID_CLIENT_BG,
                        fg=GRID_CLIENT_FG,
                        highlightbackground="#4ADE80",
                        highlightcolor="#4ADE80",
                    )

        def place_pc(target_r: int, target_c: int, name: str) -> None:
            for k in [k for k, v in working_grid.items() if v == name]:
                del working_grid[k]
            working_grid[f"{target_r},{target_c}"] = name
            render_grid()

        def on_cell_press(r: int, c: int) -> None:
            drag_state["source"] = (r, c) if f"{r},{c}" in working_grid else None

        def on_cell_release(event: tk.Event, r: int, c: int) -> None:
            src = drag_state["source"]
            drag_state["source"] = None
            target_widget = win.winfo_containing(event.x_root, event.y_root)
            target_pos = next((pos for pos, w in cells.items() if w is target_widget), (r, c))
            tr, tc = target_pos

            if src is not None and src != (tr, tc):
                src_key = f"{src[0]},{src[1]}"
                dst_key = f"{tr},{tc}"
                src_name = working_grid.get(src_key)
                dst_name = working_grid.get(dst_key)
                if src_name:
                    if dst_name:
                        working_grid[src_key] = dst_name
                    else:
                        del working_grid[src_key]
                    working_grid[dst_key] = src_name
                    render_grid()
                return

            if f"{tr},{tc}" not in working_grid:
                chosen = selected_pc_var.get()
                if chosen:
                    place_pc(tr, tc, chosen)

        def on_cell_right_click(r: int, c: int) -> None:
            key = f"{r},{c}"
            if key in working_grid:
                del working_grid[key]
                render_grid()

        for r in range(rows):
            for c in range(cols):
                lbl = tk.Label(
                    grid_frame,
                    text="",
                    width=14,
                    height=4,
                    borderwidth=0,
                    highlightthickness=1,
                    highlightbackground=GRID_EMPTY_BORDER,
                    font=(FONT_FAMILY, 8, "bold"),
                    justify="center",
                    bg=GRID_EMPTY_BG,
                    fg=TEXT_MUTED,
                    cursor="hand2",
                )
                lbl.grid(row=r, column=c, padx=4, pady=4)
                lbl.bind("<ButtonPress-1>", lambda _e, rr=r, cc=c: on_cell_press(rr, cc))
                lbl.bind("<ButtonRelease-1>", lambda e, rr=r, cc=c: on_cell_release(e, rr, cc))
                lbl.bind("<Button-3>", lambda _e, rr=r, cc=c: on_cell_right_click(rr, cc))
                cells[(r, c)] = lbl

        render_grid()

        tk.Label(
            grid_card.body,  # type: ignore[attr-defined]
            text="Clique em uma célula vazia para posicionar  •  Arraste para mover/trocar  •  Botão direito limpa",
            bg=BG_CARD,
            fg=TEXT_MUTED,
            font=(FONT_FAMILY, 8),
        ).pack(anchor="w", pady=(8, 0))

        btns = tk.Frame(input_tab, bg=BG_APP)
        btns.pack(fill="x")

        def save_layout() -> None:
            self.cfg.input_grid = dict(working_grid)
            self.cfg.known_clients = list(working_clients)
            save_config(self.cfg)
            self.logger.log("Configuração da grade de Input (3x6) salva.", level="INFO")
            messagebox.showinfo(
                "Flow",
                "Layout salvo! Se o Host já estiver rodando, clique em Reiniciar para aplicar.",
                parent=win,
            )

        ttk.Button(btns, text="Salvar", style="Primary.TButton", width=12, command=save_layout).pack(
            side="right", padx=(8, 0)
        )
        ttk.Button(btns, text="Fechar", style="Outline.TButton", width=12, command=win.destroy).pack(
            side="right"
        )

        self._center_on_parent(win)
        apply_dark_titlebar(win)

    def open_pc_settings(self) -> None:
        if self._pc_cfg_window is not None and self._pc_cfg_window.winfo_exists():
            self._pc_cfg_window.lift()
            self._pc_cfg_window.focus_force()
            return

        win = tk.Toplevel(self.root)
        win.title("Flow — Configuração")
        win.configure(bg=BG_APP)
        win.resizable(False, False)
        win.overrideredirect(True)
        if self.root.winfo_viewable():
            win.transient(self.root)
            win.grab_set()
        else:
            win.attributes("-topmost", True)
        self._pc_cfg_window = win

        drag_offset = [0, 0]

        def start_drag(e: tk.Event) -> None:
            drag_offset[0] = e.x_root - win.winfo_x()
            drag_offset[1] = e.y_root - win.winfo_y()

        def do_drag(e: tk.Event) -> None:
            win.geometry(f"+{e.x_root - drag_offset[0]}+{e.y_root - drag_offset[1]}")

        outer = tk.Frame(
            win,
            bg=BG_APP,
            highlightbackground="#1C2938",
            highlightthickness=1,
            bd=0,
        )
        outer.pack(fill="both", expand=True)

        # Header matching main window
        top_bar = tk.Frame(outer, bg=BG_APP, padx=22, pady=14)
        top_bar.pack(fill="x")
        top_bar.bind("<ButtonPress-1>", start_drag)
        top_bar.bind("<B1-Motion>", do_drag)

        title_lbl = tk.Label(
            top_bar,
            text="Configuração",
            bg=BG_APP,
            fg=TEXT_PRIMARY,
            font=(FONT_FAMILY, 12, "bold"),
        )
        title_lbl.pack(side="left")
        title_lbl.bind("<ButtonPress-1>", start_drag)
        title_lbl.bind("<B1-Motion>", do_drag)

        close_btn = tk.Label(
            top_bar,
            text="✕",
            bg=BG_APP,
            fg=TEXT_SECONDARY,
            font=(FONT_FAMILY, 10),
            cursor="hand2",
            width=3,
            pady=2,
        )
        close_btn.pack(side="right")
        close_btn.bind("<Button-1>", lambda _e: win.destroy())
        close_btn.bind("<Enter>", lambda _e: close_btn.configure(bg="#B91C1C", fg="#FFFFFF"))
        close_btn.bind("<Leave>", lambda _e: close_btn.configure(bg=BG_APP, fg=TEXT_SECONDARY))

        body = tk.Frame(outer, bg=BG_APP, padx=22)
        body.pack(fill="both", expand=True)

        name_var = tk.StringVar(value=self.cfg.pc_name)
        lang_var = tk.StringVar(value=self.cfg.language)
        port_var = tk.StringVar(value=str(self.cfg.port))
        autostart_var = tk.BooleanVar(value=self.cfg.auto_start)
        minimized_var = tk.BooleanVar(value=self.cfg.start_minimized)
        log_var = tk.StringVar(value=self.cfg.log_level)

        # Card 1: GERAL (with cyan top accent bar matching main card)
        gen_card = tk.Frame(
            body, bg=BG_CARD_ACTIVE, highlightbackground=BORDER, highlightthickness=1, bd=0
        )
        gen_card.pack(fill="x", pady=(0, 14))
        tk.Frame(gen_card, bg=BORDER_ACTIVE, height=2).pack(fill="x")

        gen_inner = tk.Frame(gen_card, bg=BG_CARD_ACTIVE, padx=20, pady=14)
        gen_inner.pack(fill="both", expand=True)
        gen_inner.columnconfigure(1, weight=1)

        tk.Label(
            gen_inner,
            text="GERAL",
            bg=BG_CARD_ACTIVE,
            fg=ACCENT_TEXT,
            font=(FONT_FAMILY, 8, "bold"),
            anchor="w",
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 10))

        tk.Label(
            gen_inner, text="Nome do PC:", bg=BG_CARD_ACTIVE, fg=TEXT_SECONDARY, font=(FONT_FAMILY, 9)
        ).grid(row=1, column=0, sticky="w", pady=5)
        ttk.Entry(gen_inner, textvariable=name_var, width=30).grid(
            row=1, column=1, sticky="ew", pady=5, padx=(12, 0)
        )

        tk.Label(
            gen_inner, text="Idioma:", bg=BG_CARD_ACTIVE, fg=TEXT_SECONDARY, font=(FONT_FAMILY, 9)
        ).grid(row=2, column=0, sticky="w", pady=5)
        ttk.Combobox(gen_inner, textvariable=lang_var, values=LANGUAGES, state="readonly", width=27).grid(
            row=2, column=1, sticky="ew", pady=5, padx=(12, 0)
        )

        tk.Label(
            gen_inner, text="Porta base:", bg=BG_CARD_ACTIVE, fg=TEXT_SECONDARY, font=(FONT_FAMILY, 9)
        ).grid(row=3, column=0, sticky="w", pady=5)
        ttk.Entry(gen_inner, textvariable=port_var, width=12).grid(
            row=3, column=1, sticky="w", pady=5, padx=(12, 0)
        )

        # Card 2: SISTEMA E LOGS
        sys_card = tk.Frame(
            body, bg=BG_CARD, highlightbackground=BORDER, highlightthickness=1, bd=0
        )
        sys_card.pack(fill="x", pady=(0, 18))

        sys_inner = tk.Frame(sys_card, bg=BG_CARD, padx=20, pady=14)
        sys_inner.pack(fill="both", expand=True)
        sys_inner.columnconfigure(1, weight=1)

        tk.Label(
            sys_inner,
            text="SISTEMA E LOGS",
            bg=BG_CARD,
            fg=TEXT_SECONDARY,
            font=(FONT_FAMILY, 8, "bold"),
            anchor="w",
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 10))

        toggles_row = tk.Frame(sys_inner, bg=BG_CARD)
        toggles_row.grid(row=1, column=0, columnspan=2, sticky="w", pady=(0, 12))

        ModernTogglePill(toggles_row, "Iniciar com o sistema", autostart_var).pack(
            side="left", padx=(0, 10)
        )
        ModernTogglePill(toggles_row, "Iniciar minimizado", minimized_var).pack(side="left")

        tk.Label(
            sys_inner, text="Tipo de log salvo:", bg=BG_CARD, fg=TEXT_SECONDARY, font=(FONT_FAMILY, 9)
        ).grid(row=2, column=0, sticky="w", pady=4)
        ttk.Combobox(sys_inner, textvariable=log_var, values=LOG_LEVELS, state="readonly", width=22).grid(
            row=2, column=1, sticky="ew", pady=4, padx=(12, 0)
        )

        # Footer matching main window: SALVAR | Cancelar
        btns = tk.Frame(body, bg=BG_APP)
        btns.pack(fill="x", pady=(0, 18))

        def on_save() -> None:
            try:
                port_val = int(port_var.get().strip())
                if not (1024 <= port_val <= 65530):
                    raise ValueError
            except ValueError:
                messagebox.showerror("Flow", "Informe uma porta válida entre 1024 e 65530.", parent=win)
                return

            self.cfg.pc_name = name_var.get().strip() or self.cfg.pc_name
            if hasattr(self, "_client_name_lbl"):
                self._client_name_lbl.configure(text=self.cfg.pc_name)
            self.cfg.language = lang_var.get()
            self.cfg.port = port_val
            self.cfg.auto_start = bool(autostart_var.get())
            self.cfg.start_minimized = bool(minimized_var.get())
            self.cfg.log_level = log_var.get()
            self.logger.set_level(self.cfg.log_level)

            save_config(self.cfg)
            apply_autostart(self.cfg.auto_start)
            self.logger.log("Configuração salva.", level="INFO")
            win.destroy()

        ttk.Button(btns, text="SALVAR", style="Start.TButton", command=on_save).pack(side="left")
        tk.Frame(btns, bg=BORDER, width=1, height=26).pack(side="left", padx=16)

        cancel_lbl = tk.Label(
            btns,
            text="Cancelar",
            bg=BG_APP,
            fg=TEXT_SECONDARY,
            font=(FONT_FAMILY, 9, "bold"),
            cursor="hand2",
            padx=8,
            pady=6,
        )
        cancel_lbl.pack(side="left")
        cancel_lbl.bind("<Button-1>", lambda _e: win.destroy())
        cancel_lbl.bind("<Enter>", lambda _e: cancel_lbl.configure(fg=TEXT_PRIMARY))
        cancel_lbl.bind("<Leave>", lambda _e: cancel_lbl.configure(fg=TEXT_SECONDARY))

        win.bind("<Escape>", lambda _e: win.destroy())
        self._center_on_parent(win)
        apply_dark_titlebar(win)
        win.deiconify()
        win.lift()
        win.focus_force()

    def open_log_window(self) -> None:
        if self._log_window is not None and self._log_window.winfo_exists():
            self._log_window.lift()
            self._log_window.focus_force()
            return

        win = tk.Toplevel(self.root)
        win.title("Flow — Log")
        win.configure(bg=BG_APP)
        win.geometry("720x420")
        self._log_window = win

        frame = tk.Frame(win, bg=BG_APP, padx=16, pady=16)
        frame.pack(fill="both", expand=True)

        text_widget = scrolledtext.ScrolledText(
            frame,
            state="disabled",
            wrap="word",
            font=(FONT_MONO, 9),
            bg=BG_INPUT,
            fg="#E2E8F0",
            insertbackground=TEXT_PRIMARY,
            borderwidth=0,
            highlightthickness=1,
            highlightbackground=BORDER_SUBTLE,
            padx=8,
            pady=8,
        )
        text_widget.tag_configure("ERROR", foreground="#FCA5A5")
        text_widget.tag_configure("WARNING", foreground="#FCD34D")
        text_widget.tag_configure("INFO", foreground="#93C5FD")
        text_widget.pack(fill="both", expand=True)
        self._log_text = text_widget

        existing = self.logger.get_lines()
        if existing:
            text_widget.configure(state="normal")
            for line in existing:
                tag = "ERROR" if "[ERROR]" in line else ("WARNING" if "[WARNING]" in line else "INFO")
                text_widget.insert("end", line + "\n", tag)
            text_widget.see("end")
            text_widget.configure(state="disabled")

        btns = tk.Frame(frame, bg=BG_APP)
        btns.pack(fill="x", pady=(12, 0))

        def clear_logs() -> None:
            self.logger.clear()
            text_widget.configure(state="normal")
            text_widget.delete("1.0", "end")
            text_widget.configure(state="disabled")

        ttk.Button(btns, text="Limpar", command=clear_logs).pack(side="left")
        ttk.Button(
            btns, text="Abrir pasta de logs", command=lambda: _open_folder(get_config_dir())
        ).pack(side="left", padx=(8, 0))
        ttk.Button(btns, text="Fechar", style="Outline.TButton", width=12, command=win.destroy).pack(
            side="right"
        )
        self._center_on_parent(win)
        apply_dark_titlebar(win)

    def _on_log_line(self, line: str) -> None:
        def append() -> None:
            if self._log_text is None or not self._log_text.winfo_exists():
                return
            tag = "ERROR" if "[ERROR]" in line else ("WARNING" if "[WARNING]" in line else "INFO")
            self._log_text.configure(state="normal")
            self._log_text.insert("end", line + "\n", tag)
            self._log_text.see("end")
            self._log_text.configure(state="disabled")

        try:
            self.root.after(0, append)
        except Exception:
            pass

    # ---------------- Bandeja do sistema ---------------- #
    def minimize_to_taskbar(self) -> None:
        ensure_taskbar_icon(self.root)
        minimize_window(self.root)

    def hide_to_tray(self) -> None:
        self.root.withdraw()

    def show_window(self) -> None:
        self.root.deiconify()
        ensure_taskbar_icon(self.root)
        self.root.lift()
        self.root.focus_force()

    def exit_app(self) -> None:
        self._sync_cfg_from_ui()
        self.service.stop()
        self.tray.stop()
        self.logger.remove_listener(self._on_log_line)
        sys.stdout = self._orig_stdout
        sys.stderr = self._orig_stderr
        self.root.destroy()


def run_gui() -> int:
    root = tk.Tk()
    FlowApp(root)
    root.mainloop()
    return 0
