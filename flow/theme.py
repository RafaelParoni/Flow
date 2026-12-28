"""Paroni System warm-charcoal + orange theme matching flow.rafaelparoni.dev."""

from __future__ import annotations

import ctypes
import sys
import tkinter as tk
from tkinter import ttk

# Paroni System palette (Dark Mode)
BG_APP = "#111110"
BG_HEADER = "#181816"
BG_CARD = "#181816"
BG_CARD_ACTIVE = "#1C1C19"
BG_INPUT = "#141412"
BG_BUTTON = "#1C1C19"
BG_HOVER = "#262522"
BG_PILL = "#1C1C19"
BG_IP_PILL = "#291810"
BORDER = "#282724"
BORDER_SUBTLE = "#282724"
BORDER_ACTIVE = "#FC5A0F"
BORDER_IP_PILL = "#7A3413"

TEXT_PRIMARY = "#F3F2EE"
TEXT_SECONDARY = "#A19F97"
TEXT_MUTED = "#76746D"

# Vibrant orange accent (matching flow.rafaelparoni.dev)
ACCENT = "#FC5A0F"
ACCENT_HOVER = "#FF7433"
ACCENT_ACTIVE = "#E04D0A"
ACCENT_TEXT = "#FC5A0F"

SUCCESS = "#FC5A0F"
DANGER = "#E5484D"
DANGER_HOVER = "#DC2626"

GRID_EMPTY_BG = "#141412"
GRID_EMPTY_BORDER = "#282724"
GRID_HOST_BG = "#2D1910"
GRID_HOST_FG = "#F3F2EE"
GRID_CLIENT_BG = "#1C1C19"
GRID_CLIENT_FG = "#F3F2EE"

FONT_FAMILY = "Segoe UI"
FONT_MONO = "Consolas"


def _get_toplevel_hwnd(window: tk.Misc) -> int:
    window.update_idletasks()
    hwnd = ctypes.windll.user32.GetParent(window.winfo_id())
    return hwnd if hwnd else window.winfo_id()


def apply_dark_titlebar(window: tk.Misc) -> None:
    """Enable Windows 10/11 immersive dark title bar and rounded corners when supported."""
    if sys.platform != "win32":
        return
    try:
        hwnd = _get_toplevel_hwnd(window)
        value = ctypes.c_int(1)
        for attr in (20, 19):
            res = ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, attr, ctypes.byref(value), ctypes.sizeof(value)
            )
            if res == 0:
                break
        # DWMWA_WINDOW_CORNER_PREFERENCE = 33, DWMWCP_ROUND = 2 (Windows 11)
        corner = ctypes.c_int(2)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            hwnd, 33, ctypes.byref(corner), ctypes.sizeof(corner)
        )
    except Exception:
        pass


def ensure_taskbar_icon(window: tk.Misc) -> None:
    """Keep a frameless (overrideredirect) Tkinter window visible in the Windows taskbar."""
    if sys.platform != "win32":
        return
    try:
        GWL_EXSTYLE = -20
        WS_EX_APPWINDOW = 0x00040000
        WS_EX_TOOLWINDOW = 0x00000080
        SWP_NOMOVE = 0x0002
        SWP_NOSIZE = 0x0001
        SWP_NOZORDER = 0x0004
        SWP_FRAMECHANGED = 0x0020

        hwnd = _get_toplevel_hwnd(window)
        style = ctypes.windll.user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        style = (style & ~WS_EX_TOOLWINDOW) | WS_EX_APPWINDOW
        ctypes.windll.user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style)
        ctypes.windll.user32.SetWindowPos(
            hwnd, 0, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_FRAMECHANGED
        )
    except Exception:
        pass


def minimize_window(window: tk.Misc) -> None:
    """Minimize a frameless window to the Windows taskbar cleanly."""
    if sys.platform != "win32":
        return
    try:
        SW_MINIMIZE = 6
        hwnd = _get_toplevel_hwnd(window)
        ctypes.windll.user32.ShowWindow(hwnd, SW_MINIMIZE)
    except Exception:
        pass


def _draw_rounded_rect(
    cv: tk.Canvas, x1: float, y1: float, x2: float, y2: float, r: float, **kwargs
) -> int:
    points = [
        x1 + r, y1,
        x2 - r, y1,
        x2, y1,
        x2, y1 + r,
        x2, y2 - r,
        x2, y2,
        x2 - r, y2,
        x1 + r, y2,
        x1, y2,
        x1, y2 - r,
        x1, y1 + r,
        x1, y1,
    ]
    return cv.create_polygon(points, smooth=True, **kwargs)


def make_card(parent: tk.Misc, title: str | None = None, padding: int = 12) -> tk.Frame:
    """Create a sleek dark card frame with optional uppercase label."""
    outer = tk.Frame(
        parent,
        bg=BG_CARD,
        highlightbackground=BORDER,
        highlightthickness=1,
        bd=0,
    )
    inner = tk.Frame(outer, bg=BG_CARD, padx=padding, pady=padding - 2)
    inner.pack(fill="both", expand=True)
    if title:
        tk.Label(
            inner,
            text=title.upper(),
            bg=BG_CARD,
            fg=TEXT_SECONDARY,
            font=(FONT_FAMILY, 8, "bold"),
            anchor="w",
        ).pack(fill="x", pady=(0, 8))
    body = tk.Frame(inner, bg=BG_CARD)
    body.pack(fill="both", expand=True)
    outer.body = body  # type: ignore[attr-defined]
    return outer


class ModernCheckbox(tk.Frame):
    """Crisp rounded checkbox with white checkmark."""

    def __init__(
        self,
        parent: tk.Misc,
        text: str,
        variable: tk.BooleanVar,
        command=None,
        bg: str = BG_CARD,
        fg: str = TEXT_PRIMARY,
        font: tuple = (FONT_FAMILY, 9),
    ) -> None:
        super().__init__(parent, bg=bg, cursor="hand2")
        self.variable = variable
        self._command = command
        self._bg = bg
        self._fg = fg
        self._enabled = True
        self._hover = False

        self._cv = tk.Canvas(
            self, width=17, height=17, bg=bg, highlightthickness=0, bd=0, cursor="hand2"
        )
        self._cv.pack(side="left", padx=(0, 8))

        self._lbl = tk.Label(self, text=text, bg=bg, fg=fg, font=font, cursor="hand2")
        self._lbl.pack(side="left")

        for w in (self, self._cv, self._lbl):
            w.bind("<Button-1>", self._on_click)
            w.bind("<Enter>", self._on_enter)
            w.bind("<Leave>", self._on_leave)

        self._trace_id = self.variable.trace_add("write", lambda *_: self._draw())
        self.bind("<Destroy>", self._on_destroy)
        self._draw()

    def set_bg(self, bg: str) -> None:
        self._bg = bg
        super().configure(bg=bg)
        self._cv.configure(bg=bg)
        self._lbl.configure(bg=bg)
        self._draw()

    def _on_destroy(self, _e: tk.Event) -> None:
        try:
            self.variable.trace_remove("write", self._trace_id)
        except tk.TclError:
            pass

    def configure(self, cnf=None, **kw):  # type: ignore[override]
        if "state" in kw:
            state = kw.pop("state")
            self._enabled = state != "disabled"
            cursor = "hand2" if self._enabled else "arrow"
            super().configure(cursor=cursor)
            self._cv.configure(cursor=cursor)
            self._lbl.configure(
                cursor=cursor, fg=self._fg if self._enabled else TEXT_MUTED
            )
            self._draw()
        if cnf or kw:
            return super().configure(cnf, **kw)
        return None

    config = configure

    def _on_enter(self, _e: tk.Event) -> None:
        self._hover = True
        self._draw()

    def _on_leave(self, _e: tk.Event) -> None:
        self._hover = False
        self._draw()

    def _on_click(self, _e: tk.Event) -> None:
        if not self._enabled:
            return
        self.variable.set(not self.variable.get())
        if self._command:
            self._command()

    def _draw(self) -> None:
        cv = self._cv
        cv.delete("all")
        checked = bool(self.variable.get())

        if not self._enabled:
            fill = "#242320" if checked else self._bg
            outline = "#282724"
            check_color = TEXT_MUTED
        elif checked:
            fill = ACCENT_HOVER if self._hover else ACCENT
            outline = ACCENT_TEXT if self._hover else ACCENT
            check_color = "#FFFFFF"
        else:
            fill = BG_HOVER if self._hover else BG_INPUT
            outline = ACCENT_TEXT if self._hover else BORDER_SUBTLE
            check_color = "#FFFFFF"

        _draw_rounded_rect(cv, 1, 1, 16, 16, 4, fill=fill, outline=outline, width=1.2)
        if checked:
            cv.create_line(
                4.2, 8.8, 7.2, 11.8, 12.8, 5.5,
                fill=check_color, width=2.0, capstyle="round", joinstyle="round",
            )


class ModernRadio(tk.Frame):
    """Crisp circular radio button matching the mockup."""

    def __init__(
        self,
        parent: tk.Misc,
        text: str,
        variable: tk.StringVar,
        value: str,
        command=None,
        bg: str = BG_CARD,
    ) -> None:
        super().__init__(parent, bg=bg, cursor="hand2")
        self.variable = variable
        self.value = value
        self._command = command
        self._bg = bg
        self._hover = False

        self._cv = tk.Canvas(
            self, width=18, height=18, bg=bg, highlightthickness=0, bd=0, cursor="hand2"
        )
        self._cv.pack(side="left", padx=(0, 8))

        self._lbl = tk.Label(
            self, text=text, bg=bg, fg=TEXT_PRIMARY, font=(FONT_FAMILY, 10, "bold"), cursor="hand2"
        )
        self._lbl.pack(side="left")

        for w in (self, self._cv, self._lbl):
            w.bind("<Button-1>", self._on_click)
            w.bind("<Enter>", self._on_enter)
            w.bind("<Leave>", self._on_leave)

        self._trace_id = self.variable.trace_add("write", lambda *_: self._draw())
        self.bind("<Destroy>", self._on_destroy)
        self._draw()

    def set_bg(self, bg: str) -> None:
        self._bg = bg
        super().configure(bg=bg)
        self._cv.configure(bg=bg)
        self._lbl.configure(bg=bg)
        self._draw()

    def _on_destroy(self, _e: tk.Event) -> None:
        try:
            self.variable.trace_remove("write", self._trace_id)
        except tk.TclError:
            pass

    def _on_enter(self, _e: tk.Event) -> None:
        self._hover = True
        self._draw()

    def _on_leave(self, _e: tk.Event) -> None:
        self._hover = False
        self._draw()

    def _on_click(self, _e: tk.Event) -> None:
        self.variable.set(self.value)
        if self._command:
            self._command()

    def _draw(self) -> None:
        cv = self._cv
        cv.delete("all")
        selected = self.variable.get() == self.value
        outline = ACCENT_TEXT if selected else (TEXT_SECONDARY if self._hover else "#3D3C37")
        fill = BG_INPUT if selected else self._bg
        _draw_rounded_rect(cv, 2, 2, 16, 16, 2, fill=fill, outline=outline, width=1.6)
        if selected:
            cv.create_rectangle(6, 6, 12, 12, fill=ACCENT_TEXT, outline="")
        self._lbl.configure(fg=TEXT_PRIMARY if selected else TEXT_MUTED)


class ModernTogglePill(tk.Frame):
    """Pill-shaped toggle switch with label, matching the mockup's Funções bar."""

    def __init__(
        self,
        parent: tk.Misc,
        text: str,
        variable: tk.BooleanVar,
        command=None,
        outer_bg: str = BG_CARD,
    ) -> None:
        self._pill_bg = "#181816"
        self._pill_border = "#282724"
        super().__init__(
            parent,
            bg=self._pill_bg,
            highlightbackground=self._pill_border,
            highlightthickness=1,
            padx=8,
            pady=6,
            cursor="hand2",
        )
        self.variable = variable
        self._command = command
        self._hover = False

        self._cv = tk.Canvas(
            self,
            width=36,
            height=20,
            bg=self._pill_bg,
            highlightthickness=0,
            bd=0,
            cursor="hand2",
        )
        self._cv.pack(side="left", padx=(0, 8))

        self._lbl = tk.Label(
            self,
            text=text,
            bg=self._pill_bg,
            fg=TEXT_PRIMARY,
            font=(FONT_FAMILY, 9, "bold"),
            cursor="hand2",
        )
        self._lbl.pack(side="left", padx=(0, 4))

        for w in (self, self._cv, self._lbl):
            w.bind("<Button-1>", self._on_click)
            w.bind("<Enter>", self._on_enter)
            w.bind("<Leave>", self._on_leave)

        self._trace_id = self.variable.trace_add("write", lambda *_: self._draw())
        self.bind("<Destroy>", self._on_destroy)
        self._draw()

    def _on_destroy(self, _e: tk.Event) -> None:
        try:
            self.variable.trace_remove("write", self._trace_id)
        except tk.TclError:
            pass

    def _on_enter(self, _e: tk.Event) -> None:
        self._hover = True
        self._draw()

    def _on_leave(self, _e: tk.Event) -> None:
        self._hover = False
        self._draw()

    def _on_click(self, _e: tk.Event) -> None:
        self.variable.set(not self.variable.get())
        if self._command:
            self._command()

    def _draw(self) -> None:
        cv = self._cv
        cv.delete("all")
        on = bool(self.variable.get())

        track_color = (ACCENT_HOVER if self._hover else ACCENT) if on else "#282724"
        border_color = BORDER_ACTIVE if (on and self._hover) else (BORDER_IP_PILL if on else self._pill_border)
        self.configure(highlightbackground=border_color)

        _draw_rounded_rect(cv, 2, 3, 34, 17, 2, fill=track_color, outline="")
        if on:
            cv.create_rectangle(20, 5, 32, 15, fill="#FFFFFF", outline="")
            self._lbl.configure(fg=TEXT_PRIMARY)
        else:
            cv.create_rectangle(4, 5, 16, 15, fill="#A19F97", outline="")
            self._lbl.configure(fg=TEXT_SECONDARY)


def apply_theme(root: tk.Tk) -> ttk.Style:
    """Apply the Flow mockup dark-slate + cyan ttk theme globally."""
    root.configure(bg=BG_APP)
    style = ttk.Style(root)
    style.theme_use("clam")

    root.option_add("*TCombobox*Listbox.background", BG_INPUT)
    root.option_add("*TCombobox*Listbox.foreground", TEXT_PRIMARY)
    root.option_add("*TCombobox*Listbox.selectBackground", ACCENT)
    root.option_add("*TCombobox*Listbox.selectForeground", "#FFFFFF")
    root.option_add("*Menu.background", BG_CARD)
    root.option_add("*Menu.foreground", TEXT_PRIMARY)
    root.option_add("*Menu.activeBackground", ACCENT)
    root.option_add("*Menu.activeForeground", "#FFFFFF")
    root.option_add("*Menu.borderWidth", 0)

    style.configure(".", font=(FONT_FAMILY, 9), background=BG_CARD, foreground=TEXT_PRIMARY)

    style.configure("TLabel", background=BG_CARD, foreground=TEXT_SECONDARY, font=(FONT_FAMILY, 9))
    style.map(
        "TLabel",
        background=[("disabled", BG_CARD), ("active", BG_CARD)],
        foreground=[("disabled", TEXT_MUTED)],
    )

    # Inputs
    style.configure(
        "TEntry",
        fieldbackground=BG_INPUT,
        foreground=TEXT_PRIMARY,
        insertcolor="#FFFFFF",
        bordercolor=BORDER_SUBTLE,
        lightcolor=BORDER_SUBTLE,
        darkcolor=BORDER_SUBTLE,
        padding=(10, 7),
    )
    style.map(
        "TEntry",
        bordercolor=[("focus", ACCENT), ("hover", "#3D3C37"), ("disabled", "#22211E")],
        fieldbackground=[("disabled", "#141412")],
        foreground=[("disabled", TEXT_MUTED)],
    )

    style.configure(
        "TCombobox",
        fieldbackground=BG_INPUT,
        background=BG_BUTTON,
        foreground=TEXT_PRIMARY,
        arrowcolor=TEXT_SECONDARY,
        bordercolor=BORDER_SUBTLE,
        lightcolor=BORDER_SUBTLE,
        darkcolor=BORDER_SUBTLE,
        padding=(10, 6),
    )
    style.map(
        "TCombobox",
        fieldbackground=[("readonly", BG_INPUT), ("disabled", "#141412")],
        foreground=[("readonly", TEXT_PRIMARY), ("disabled", TEXT_MUTED)],
        bordercolor=[("focus", ACCENT)],
    )

    # Secondary button (Configuração do servidor / Procurar...)
    style.configure(
        "TButton",
        background=BG_BUTTON,
        foreground=TEXT_PRIMARY,
        bordercolor=BORDER_SUBTLE,
        lightcolor=BORDER_SUBTLE,
        darkcolor=BORDER_SUBTLE,
        padding=(14, 7),
        font=(FONT_FAMILY, 9, "bold"),
        relief="flat",
    )
    style.map(
        "TButton",
        background=[("active", BG_HOVER), ("disabled", "#161614")],
        foreground=[("disabled", TEXT_MUTED)],
        bordercolor=[("active", "#FC5A0F"), ("disabled", "#22211E")],
    )

    # Outline button (Fechar / Cancelar in dialogs)
    style.configure(
        "Outline.TButton",
        background=BG_APP,
        foreground=TEXT_SECONDARY,
        bordercolor=BORDER_SUBTLE,
        lightcolor=BORDER_SUBTLE,
        darkcolor=BORDER_SUBTLE,
        padding=(16, 7),
        font=(FONT_FAMILY, 9, "bold"),
        relief="flat",
    )
    style.map(
        "Outline.TButton",
        background=[("active", BG_BUTTON), ("disabled", BG_APP)],
        foreground=[("active", TEXT_PRIMARY), ("disabled", TEXT_MUTED)],
    )

    # Primary cyan INICIAR / Salvar button
    style.configure(
        "Start.TButton",
        background=ACCENT,
        foreground="#FFFFFF",
        bordercolor=ACCENT,
        lightcolor=ACCENT,
        darkcolor=ACCENT,
        padding=(24, 9),
        font=(FONT_FAMILY, 9, "bold"),
        relief="flat",
    )
    style.map(
        "Start.TButton",
        background=[("active", ACCENT_HOVER), ("pressed", ACCENT_ACTIVE), ("disabled", BG_HOVER)],
        foreground=[("disabled", TEXT_MUTED)],
    )

    # Alias for Salvar buttons in dialogs
    style.configure(
        "Primary.TButton",
        background=ACCENT,
        foreground="#FFFFFF",
        bordercolor=ACCENT,
        lightcolor=ACCENT,
        darkcolor=ACCENT,
        padding=(18, 7),
        font=(FONT_FAMILY, 9, "bold"),
        relief="flat",
    )
    style.map(
        "Primary.TButton",
        background=[("active", ACCENT_HOVER), ("pressed", ACCENT_ACTIVE), ("disabled", BG_HOVER)],
        foreground=[("disabled", TEXT_MUTED)],
    )

    # Red PARAR button
    style.configure(
        "Danger.TButton",
        background=DANGER,
        foreground="#FFFFFF",
        bordercolor=DANGER,
        lightcolor=DANGER,
        darkcolor=DANGER,
        padding=(24, 9),
        font=(FONT_FAMILY, 9, "bold"),
        relief="flat",
    )
    style.map(
        "Danger.TButton",
        background=[("active", DANGER_HOVER), ("disabled", BG_HOVER)],
        foreground=[("disabled", TEXT_MUTED)],
    )

    # Notebook (Host Settings tabs)
    style.configure("TNotebook", background=BG_APP, borderwidth=0, tabmargins=(0, 0, 0, 0))
    style.configure(
        "TNotebook.Tab",
        background=BG_CARD,
        foreground=TEXT_SECONDARY,
        padding=(14, 7),
        font=(FONT_FAMILY, 9, "bold"),
        borderwidth=0,
    )
    style.map(
        "TNotebook.Tab",
        background=[("selected", ACCENT), ("active", BG_HOVER)],
        foreground=[("selected", "#FFFFFF"), ("active", TEXT_PRIMARY)],
    )

    style.configure("TSeparator", background=BORDER)
    return style
