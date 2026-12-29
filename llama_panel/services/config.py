"""llama.cpp 面板：配置与目录约定。"""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
import uuid
from pathlib import Path

from ..platform import current as current_platform

APP_ID = "llama-panel"
APP_NAME = "llama.cpp 面板"
SCHEMA_VERSION = 1


def config_dir() -> Path:
    return current_platform().config_dir()


def data_dir() -> Path:
    return current_platform().data_dir()


def state_dir() -> Path:
    return current_platform().state_dir()


def cache_dir() -> Path:
    return current_platform().cache_dir()


def config_path() -> Path:
    return config_dir() / "config.json"


def installs_dir() -> Path:
    return data_dir() / "installs"


def logs_dir() -> Path:
    return state_dir() / "logs"


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def slugify(text: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", text.strip()).strip("-")
    return (slug.lower() or "item")[:64]


def atomic_write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def load_json(path: Path, default):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except FileNotFoundError:
        return default
    except (OSError, ValueError):
        return default


def default_data() -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "repos": [],
        "profiles": [],
        "installs": [],
        "model_sources": [],
        "presets": [],
        "settings": {
            "theme": "system",
            "log_lines": 5000,
            "build_jobs": 16,
            "default_install": None,
            "last_preset": None,
        },
    }


def migrate(raw: dict, warnings: list[str]) -> dict:
    base = default_data()
    for key, value in base.items():
        raw.setdefault(key, value)
    for key, value in base["settings"].items():
        raw["settings"].setdefault(key, value)
    version = raw.get("schema_version", 0)
    if version > SCHEMA_VERSION:
        warnings.append(f"配置版本 {version} 高于本程序支持的 {SCHEMA_VERSION}，已按兼容模式读取")
    raw["schema_version"] = SCHEMA_VERSION
    for key in ("repos", "profiles", "installs", "model_sources", "presets"):
        if not isinstance(raw.get(key), list):
            raw[key] = []
    return raw


class Config:
    """JSON 配置。所有写入都是原子的，读失败会备份原文件。"""

    def __init__(self, path: Path | str | None = None):
        self.path = Path(path) if path else config_path()
        self.warnings: list[str] = []
        self.data = self._load()

    def _load(self) -> dict:
        if not self.path.exists():
            return default_data()
        try:
            with open(self.path, encoding="utf-8") as handle:
                raw = json.load(handle)
            if not isinstance(raw, dict):
                raise ValueError("配置文件根节点不是对象")
        except (OSError, ValueError) as exc:
            backup = self.path.with_name(f"{self.path.name}.broken-{int(time.time())}")
            try:
                self.path.replace(backup)
            except OSError:
                pass
            self.warnings.append(f"配置读取失败（{exc}），已备份为 {backup.name}，本次使用默认配置")
            return default_data()
        return migrate(raw, self.warnings)

    def save(self) -> None:
        atomic_write_json(self.path, self.data)

    # -- 通用集合操作 -------------------------------------------------
    def items(self, key: str) -> list:
        value = self.data.get(key)
        if not isinstance(value, list):
            value = []
            self.data[key] = value
        return value

    def get(self, key: str, item_id: str | None):
        if not item_id:
            return None
        for item in self.items(key):
            if item.get("id") == item_id:
                return item
        return None

    def insert(self, key: str, item: dict) -> dict:
        self.items(key).append(item)
        return item

    def remove(self, key: str, item_id: str) -> bool:
        items = self.items(key)
        for index, item in enumerate(items):
            if item.get("id") == item_id:
                del items[index]
                return True
        return False

    @property
    def settings(self) -> dict:
        return self.data.setdefault("settings", {})

    @property
    def repos(self) -> list:
        return self.items("repos")

    @property
    def profiles(self) -> list:
        return self.items("profiles")

    @property
    def installs(self) -> list:
        return self.items("installs")

    @property
    def sources(self) -> list:
        return self.items("model_sources")

    @property
    def presets(self) -> list:
        return self.items("presets")

    def profiles_of(self, repo_id: str) -> list:
        return [p for p in self.profiles if p.get("repo_id") == repo_id]

    def install_by_path(self, path: str):
        for item in self.installs:
            if item.get("path") == path:
                return item
        return None

    def default_install(self):
        return self.get("installs", self.settings.get("default_install"))
