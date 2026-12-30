"""Hardware and toolchain detection (delegates to the platform adapter)."""

from __future__ import annotations

import shutil
import time
from pathlib import Path

from ..platform import current as current_platform
from ..platform.base import run  # noqa: F401  (re-exported for callers/tests)

_CACHE: dict = {"at": 0.0, "info": None}
CACHE_TTL = 120.0


def detect(force: bool = False) -> dict:
    now = time.monotonic()
    if not force and _CACHE["info"] and now - _CACHE["at"] < CACHE_TTL:
        return _CACHE["info"]
    adapter = current_platform()
    info = {
        "platform": adapter.key,
        "cpu": adapter.cpu(),
        "gpus": adapter.gpus(),
        "rocm": adapter.rocm(),
        "cuda": adapter.cuda(),
        "vulkan": adapter.vulkan(),
        "tools": adapter.tools(),
        "disk_free_gib": round(shutil.disk_usage(Path.home()).free / 1024**3, 1),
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
    lines.append(f"磁盘可用：{info.get('disk_free_gib', '?')} GiB")
    return lines
