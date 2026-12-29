from __future__ import annotations

import json

from llama_panel.services import config


def test_dirs_follow_env_overrides(tmp_path):
    assert config.config_dir() == tmp_path / "config"
    assert config.data_dir() == tmp_path / "data"
    assert config.state_dir() == tmp_path / "state"
    assert config.cache_dir() == tmp_path / "cache"
    assert config.installs_dir() == tmp_path / "data" / "installs"
    assert config.logs_dir() == tmp_path / "state" / "logs"


def test_save_and_reload_roundtrip(tmp_path):
    path = tmp_path / "config.json"
    cfg = config.Config(path)
    cfg.insert("repos", {"id": "rp_1", "name": "llama.cpp", "path": "/tmp/llama.cpp"})
    cfg.settings["default_install"] = "in_1"
    cfg.save()

    again = config.Config(path)
    assert again.repos == [{"id": "rp_1", "name": "llama.cpp", "path": "/tmp/llama.cpp"}]
    assert again.settings["default_install"] == "in_1"
    assert again.data["schema_version"] == config.SCHEMA_VERSION
    assert again.warnings == []


def test_unknown_fields_and_collections_are_preserved(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps({"schema_version": 1, "future_field": {"keep": True}, "presets": []}),
        encoding="utf-8",
    )
    cfg = config.Config(path)
    assert cfg.data["future_field"] == {"keep": True}
    cfg.insert("presets", {"id": "ps_1", "name": "demo"})
    cfg.save()
    reloaded = json.loads(path.read_text(encoding="utf-8"))
    assert reloaded["future_field"] == {"keep": True}
    assert reloaded["presets"][0]["id"] == "ps_1"


def test_corrupt_config_is_backed_up(tmp_path):
    path = tmp_path / "config.json"
    path.write_text("{not valid json", encoding="utf-8")
    cfg = config.Config(path)
    assert cfg.repos == []
    assert cfg.warnings and "配置读取失败" in cfg.warnings[0]
    backups = list(tmp_path.glob("config.json.broken-*"))
    assert backups, "corrupt config should be kept as a backup"
    assert not path.exists()


def test_insert_get_remove(tmp_path):
    cfg = config.Config(tmp_path / "config.json")
    item = cfg.insert("installs", {"id": "in_1", "name": "a"})
    assert cfg.get("installs", "in_1") is item
    assert cfg.remove("installs", "in_1") is True
    assert cfg.remove("installs", "missing") is False
    assert cfg.get("installs", None) is None
