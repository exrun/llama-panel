"""Entry point for the bundled ``llama-panel-hip-launcher`` helper executable.

The frozen runtime presents the same argv layout as invoking the script with Python:
``argv[0]`` is the helper executable, ``argv[1]`` is the real compiler and the remaining
arguments are the compiler command line.  The shared implementation lives in the packaged
data file ``llama_panel/data/hip_legacy_compile.py`` so the helper and the source-tree
fallback always run identical code.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

_SCRIPT_REL = Path("llama_panel") / "data" / "hip_legacy_compile.py"


def _script_path() -> Path:
    if getattr(sys, "frozen", False):
        base = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    else:
        base = Path(__file__).resolve().parents[1]
    return base / _SCRIPT_REL


def _load_module():
    script = _script_path()
    spec = importlib.util.spec_from_file_location("llama_panel_hip_legacy_compile", script)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load HIP compiler launcher from {script}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


if __name__ == "__main__":
    raise SystemExit(_load_module().main(sys.argv))
