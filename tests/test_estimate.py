from __future__ import annotations

from llama_panel.services import estimate, presets

MIB = 1024 * 1024


def fake_entry():
    return {
        "path": "/models/demo.gguf",
        "size": 200 * MIB,
        "n_layers": 2,
        "nextn_layers": 0,
        "n_ctx": 4096,
        "n_heads_kv": 2,
        "mtp": False,
        "mem": {
            "total_mib": 200,
            "input_mib": 20,
            "output_mib": 10,
            "layers": [[80, 0], [90, 0]],
        },
        "kv": {
            "attn_layers": [0, 1],
            "n_main_layers": 2,
            "head_count_kv": 2,
            "key_length": 128,
            "value_length": 128,
            "indexer": None,
            "rs_mib": 0.0,
        },
    }


def test_estimate_requires_preset_and_model(tmp_path):
    assert estimate.estimate_preset(None)["available"] is False
    preset = presets.new_preset("p")
    preset["model"] = "/models/missing.gguf"
    result = estimate.estimate_preset(preset, model_entry=None)
    assert result["available"] is False
    assert "索引" in result["reason"]


def test_estimate_returns_breakdown(monkeypatch):
    monkeypatch.setattr(estimate.current_platform(), "memory_total_mib", lambda: 32000)
    preset = presets.new_preset("p")
    preset["model"] = "/models/demo.gguf"
    preset["params"].update({"ctx": 4096, "ngl": 2, "ubatch": 512, "parallel": 1})
    install = {"devices": [{"id": "ROCm0", "name": "Fake GPU (16384 MiB, 15000 MiB free)"}]}
    result = estimate.estimate_preset(
        preset,
        install=install,
        model_entry=fake_entry(),
        info={"cpu": {"mem_gib": 32}, "gpus": []},
    )
    assert result["available"] is True
    assert result["vram"]["total_mib"] == 16384
    assert result["vram"]["used_mib"] > 0
    assert result["vram"]["breakdown"]["model"] > 0
    assert result["ram"]["total_mib"] == 32000
    assert "显存" in result["tooltip"]


def test_estimate_env_overrides(monkeypatch, tmp_path):
    monkeypatch.setenv("LLAMA_PANEL_EST_GPU_OVERHEAD_MIB", "123")
    import importlib

    reloaded = importlib.reload(estimate)
    try:
        assert reloaded.FIXED_GPU_MIB == 123.0
    finally:
        monkeypatch.delenv("LLAMA_PANEL_EST_GPU_OVERHEAD_MIB")
        importlib.reload(estimate)
