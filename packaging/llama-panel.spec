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

# Bundled gfx803 compiler launcher (console helper next to the GUI executable).  It shares
# the main onedir `_internal/` tree via the single COLLECT below, so the frozen runtime loads
# `llama_panel/data/hip_legacy_compile.py` from the data files collected with the GUI.  Each
# EXE carries its own bootstrap PYZ; binary/data dependencies are merged by COLLECT.
hip = Analysis(
    [str(ROOT / "packaging" / "hip_launcher_entry.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "gi", "PyQt5", "PyQt6"],
    noarchive=False,
)

hip_pyz = PYZ(hip.pure)

hip_exe = EXE(
    hip_pyz,
    hip.scripts,
    [],
    exclude_binaries=True,
    name="llama-panel-hip-launcher",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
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
    hip_exe,
    hip.binaries,
    hip.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="llama-panel",
)
