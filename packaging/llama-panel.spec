# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec (onedir) shared by Linux and Windows builds."""

import sys
from pathlib import Path

ROOT = Path(SPECPATH).parent

exe_kwargs = {}
if sys.platform == "win32":
    exe_kwargs["icon"] = str(ROOT / "packaging" / "windows" / "llama-panel.ico")
    exe_kwargs["version"] = str(ROOT / "packaging" / "windows" / "version_info.txt")
elif sys.platform.startswith("linux"):
    exe_kwargs["icon"] = str(ROOT / "packaging" / "linux" / "llama-panel.svg")

a = Analysis(
    [str(ROOT / "packaging" / "entry.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=[
        (str(ROOT / "llama_panel" / "data"), "llama_panel/data"),
        (str(ROOT / "llama_panel" / "assets"), "llama_panel/assets"),
    ],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "gi", "PyQt5", "PyQt6"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="llama-panel",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    **exe_kwargs,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="llama-panel",
)
