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


def amd_arch(info: dict | None = None) -> str:
    info = info or detect()
    for gpu in info["gpus"]:
        if gpu.get("vendor") == "amd" and gpu.get("arch", "").startswith("gfx"):
            return gpu["arch"]
    return ""


def summary_lines(info: dict | None = None) -> list[str]:
    info = info or detect()
    cpu = info["cpu"]
    lines = [
        f"CPU：{cpu['model']}（{cpu['threads']} 线程）",
        f"内存：{cpu['mem_gib']} GiB",
    ]
    if info["gpus"]:
        for gpu in info["gpus"]:
            arch = f"，{gpu['arch']}" if gpu.get("arch") else ""
            if gpu.get("unified"):
                vram = "，统一内存"
            elif gpu.get("vram_gib"):
                vram = f"，{gpu['vram_gib']} GiB"
            else:
                vram = ""
            lines.append(f"显卡：{gpu['name']}（{gpu['vendor']}{arch}{vram}）")
    else:
        lines.append("显卡：未检测到")

    if info.get("platform") == "darwin":
        lines.append("Metal：可用（macOS 默认后端）" if info["gpus"] else "Metal：未检测到 GPU")
    else:
        rocm = info["rocm"]
        lines.append(f"ROCm：{rocm['version'] or '未安装'}" + (f"（{rocm['path']}）" if rocm["path"] else ""))
        cuda = info.get("cuda") or {}
        if cuda.get("installed"):
            lines.append(f"CUDA：{cuda.get('version') or '已安装'}")
        vulkan = info["vulkan"]
        lines.append(
            "Vulkan："
            + ("可用" if vulkan["available"] else "不可用")
            + ("" if vulkan["glslc"] else "（缺 glslc）")
            + ("" if vulkan["headers"] else "（缺 vulkan 头文件）")
        )
    lines.append(f"磁盘可用：{info['disk_free_gib']} GiB")
    return lines
