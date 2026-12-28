# -*- mode: python ; coding: utf-8 -*-

from PyInstaller.utils.hooks import collect_all

datas = [
    ("flow/ui", "flow/ui"),
    ("favicon.svg", "."),
    ("faviconOff.svg", "."),
    ("faviconCursorBlock.svg", "."),
    ("favicon.ico", "."),
    ("faviconOff.ico", "."),
    ("faviconCursorBlock.ico", "."),
    ("Icon.png", "."),
    ("IconOff.png", "."),
    ("IconCursorBlcok.png", "."),
]
binaries = []
hiddenimports = [
    "flow",
    "flow.webview_gui",
    "flow.gui",
    "flow.service",
    "flow.config",
    "flow.logger",
    "flow.tray",
    "flow.discovery",
    "flow.protocol",
    "flow.clipboard_hub",
    "flow.clipboard_win",
    "flow.clipboard_crypto",
    "flow.audio_stream",
    "flow.input_kvm",
    "flow.input_injector",
    "flow.hotkeys",
    "flow.updater",
    "flow.win_service",
    "flow.theme",
    "winreg",
    "cryptography.hazmat.primitives.ciphers.aead",
    "cryptography.hazmat.primitives.asymmetric.x25519",
    "cryptography.hazmat.primitives.kdf.hkdf",
]

for pkg in ("webview", "cryptography"):
    try:
        pkg_datas, pkg_bins, pkg_hidden = collect_all(pkg)
        datas += pkg_datas
        binaries += pkg_bins
        hiddenimports += pkg_hidden
    except Exception:
        pass

a = Analysis(
    ["main.py"],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Flow",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    uac_admin=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon="favicon.ico",
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="Flow",
)
