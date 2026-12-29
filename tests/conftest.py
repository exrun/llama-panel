from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture(autouse=True)
def isolated_dirs(tmp_path, monkeypatch):
    """Keep every test away from the real user config/data directories."""
    monkeypatch.setenv("LLAMA_PANEL_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("LLAMA_PANEL_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("LLAMA_PANEL_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("LLAMA_PANEL_CACHE_DIR", str(tmp_path / "cache"))
    yield
