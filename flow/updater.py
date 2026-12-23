"""GitHub Releases update checker and in-place updater for Flow (stdlib-only)."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile
from typing import Callable, Optional

from flow import APP_VERSION

GITHUB_REPO = "RafaelParoni/Flow"
RELEASES_API_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Top-level entries preserved when applying an in-place update
_PRESERVE_NAMES = {".git", ".venv", "venv", "__pycache__", ".idea", ".vscode"}


@dataclass(frozen=True)
class UpdateInfo:
    version: str
    tag_name: str
    title: str
    notes: str
    zip_url: str
    html_url: str

    def to_dict(self) -> dict:
        return {
            "available": True,
            "current_version": APP_VERSION,
            "version": self.version,
            "tag_name": self.tag_name,
            "title": self.title,
            "notes": self.notes,
            "zip_url": self.zip_url,
            "html_url": self.html_url,
        }


def parse_version(raw: str) -> tuple[int, ...]:
    """Parse a version/tag string like 'v1.3.2' or '1.4' into a numeric tuple."""
    cleaned = (raw or "").strip().lstrip("vV")
    nums = [int(p) for p in re.findall(r"\d+", cleaned)]
    return tuple(nums) if nums else (0,)


def is_newer_version(remote: str, current: str = APP_VERSION) -> bool:
    r = parse_version(remote)
    c = parse_version(current)
    max_len = max(len(r), len(c))
    r_pad = r + (0,) * (max_len - len(r))
    c_pad = c + (0,) * (max_len - len(c))
    return r_pad > c_pad


def check_for_update(
    current_version: str = APP_VERSION,
    timeout: float = 5.0,
) -> Optional[UpdateInfo]:
    """Query GitHub Releases latest endpoint. Returns UpdateInfo if newer, else None."""
    req = urllib.request.Request(
        RELEASES_API_URL,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"Flow-Updater/{current_version}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                return None
            data = json.loads(resp.read().decode("utf-8"))
    except (OSError, urllib.error.URLError, json.JSONDecodeError, ValueError):
        return None

    tag_name = str(data.get("tag_name") or "").strip()
    if not tag_name or not is_newer_version(tag_name, current_version):
        return None

    zip_url = str(data.get("zipball_url") or "").strip()
    if not zip_url:
        return None

    return UpdateInfo(
        version=tag_name.lstrip("vV"),
        tag_name=tag_name,
        title=str(data.get("name") or tag_name).strip(),
        notes=str(data.get("body") or "").strip(),
        zip_url=zip_url,
        html_url=str(data.get("html_url") or f"https://github.com/{GITHUB_REPO}/releases/latest"),
    )


def _safe_extract_zip(zf: zipfile.ZipFile, dest_dir: Path) -> None:
    dest_resolved = dest_dir.resolve()
    for member in zf.infolist():
        target = (dest_dir / member.filename).resolve()
        if not str(target).startswith(str(dest_resolved)):
            raise ValueError(f"Caminho inválido no pacote de atualização: {member.filename}")
    zf.extractall(dest_dir)


def _copy_tree_overwrite(src_root: Path, dst_root: Path) -> None:
    for item in src_root.iterdir():
        if item.name in _PRESERVE_NAMES:
            continue
        dst = dst_root / item.name
        if item.is_dir():
            dst.mkdir(parents=True, exist_ok=True)
            _copy_tree_overwrite(item, dst)
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, dst)


def download_and_apply_update(
    zip_url: str,
    target_dir: Path = PROJECT_ROOT,
    on_progress: Optional[Callable[[str], None]] = None,
    install_deps: bool = True,
) -> None:
    """Download the GitHub release zipball and overwrite project files in place."""
    if on_progress:
        on_progress("Baixando atualização do GitHub...")

    with tempfile.TemporaryDirectory(prefix="flow_update_") as tmp:
        tmp_path = Path(tmp)
        zip_path = tmp_path / "update.zip"
        extract_dir = tmp_path / "extracted"
        extract_dir.mkdir(parents=True, exist_ok=True)

        req = urllib.request.Request(
            zip_url,
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": f"Flow-Updater/{APP_VERSION}",
            },
        )
        with urllib.request.urlopen(req, timeout=30.0) as resp:
            with open(zip_path, "wb") as out:
                shutil.copyfileobj(resp, out)

        if on_progress:
            on_progress("Extraindo arquivos...")

        with zipfile.ZipFile(zip_path, "r") as zf:
            _safe_extract_zip(zf, extract_dir)

        entries = [p for p in extract_dir.iterdir() if p.is_dir()]
        src_root = entries[0] if len(entries) == 1 else extract_dir

        if on_progress:
            on_progress("Aplicando atualização...")

        _copy_tree_overwrite(src_root, target_dir)

        req_file = target_dir / "requirements.txt"
        if install_deps and req_file.exists():
            if on_progress:
                on_progress("Atualizando dependências...")
            try:
                subprocess.run(
                    [sys.executable, "-m", "pip", "install", "-q", "-r", str(req_file)],
                    timeout=120,
                    check=False,
                )
            except Exception:
                pass


def relaunch_app() -> None:
    """Spawn a fresh Flow process pointing at main.py."""
    main_script = PROJECT_ROOT / "main.py"
    if main_script.exists():
        subprocess.Popen([sys.executable, str(main_script)], cwd=str(PROJECT_ROOT))
