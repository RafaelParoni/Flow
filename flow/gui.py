"""Main desktop GUI for Flow (Tkinter + native Windows system tray)."""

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
from flow.tray import SystemTrayIcon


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


class FlowApp:
    """Flow main window and background tray controller."""

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("Flow")
        self.root.minsize(460, 0)
        self.root.resizable(False, False)
        self.root.protocol("WM_DELETE_WINDOW", self.hide_to_tray)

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

        if self.cfg.start_minimized:
            self.root.after(50, self.hide_to_tray)

    def _build_ui(self) -> None:
        self.root.columnconfigure(0, weight=1)
        container = ttk.Frame(self.root, padding=16)
        container.grid(row=0, column=0, sticky="nsew")
        container.columnconfigure(0, weight=1)

        # Botão "Flow" com menu dropdown
        flow_menubtn = ttk.Menubutton(container, text="Flow", direction="below")
        flow_menu = tk.Menu(flow_menubtn, tearoff=False)
        flow_menu.add_command(label="Configurações do PC", command=self.open_pc_settings)
        flow_menu.add_command(label="Log", command=self.open_log_window)
        flow_menu.add_separator()
        flow_menu.add_command(label="Esconder", command=self.hide_to_tray)
        flow_menu.add_command(label="Sair", command=self.exit_app)
        flow_menubtn.configure(menu=flow_menu)
        flow_menubtn.grid(row=0, column=0, sticky="w", pady=(0, 10))

        # --- Primeiro campo: Host ou Cliente ---
        mode_frame = ttk.LabelFrame(container, text="Modo", padding=10)
        mode_frame.grid(row=2, column=0, sticky="ew", pady=(0, 10))
        mode_frame.columnconfigure(1, weight=1)

        # Opção Host
        host_rb = ttk.Radiobutton(
            mode_frame,
            text="Host",
            variable=self.role_var,
            value="host",
            command=self._on_role_changed,
        )
        host_rb.grid(row=0, column=0, sticky="w")

        local_ips = get_local_ipv4s()
        default_ip = get_default_ipv4()
        if default_ip and default_ip not in local_ips:
            local_ips.insert(0, default_ip)

        self.host_ip_frame = ttk.Frame(mode_frame)
        self.host_ip_frame.grid(row=1, column=0, columnspan=2, sticky="w", padx=(22, 0), pady=(2, 4))
        self.host_ip_labels: list[ttk.Label] = []

        prefix_lbl = ttk.Label(self.host_ip_frame, text="IP deste PC: ")
        prefix_lbl.pack(side="left")
        self.host_ip_labels.append(prefix_lbl)

        if local_ips:
            # Show default IP first or in place, highlighted in bold
            for i, ip in enumerate(local_ips):
                if i > 0:
                    sep = ttk.Label(self.host_ip_frame, text=", ")
                    sep.pack(side="left")
                    self.host_ip_labels.append(sep)
                font = ("Segoe UI", 9, "bold") if (ip == default_ip or (default_ip is None and i == 0)) else ("Segoe UI", 9)
                ip_lbl = ttk.Label(self.host_ip_frame, text=ip, font=font)
                ip_lbl.pack(side="left")
                self.host_ip_labels.append(ip_lbl)
        else:
            none_lbl = ttk.Label(self.host_ip_frame, text="não encontrado")
            none_lbl.pack(side="left")
            self.host_ip_labels.append(none_lbl)

        self.host_btns_frame = ttk.Frame(mode_frame)
        self.host_btns_frame.grid(row=2, column=0, columnspan=2, sticky="ew", padx=(22, 0), pady=(0, 8))
        self.host_btns_frame.columnconfigure(1, weight=1)

        self.host_config_btn = ttk.Button(
            self.host_btns_frame,
            text="Configuração do servidor",
            command=self.open_host_settings,
        )
        self.host_config_btn.grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 6))

        self.host_use_cfg_cb = ttk.Checkbutton(
            self.host_btns_frame,
            text="Usar configuração existente:",
            variable=self.use_existing_cfg_var,
            command=self._on_role_changed,
        )
        self.host_use_cfg_cb.grid(row=1, column=0, columnspan=3, sticky="w", pady=(0, 4))

        self.host_cfg_file_lbl = ttk.Label(self.host_btns_frame, text="Arquivo de configuração:")
        self.host_cfg_file_lbl.grid(row=2, column=0, sticky="w", padx=(0, 6))

        self.host_cfg_file_entry = ttk.Entry(
            self.host_btns_frame, textvariable=self.cfg_file_path_var
        )
        self.host_cfg_file_entry.grid(row=2, column=1, sticky="ew", padx=(0, 6))

        self.host_browse_btn = ttk.Button(
            self.host_btns_frame, text="Procurar...", command=self.browse_config_file
        )
        self.host_browse_btn.grid(row=2, column=2, sticky="e")

        ttk.Separator(mode_frame, orient="horizontal").grid(
            row=3, column=0, columnspan=2, sticky="ew", pady=6
        )

        # Opção Cliente
        client_rb = ttk.Radiobutton(
            mode_frame,
            text="Cliente",
            variable=self.role_var,
            value="client",
            command=self._on_role_changed,
        )
        client_rb.grid(row=4, column=0, sticky="w")

        self.client_name_lbl = ttk.Label(mode_frame, text=f"Nome deste PC: {self.cfg.pc_name}")
        self.client_name_lbl.grid(row=5, column=0, columnspan=2, sticky="w", padx=(22, 0), pady=(2, 2))

        self.client_ip_lbl = ttk.Label(mode_frame, text="IP do Host:")
        self.client_ip_lbl.grid(row=6, column=0, sticky="w", padx=(22, 6), pady=(4, 0))

        self.client_ip_entry = ttk.Entry(mode_frame, textvariable=self.host_ip_var, width=26)
        self.client_ip_entry.grid(row=6, column=1, sticky="ew", pady=(4, 0))

        # --- Segundo campo: 3 checkboxes ---
        features_frame = ttk.LabelFrame(container, text="Funções", padding=10)
        features_frame.grid(row=3, column=0, sticky="ew", pady=(0, 12))

        ttk.Checkbutton(features_frame, text="Inputs (Mouse e Teclado)", variable=self.inputs_var).grid(
            row=0, column=0, sticky="w", pady=2
        )
        ttk.Checkbutton(features_frame, text="Áudio", variable=self.audio_var).grid(
            row=1, column=0, sticky="w", pady=2
        )
        ttk.Checkbutton(features_frame, text="Clipboard", variable=self.clipboard_var).grid(
            row=2, column=0, sticky="w", pady=2
        )

        # --- Abaixo, fora dos campos: botões Iniciar/Parar e Reiniciar ---
        actions_frame = ttk.Frame(container)
        actions_frame.grid(row=4, column=0, sticky="ew")

        self.start_stop_btn = ttk.Button(
            actions_frame, text="Iniciar", width=14, command=self.toggle_start_stop
        )
        self.start_stop_btn.pack(side="left", padx=(0, 8))

        self.restart_btn = ttk.Button(
            actions_frame, text="Reiniciar", width=14, command=self.restart_service
        )
        self.restart_btn.pack(side="left")

        status_lbl = ttk.Label(actions_frame, textvariable=self.status_var)
        status_lbl.pack(side="right", padx=(12, 0))

    def _on_role_changed(self) -> None:
        is_host = self.role_var.get() == "host"
        host_state = "normal" if is_host else "disabled"
        client_state = "disabled" if is_host else "normal"
        use_file_state = (
            "normal" if (is_host and self.use_existing_cfg_var.get()) else "disabled"
        )

        for lbl in self.host_ip_labels:
            lbl.configure(state=host_state)
        self.host_config_btn.configure(state=host_state)
        self.host_use_cfg_cb.configure(state=host_state)
        self.host_cfg_file_lbl.configure(state=use_file_state)
        self.host_cfg_file_entry.configure(state=use_file_state)
        self.host_browse_btn.configure(state=use_file_state)

        self.client_name_lbl.configure(state=client_state)
        self.client_ip_lbl.configure(state=client_state)
        self.client_ip_entry.configure(state=client_state)

    def _sync_cfg_from_ui(self) -> None:
        self.cfg.role = self.role_var.get()
        self.cfg.host_ip = self.host_ip_var.get().strip()
        self.cfg.use_existing_config = bool(self.use_existing_cfg_var.get())
        self.cfg.config_file_path = self.cfg_file_path_var.get().strip()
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
            self.cfg_file_path_var.set(chosen)
            self._sync_cfg_from_ui()

    def toggle_start_stop(self) -> None:
        if self.service.is_running:
            self.service.stop()
            self.start_stop_btn.configure(text="Iniciar")
            self.status_var.set("Parado")
            return

        self._sync_cfg_from_ui()
        try:
            self.service.start(self.cfg)
        except Exception as exc:
            messagebox.showerror("Flow", str(exc))
            return

        self.start_stop_btn.configure(text="Parar")
        role_label = "Host" if self.cfg.role == "host" else "Cliente"
        self.status_var.set(f"Rodando ({role_label})")

    def restart_service(self) -> None:
        self._sync_cfg_from_ui()
        try:
            self.service.restart(self.cfg)
        except Exception as exc:
            self.start_stop_btn.configure(text="Iniciar")
            self.status_var.set("Parado")
            messagebox.showerror("Flow", str(exc))
            return

        self.start_stop_btn.configure(text="Parar")
        role_label = "Host" if self.cfg.role == "host" else "Cliente"
        self.status_var.set(f"Rodando ({role_label})")

    # ---------------- Janelas secundárias ---------------- #
    def _center_on_parent(self, win: tk.Toplevel) -> None:
        win.update_idletasks()
        self.root.update_idletasks()
        pw = self.root.winfo_width()
        ph = self.root.winfo_height()
        px = self.root.winfo_rootx()
        py = self.root.winfo_rooty()

        ww = win.winfo_width()
        wh = win.winfo_height()
        if ww <= 1:
            ww = win.winfo_reqwidth()
        if wh <= 1:
            wh = win.winfo_reqheight()

        x = px + (pw - ww) // 2
        y = py + (ph - wh) // 2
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
        win.title("Flow - Configurações do servidor")
        win.resizable(False, False)
        win.transient(self.root)
        self._host_cfg_window = win

        notebook = ttk.Notebook(win)
        notebook.pack(fill="both", expand=True, padx=10, pady=10)

        # --- Aba 1: Input (Mouse e Teclado) ---
        input_tab = ttk.Frame(notebook, padding=10)
        notebook.add(input_tab, text="Input (Mouse e Teclado)")

        monitors = list_monitors()
        mon_summary = ", ".join(
            f"#{m.index} {m.width}x{m.height}{' (Principal)' if m.is_primary else ''}"
            for m in monitors
        )
        ttk.Label(
            input_tab,
            text=f"Monitores deste Host ({len(monitors)}): {mon_summary}",
        ).pack(anchor="w", pady=(0, 8))

        # Estado local editável antes de clicar em Salvar
        working_grid: dict[str, str] = dict(self.cfg.input_grid)
        working_clients: list[str] = list(self.cfg.known_clients)
        # Garante que qualquer PC já presente na grade esteja na lista
        for name in working_grid.values():
            if name != self.cfg.pc_name and name not in working_clients:
                working_clients.append(name)

        # Barra de seleção/gerenciamento de telas (Host + Clientes)
        ctrl_frame = ttk.Frame(input_tab)
        ctrl_frame.pack(fill="x", pady=(0, 8))

        ttk.Label(ctrl_frame, text="Tela para posicionar:").pack(side="left", padx=(0, 6))
        selected_pc_var = tk.StringVar(value=self.cfg.pc_name)
        pc_combo = ttk.Combobox(ctrl_frame, textvariable=selected_pc_var, state="readonly", width=22)
        pc_combo.pack(side="left", padx=(0, 8))

        def refresh_pc_list() -> None:
            values = [self.cfg.pc_name] + working_clients
            pc_combo.configure(values=values)
            if selected_pc_var.get() not in values:
                selected_pc_var.set(self.cfg.pc_name)

        def add_client() -> None:
            name = simpledialog.askstring(
                "Adicionar Cliente",
                "Nome do computador Cliente:",
                parent=win,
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

        ttk.Button(ctrl_frame, text="+ Adicionar Cliente", command=add_client).pack(side="left", padx=(0, 4))
        ttk.Button(ctrl_frame, text="Remover", command=remove_client).pack(side="left")
        refresh_pc_list()

        # Grade 3 (altura) x 6 (largura)
        grid_frame = ttk.Frame(input_tab)
        grid_frame.pack(pady=(2, 6))

        rows, cols = 3, 6
        cells: dict[tuple[int, int], tk.Label] = {}
        drag_state: dict[str, Optional[tuple[int, int]]] = {"source": None}

        def render_grid() -> None:
            for (r, c), lbl in cells.items():
                key = f"{r},{c}"
                name = working_grid.get(key)
                if not name:
                    lbl.configure(text="", bg="#f0f0f0", fg="#444444", relief="groove")
                elif name == self.cfg.pc_name:
                    lbl.configure(
                        text=f"{name}\n[HOST • {len(monitors)} mon.]",
                        bg="#d6e8ff",
                        fg="#111111",
                        relief="raised",
                    )
                else:
                    lbl.configure(
                        text=f"{name}\n[CLIENTE]",
                        bg="#e4f5e4",
                        fg="#111111",
                        relief="raised",
                    )

        def place_pc(target_r: int, target_c: int, name: str) -> None:
            # Remove ocorrência anterior desse mesmo PC para não duplicar
            for k in [k for k, v in working_grid.items() if v == name]:
                del working_grid[k]
            working_grid[f"{target_r},{target_c}"] = name
            render_grid()

        def on_cell_press(r: int, c: int) -> None:
            if f"{r},{c}" in working_grid:
                drag_state["source"] = (r, c)
            else:
                drag_state["source"] = None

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

            # Clique simples em célula vazia (ou sem arrasto): posiciona o PC selecionado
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
                    borderwidth=1,
                    relief="groove",
                    font=("Segoe UI", 8),
                    justify="center",
                    bg="#f0f0f0",
                )
                lbl.grid(row=r, column=c, padx=3, pady=3)
                lbl.bind("<ButtonPress-1>", lambda _e, rr=r, cc=c: on_cell_press(rr, cc))
                lbl.bind("<ButtonRelease-1>", lambda e, rr=r, cc=c: on_cell_release(e, rr, cc))
                lbl.bind("<Button-3>", lambda _e, rr=r, cc=c: on_cell_right_click(rr, cc))
                cells[(r, c)] = lbl

        render_grid()

        ttk.Label(
            input_tab,
            text="Clique em uma célula vazia para posicionar • Arraste para mover/trocar • Botão direito limpa",
            foreground="#555555",
        ).pack(anchor="w", pady=(2, 8))

        btns = ttk.Frame(input_tab)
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

        ttk.Button(btns, text="Salvar", command=save_layout).pack(side="right", padx=(6, 0))
        ttk.Button(btns, text="Fechar", command=win.destroy).pack(side="right")

        self._center_on_parent(win)

    def open_pc_settings(self) -> None:
        if self._pc_cfg_window is not None and self._pc_cfg_window.winfo_exists():
            self._pc_cfg_window.lift()
            self._pc_cfg_window.focus_force()
            return

        win = tk.Toplevel(self.root)
        win.title("Flow - Configurações do PC")
        win.resizable(False, False)
        win.transient(self.root)
        win.grab_set()
        self._pc_cfg_window = win

        frame = ttk.Frame(win, padding=14)
        frame.grid(row=0, column=0, sticky="nsew")

        name_var = tk.StringVar(value=self.cfg.pc_name)
        lang_var = tk.StringVar(value=self.cfg.language)
        port_var = tk.StringVar(value=str(self.cfg.port))
        autostart_var = tk.BooleanVar(value=self.cfg.auto_start)
        minimized_var = tk.BooleanVar(value=self.cfg.start_minimized)
        log_var = tk.StringVar(value=self.cfg.log_level)

        ttk.Label(frame, text="Nome do PC:").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Entry(frame, textvariable=name_var, width=28).grid(row=0, column=1, sticky="ew", pady=4, padx=(8, 0))

        ttk.Label(frame, text="Idioma:").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Combobox(frame, textvariable=lang_var, values=LANGUAGES, state="readonly", width=25).grid(
            row=1, column=1, sticky="ew", pady=4, padx=(8, 0)
        )

        ttk.Label(frame, text="Porta:").grid(row=2, column=0, sticky="w", pady=4)
        ttk.Entry(frame, textvariable=port_var, width=12).grid(row=2, column=1, sticky="w", pady=4, padx=(8, 0))

        ttk.Checkbutton(
            frame, text="Iniciar sozinho com o sistema", variable=autostart_var
        ).grid(row=3, column=0, columnspan=2, sticky="w", pady=(8, 2))

        ttk.Checkbutton(
            frame, text="Iniciar minimizado", variable=minimized_var
        ).grid(row=4, column=0, columnspan=2, sticky="w", pady=2)

        ttk.Label(frame, text="Tipo de log salvo:").grid(row=5, column=0, sticky="w", pady=(8, 4))
        ttk.Combobox(frame, textvariable=log_var, values=LOG_LEVELS, state="readonly", width=25).grid(
            row=5, column=1, sticky="ew", pady=(8, 4), padx=(8, 0)
        )

        btns = ttk.Frame(frame)
        btns.grid(row=6, column=0, columnspan=2, sticky="e", pady=(12, 0))

        def on_save() -> None:
            try:
                port_val = int(port_var.get().strip())
                if not (1024 <= port_val <= 65530):
                    raise ValueError
            except ValueError:
                messagebox.showerror("Flow", "Informe uma porta válida entre 1024 e 65530.", parent=win)
                return

            self.cfg.pc_name = name_var.get().strip() or self.cfg.pc_name
            self.client_name_lbl.configure(text=f"Nome deste PC: {self.cfg.pc_name}")
            self.cfg.language = lang_var.get()
            self.cfg.port = port_val
            self.cfg.auto_start = bool(autostart_var.get())
            self.cfg.start_minimized = bool(minimized_var.get())
            self.cfg.log_level = log_var.get()
            self.logger.set_level(self.cfg.log_level)

            save_config(self.cfg)
            apply_autostart(self.cfg.auto_start)
            self.logger.log("Configurações do PC salvas.", level="INFO")
            win.destroy()

        ttk.Button(btns, text="Salvar", command=on_save).pack(side="left", padx=(0, 6))
        ttk.Button(btns, text="Cancelar", command=win.destroy).pack(side="left")
        self._center_on_parent(win)

    def open_log_window(self) -> None:
        if self._log_window is not None and self._log_window.winfo_exists():
            self._log_window.lift()
            self._log_window.focus_force()
            return

        win = tk.Toplevel(self.root)
        win.title("Flow - Log")
        win.geometry("680x400")
        self._log_window = win

        frame = ttk.Frame(win, padding=8)
        frame.pack(fill="both", expand=True)

        text_widget = scrolledtext.ScrolledText(frame, state="disabled", wrap="word", font=("Consolas", 9))
        text_widget.pack(fill="both", expand=True)
        self._log_text = text_widget

        existing = self.logger.get_lines()
        if existing:
            text_widget.configure(state="normal")
            text_widget.insert("end", "\n".join(existing) + "\n")
            text_widget.see("end")
            text_widget.configure(state="disabled")

        btns = ttk.Frame(frame)
        btns.pack(fill="x", pady=(6, 0))

        def clear_logs() -> None:
            self.logger.clear()
            text_widget.configure(state="normal")
            text_widget.delete("1.0", "end")
            text_widget.configure(state="disabled")

        ttk.Button(btns, text="Limpar", command=clear_logs).pack(side="left")
        ttk.Button(btns, text="Abrir pasta de logs", command=lambda: _open_folder(get_config_dir())).pack(
            side="left", padx=(6, 0)
        )
        ttk.Button(btns, text="Fechar", command=win.destroy).pack(side="right")
        self._center_on_parent(win)

    def _on_log_line(self, line: str) -> None:
        def append() -> None:
            if self._log_text is None or not self._log_text.winfo_exists():
                return
            self._log_text.configure(state="normal")
            self._log_text.insert("end", line + "\n")
            self._log_text.see("end")
            self._log_text.configure(state="disabled")

        try:
            self.root.after(0, append)
        except Exception:
            pass

    # ---------------- Bandeja do sistema ---------------- #
    def hide_to_tray(self) -> None:
        self.root.withdraw()

    def show_window(self) -> None:
        self.root.deiconify()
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
