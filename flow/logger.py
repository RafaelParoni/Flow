"""Thread-safe logging and stdout capture for the Flow GUI log viewer."""

from __future__ import annotations

from collections import deque
from datetime import datetime
from pathlib import Path
import threading
from typing import Callable, Optional

from flow.config import get_log_path

_LEVEL_RANK = {
    "DEBUG": 10,
    "INFO": 20,
    "WARNING": 30,
    "ERROR": 40,
    "Nenhum": 100,
}


class FlowLogger:
    """Stores recent log lines in memory and optionally writes them to flow.log."""

    def __init__(
        self,
        log_level: str = "INFO",
        log_path: Optional[Path] = None,
        max_lines: int = 1000,
    ) -> None:
        self.log_level = log_level if log_level in _LEVEL_RANK else "INFO"
        self.log_path = log_path or get_log_path()
        self._lines: deque[str] = deque(maxlen=max_lines)
        self._lock = threading.Lock()
        self._listeners: list[Callable[[str], None]] = []

    def set_level(self, level: str) -> None:
        if level in _LEVEL_RANK:
            self.log_level = level

    def add_listener(self, cb: Callable[[str], None]) -> None:
        with self._lock:
            if cb not in self._listeners:
                self._listeners.append(cb)

    def remove_listener(self, cb: Callable[[str], None]) -> None:
        with self._lock:
            if cb in self._listeners:
                self._listeners.remove(cb)

    def get_lines(self) -> list[str]:
        with self._lock:
            return list(self._lines)

    def clear(self) -> None:
        with self._lock:
            self._lines.clear()

    def log(self, message: str, level: str = "INFO") -> None:
        msg = message.rstrip("\r\n")
        if not msg:
            return
        ts = datetime.now().strftime("%H:%M:%S")
        line = f"[{ts}] [{level}] {msg}"

        with self._lock:
            self._lines.append(line)
            listeners = list(self._listeners)

        if _LEVEL_RANK.get(level, 20) >= _LEVEL_RANK.get(self.log_level, 20):
            try:
                self.log_path.parent.mkdir(parents=True, exist_ok=True)
                with open(self.log_path, "a", encoding="utf-8") as f:
                    f.write(line + "\n")
            except OSError:
                pass

        for cb in listeners:
            try:
                cb(line)
            except Exception:
                pass


class StdoutLogStream:
    """Minimal file-like object that forwards print() lines to FlowLogger."""

    def __init__(self, logger: FlowLogger, original=None) -> None:
        self._logger = logger
        self._original = original
        self._buf = ""

    def write(self, data: str) -> int:
        if self._original is not None:
            try:
                self._original.write(data)
            except Exception:
                pass
        self._buf += data
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            stripped = line.strip()
            if stripped:
                level = "ERROR" if "ERRO" in stripped.upper() else "INFO"
                self._logger.log(stripped, level=level)
        return len(data)

    def flush(self) -> None:
        if self._original is not None:
            try:
                self._original.flush()
            except Exception:
                pass
