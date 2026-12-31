"""Hardware and toolchain detection (delegates to the platform adapter)."""

from __future__ import annotations

import os
import shutil
import time
from pathlib import Path

from ..platform import current as current_platform
from ..platform.base import run  # noqa: F401  (re-exported for callers/tests)

_CACHE: dict = {"at": 0.0, "info": None}
CACHE_TTL = 120.0


def disk_free_for(path) -> float:
    """Free space in GiB for the volume containing ``path`` (0.0 when unavailable)."""
    try:
        return round(shutil.disk_usage(Path(path)).free / 1024**3, 1)
    except (OSError, ValueError, TypeError):
        return 0.0


def _system_root() -> Path:
    if os.name == "nt":
        drive = os.environ.get("SystemDrive") or "C:"
        return Path(drive.rstrip("\\/") + "\\")
    return Path("/")


def disk_paths() -> list[dict]:
    """Free-space entries for the locations the panel cares about (home, system root, cwd)."""
    home = Path.home()
    try:
        cwd = Path.cwd()
    except OSError:
        cwd = home
    entries: list[dict] = []
    seen: set[str] = set()
    for kind, path in (("home", home), ("system", _system_root()), ("cwd", cwd)):
        try:
            text = str(path)
        except OSError:
            continue
        key = os.path.normcase(text.rstrip("\\/") or text)
        if key in seen:
            continue
        seen.add(key)
        entries.append({"kind": kind, "path": text, "free_gib": disk_free_for(path)})
    return entries


def disk_info() -> dict:
    """Structured disk information: ``home`` summary plus per-location ``paths``."""
    paths = disk_paths()
    home = next(
        (item for item in paths if item["kind"] == "home"),
        {"path": str(Path.home()), "free_gib": 0.0},
    )
    return {
        "home": {"path": home["path"], "free_gib": home["free_gib"]},
        "paths": paths,
    }


def detect(force: bool = False) -> dict:
    now = time.monotonic()
    if not force and _CACHE["info"] and now - _CACHE["at"] < CACHE_TTL:
        return _CACHE["info"]
    adapter = current_platform()
    disk = disk_info()
    info = {
        "platform": adapter.key,
        "cpu": adapter.cpu(),
        "gpus": adapter.gpus(),
        "rocm": adapter.rocm(),
        "cuda": adapter.cuda(),
        "vulkan": adapter.vulkan(),
        "tools": adapter.tools(),
        "disk_free_gib": disk["home"]["free_gib"],
        "disk_paths": disk["paths"],
        "disk": disk,
        "detected_at": time.time(),
    }
    _CACHE["info"] = info
    _CACHE["at"] = now
    return info


def refresh_tools(info: dict | None = None) -> dict:
    """Re-probe only tools/CUDA/Vulkan/ROCm (cheap) and update the cached info in place.

    Used after installing a toolchain or when a build is requested, so tools installed outside the
    panel (e.g. `winget install cmake`) are picked up without restarting the app.
    """
    adapter = current_platform()
    target = info if info is not None else _CACHE["info"]
    fresh = {
        "tools": adapter.tools(),
        "cuda": adapter.cuda(),
        "vulkan": adapter.vulkan(),
    }
    if adapter.key != "darwin":
        fresh["rocm"] = adapter.rocm()
    if target is None:
        return detect(force=True)
    target.update(fresh)
    target["platform"] = target.get("platform") or adapter.key
    _CACHE["info"] = target
    _CACHE["at"] = time.monotonic()
    return target


def amd_arch(info: dict | None = None) -> str:
    info = info or detect()
    for gpu in info["gpus"]:
        if gpu.get("vendor") == "amd" and gpu.get("arch", "").startswith("gfx"):
            return gpu["arch"]
    return ""


def summary_lines(info: dict | None = None) -> list[str]:
    info = info or detect()
    cpu = info.get("cpu") or {}
    gpus = info.get("gpus") or []
    lines = [
        f"CPU：{cpu.get('model', '未知')}（{cpu.get('threads', '?')} 线程）",
        f"内存：{cpu.get('mem_gib', '?')} GiB",
    ]
    if gpus:
        for gpu in gpus:
            arch = f"，{gpu['arch']}" if gpu.get("arch") else ""
            if gpu.get("unified"):
                vram = "，统一内存"
            elif gpu.get("vram_gib"):
                vram = f"，{gpu['vram_gib']} GiB"
            else:
                vram = ""
            lines.append(f"显卡：{gpu.get('name', '')}（{gpu.get('vendor', '')}{arch}{vram}）")
    else:
        lines.append("显卡：未检测到")

    if info.get("platform") == "darwin":
        lines.append("Metal：可用（macOS 默认后端）" if gpus else "Metal：未检测到 GPU")
    else:
        rocm = info.get("rocm") or {}
        if rocm.get("installed"):
            lines.append(
                f"ROCm：{rocm.get('version') or '已安装'}"
                + (f"（{rocm.get('path')}）" if rocm.get("path") else "")
            )
        elif rocm.get("detected"):
            lines.append(f"ROCm：已发现但不完整或不可用（{rocm.get('error') or '验证未通过'}）")
        else:
            lines.append("ROCm：未安装")
        cuda = info.get("cuda") or {}
        if cuda.get("installed"):
            lines.append(f"CUDA：{cuda.get('version') or '已安装'}")
        vulkan = info.get("vulkan") or {}
        lines.append(
            "Vulkan："
            + ("可用" if vulkan.get("available") else "不可用")
            + ("" if vulkan.get("glslc") else "（缺 glslc）")
            + ("" if vulkan.get("headers") else "（缺 vulkan 头文件）")
        )
    disk_entries = info.get("disk_paths") or (info.get("disk") or {}).get("paths") or []
    if disk_entries:
        labels = {"home": "用户目录", "system": "系统盘", "cwd": "当前目录"}
        for item in disk_entries:
            kind = str(item.get("kind") or "")
            label = labels.get(kind, kind or "路径")
            path = item.get("path") or ""
            suffix = f" {path}" if path else ""
            lines.append(f"磁盘可用（{label}{suffix}）：{item.get('free_gib', '?')} GiB")
    else:
        lines.append(f"磁盘可用：{info.get('disk_free_gib', '?')} GiB")
    return lines
