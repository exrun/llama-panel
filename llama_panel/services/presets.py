"""运行参数：声明式参数表 → 命令行。"""

from __future__ import annotations

import hashlib
import json
import re
import shlex
from pathlib import Path

from . import config, installs
from .tasks import capture

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
_SPECS: dict | None = None


def load_specs() -> dict:
    global _SPECS
    if _SPECS is None:
        with open(DATA_DIR / "arg_specs.json", encoding="utf-8") as handle:
            _SPECS = json.load(handle)
    return _SPECS


def groups() -> list[dict]:
    return load_specs()["groups"]


def specs() -> list[dict]:
    return load_specs()["specs"]


def spec(spec_id: str) -> dict | None:
    for item in specs():
        if item["id"] == spec_id:
            return item
    return None


def specs_for_mode(mode: str) -> list[dict]:
    return [item for item in specs() if mode in item.get("modes", ["server", "cli"])]


def defaults() -> dict:
    return {item["id"]: item.get("default") for item in specs()}


SPEC_TYPES = ("draft-mtp", "draft-dflash")


def new_preset(name: str = "新预设") -> dict:
    params = defaults()
    params.update({"spec_type": "none", "spec_draft_model": ""})
    return {
        "id": config.new_id("ps"),
        "name": name,
        "install_id": "",
        "mode": "server",
        "model": "",
        "mmproj": "",
        "params": params,
        "extra_args": "",
        "env": {},
    }


def spec_capabilities(model: dict | None) -> dict:
    """根据扫描结果判断模型支持哪些投机解码器。

    - MTP：主模型带 blk.<block_count-1>.nextn.eh_proj.weight 张量（主模型内置），
      或者同来源里有独立的 MTP 草稿模型（mtp-*.gguf）。
    - DFlash：同来源里有配套的 dflash-*.gguf 草稿模型。
    """
    empty = {
        "known": False,
        "role": "",
        "mtp_builtin": False,
        "nextn_layers": None,
        "mtp_drafts": [],
        "dflash_drafts": [],
    }
    if not model:
        return empty
    if "role" not in model and "drafts" not in model:
        # 旧版索引没有投机解码字段，视为未知，等重新扫描
        return empty
    role = model.get("role", "model")
    if role != "model":
        return {**empty, "known": True, "role": role}
    drafts = model.get("drafts") or {}

    def _existing(paths):
        return [path for path in paths if path and Path(path).exists()]

    return {
        "known": True,
        "role": role,
        "mtp_builtin": bool(model.get("mtp")),
        "nextn_layers": model.get("nextn_layers"),
        "mtp_drafts": _existing(drafts.get("mtp", [])),
        "dflash_drafts": _existing(drafts.get("dflash", [])),
    }


def spec_types_for(model: dict | None) -> list[str]:
    caps = spec_capabilities(model)
    result = []
    if caps["mtp_builtin"] or caps["mtp_drafts"]:
        result.append("draft-mtp")
    if caps["dflash_drafts"]:
        result.append("draft-dflash")
    return result


def _format(value, spec_item: dict) -> str:
    if spec_item.get("type") == "float":
        digits = spec_item.get("digits", 2)
        return f"{float(value):.{digits}f}"
    return str(value)


def build_argv(preset: dict, install: dict | None) -> list[str]:
    mode = preset.get("mode", "server")
    params = dict(defaults())
    params.update(preset.get("params") or {})
    argv: list[str] = []

    if mode == "server":
        for spec_id in ("host", "port"):
            item = spec(spec_id)
            if not item:
                continue
            value = params.get(spec_id)
            if value in (None, ""):
                continue
            argv += [item["flag"], _format(value, item)]

    model = preset.get("model", "")
    if model:
        argv += ["-m", model]
    mmproj = preset.get("mmproj", "")
    if mmproj:
        argv += ["--mmproj", mmproj]

    spec_type = str(params.get("spec_type") or "none")
    if spec_type in SPEC_TYPES:
        argv += ["--spec-type", spec_type]
        draft_model = str(params.get("spec_draft_model") or "").strip()
        if draft_model:
            argv += ["-md", draft_model]

    def applies(item: dict) -> bool:
        wanted = (item.get("when") or {}).get("spec_type")
        if not wanted:
            return True
        return spec_type in wanted

    for item in specs_for_mode(mode):
        if item["id"] in ("host", "port"):
            continue
        if not applies(item):
            continue
        value = params.get(item["id"], item.get("default"))
        kind = item.get("type")
        if kind == "switch":
            if value:
                argv.append(item["flag"])
            elif item.get("flag_off"):
                argv.append(item["flag_off"])
            continue
        if value is None or value == "":
            continue
        if item["id"] == "verbosity":
            try:
                if int(float(value)) < 1:
                    continue
            except (TypeError, ValueError):
                continue
        if kind == "tri" and str(value) == "":
            continue
        argv += [item["flag"], _format(value, item)]

    extra = (preset.get("extra_args") or "").strip()
    if extra:
        try:
            argv += shlex.split(extra)
        except ValueError:
            argv += extra.split()
    return argv


def env_for(preset: dict, install: dict) -> dict:
    env = installs.env_for(install)
    for key, value in (preset.get("env") or {}).items():
        if key:
            env[str(key)] = str(value)
    return env


def command_preview(preset: dict, install: dict | None) -> str:
    if not install:
        return "# 先选择一个版本（Install）"
    mode = preset.get("mode", "server")
    binary = installs.bin_path(install, mode)
    if not binary:
        return f"# 找不到可执行文件：{install.get('path')}"
    argv = [str(binary), *build_argv(preset, install)]
    masked = []
    hide = False
    for token in argv:
        if hide:
            masked.append("***")
            hide = False
            continue
        masked.append(token)
        if token == "--api-key":
            hide = True
    bindir = binary.parent
    env_prefix = f"LD_LIBRARY_PATH={shlex.quote(str(bindir))}"
    return "cd {dir} && {env} {cmd}".format(
        dir=shlex.quote(str(bindir)),
        env=env_prefix,
        cmd=shlex.join(["./" + binary.name, *masked[1:]]),
    )


def _flags_cache_path(install: dict, mode: str) -> Path:
    key = hashlib.sha1(f"{install.get('path')}|{install.get('version_line')}|{mode}".encode()).hexdigest()[
        :16
    ]
    return config.cache_dir() / "flags" / f"{key}.json"


def help_flags(install: dict, mode: str = "server") -> set[str]:
    cache_path = _flags_cache_path(install, mode)
    cached = config.load_json(cache_path, None)
    if isinstance(cached, list):
        return set(cached)
    binary = installs.bin_path(install, mode)
    if not binary:
        return set()
    env = installs.env_for(install)
    rc, out = capture([str(binary), "--help"], env=env, timeout=30)
    flags = set(re.findall(r"--[a-z0-9][a-z0-9-]+", out))
    config.atomic_write_json(cache_path, sorted(flags))
    return flags


def unknown_flags(preset: dict, install: dict) -> list[str]:
    argv = build_argv(preset, install)
    known = help_flags(install, preset.get("mode", "server"))
    if not known:
        return []
    unknown = []
    for token in argv:
        if token.startswith("--") and token not in known and token not in unknown:
            unknown.append(token)
    return unknown


def load_compat() -> list[dict]:
    raw = config.load_json(DATA_DIR / "compat.json", {}) or {}
    rules = raw.get("rules") if isinstance(raw, dict) else None
    return [rule for rule in (rules or []) if isinstance(rule, dict)]


def compat_rule_matches(rule: dict, preset: dict, install: dict | None = None) -> bool:
    backends = rule.get("backends")
    if backends and install and install.get("backend") not in backends:
        return False
    params = preset.get("params") or {}
    for key, expected in ((rule.get("when") or {}).get("params") or {}).items():
        if str(params.get(key)) != str(expected):
            return False
    return True


def compat_rules(preset: dict, install: dict | None = None) -> list[dict]:
    """Known-issue rules (data/compat.json) matching the current preset/environment."""
    return [rule for rule in load_compat() if compat_rule_matches(rule, preset, install)]


def compat_warnings(preset: dict, install: dict | None = None) -> list[str]:
    """Human readable warnings for known-problematic parameter combinations (non-blocking)."""
    warnings: list[str] = []
    for rule in compat_rules(preset, install):
        text = rule.get("detail") or rule.get("title") or ""
        if rule.get("docs"):
            text += f"（参见 {rule['docs']}）"
        if text:
            warnings.append(text)
    return warnings


def validate(preset: dict, install: dict | None) -> list[str]:
    problems: list[str] = []
    if not install:
        problems.append("没有选择版本（Install）")
    elif not installs.valid(install):
        problems.append("所选版本的二进制已丢失")
    model = preset.get("model", "")
    if not model:
        problems.append("没有选择模型")
    elif not Path(model).exists():
        problems.append(f"模型文件不存在：{model}")
    mmproj = preset.get("mmproj", "")
    if mmproj and not Path(mmproj).exists():
        problems.append(f"mmproj 文件不存在：{mmproj}")
    if preset.get("mode") == "server":
        params = preset.get("params") or {}
        port = params.get("port", 9931)
        try:
            port = int(port)
            if not 1 <= port <= 65535:
                problems.append("端口必须在 1-65535 之间")
        except (TypeError, ValueError):
            problems.append("端口不是数字")
    params = preset.get("params") or {}
    spec_type = str(params.get("spec_type") or "none")
    if spec_type not in ("none", *SPEC_TYPES):
        problems.append(f"未知的投机解码类型：{spec_type}")
    elif spec_type != "none":
        draft_model = str(params.get("spec_draft_model") or "").strip()
        if spec_type == "draft-dflash" and not draft_model:
            problems.append("DFlash / DFlash2 需要选择草稿模型（dflash-*.gguf）")
        if draft_model and not Path(draft_model).exists():
            problems.append(f"草稿模型不存在：{draft_model}")
    try:
        build_argv(preset, install)
    except Exception as exc:  # noqa: BLE001
        problems.append(f"参数无法解析：{exc}")
    return problems
