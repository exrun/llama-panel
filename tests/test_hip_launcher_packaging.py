from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENTRY = ROOT / "packaging" / "hip_launcher_entry.py"
SPEC = ROOT / "packaging" / "llama-panel.spec"


def test_hip_launcher_entry_loads_shared_script_in_source_tree():
    proc = subprocess.run(
        [sys.executable, str(ENTRY)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 2
    assert "usage: hip_legacy_compile.py" in proc.stderr


def test_spec_builds_console_launcher_sharing_onedir_collect():
    text = SPEC.read_text(encoding="utf-8")
    assert "packaging" in text and "hip_launcher_entry.py" in text
    assert 'name="llama-panel-hip-launcher"' in text
    assert "console=True" in text
    assert "hip.scripts" in text
    assert "hip_exe," in text
