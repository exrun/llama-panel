"""macOS (Intel and Apple Silicon) platform adapter.

Best-effort: the Linux backend is the primary supported target for now.
Metal is the native GPU backend on macOS; llama.cpp builds with it by default.
"""

from __future__ import annotations

import json
import os
import platform as _pyplatform
import shutil
from pathlib import Path

from .base import PosixPlatform, first_line, is_dir_safe, run


class DarwinPlatform(PosixPlatform):
    key = "darwin"
    display_name = "macOS"

    # -- directories ---------------------------------------------------------
    def config_dir(self) -> Path:
        override = self._override("CONFIG")
        if override:
            return override
        return Path.home() / "Library" / "Application Support" / "llama-panel"

    def data_dir(self) -> Path:
        override = self._override("DATA")
        if override:
            return override
        return Path.home() / "Library" / "Application Support" / "llama-panel"

    def state_dir(self) -> Path:
        override = self._override("STATE")
        if override:
            return override
        return Path.home() / "Library" / "Logs" / "llama-panel"

    def cache_dir(self) -> Path:
        override = self._override("CACHE")
        if override:
            return override
        return Path.home() / "Library" / "Caches" / "llama-panel"

    # -- environment ---------------------------------------------------------
    def lib_env_var(self) -> str:
        return "DYLD_LIBRARY_PATH"

    def _xcode_path(self) -> str:
        rc, out = run(["xcode-select", "-p"], 5)
        return first_line(out) if rc == 0 else ""

    def tool_names(self) -> list[str]:
        names = super().tool_names()
        if not self._xcode_path():
            # Without Command Line Tools, /usr/bin/git and /usr/bin/clang are install prompts.
            shims = {"git", "make", "cc", "c++", "clang", "clang++"}
            names = [name for name in names if name not in shims]
        return names

    def tools(self) -> dict:
        self._prepend_env_path([self.managed_tools_dir() / "cmake" / "bin"])
        tools = super().tools()
        for name in ("git", "make", "cc", "c++", "clang", "clang++"):
            tools.setdefault(name, {"path": "", "version": "", "ok": False, "error": ""})
        xcode_path = self._xcode_path()
        tools["xcode"] = {
            "path": xcode_path,
            "version": "",
            "ok": bool(xcode_path) and is_dir_safe(xcode_path),
            "error": "" if xcode_path else "未安装 Xcode Command Line Tools",
        }
        return tools

    # -- hardware ------------------------------------------------------------
    def memory_total_mib(self) -> int:
        rc, out = run(["sysctl", "-n", "hw.memsize"], 5)
        if rc == 0 and out.strip().isdigit():
            return round(int(out.strip()) / (1024 * 1024))
        return 0

    def cpu(self) -> dict:
        model = ""
        for key in ("machdep.cpu.brand_string", "hw.model"):
            rc, out = run(["sysctl", "-n", key], 5)
            if rc == 0 and first_line(out):
                model = first_line(out)
                break
        if not model:
            model = _pyplatform.processor() or "Unknown CPU"
        mem_gib = round(self.memory_total_mib() / 1024)
        return {"model": model, "threads": os.cpu_count() or 1, "mem_gib": mem_gib}

    def gpus(self) -> list[dict]:
        rc, out = run(["system_profiler", "SPDisplaysDataType", "-json"], 15)
        gpus: list[dict] = []
        if rc == 0:
            try:
                data = json.loads(out)
            except ValueError:
                data = {}
            for item in data.get("SPDisplaysDataType", []) or []:
                name = str(item.get("sppci_model") or item.get("_name") or "").strip()
                if not name:
                    continue
                lowered = name.lower()
                if lowered.startswith("apple"):
                    vendor = "apple"
                elif "amd" in lowered or "radeon" in lowered:
                    vendor = "amd"
                elif "intel" in lowered:
                    vendor = "intel"
                else:
                    vendor = "unknown"
                vram_gib = 0
                raw_vram = str(item.get("spdisplays_vram") or item.get("spdisplays_vram_shared") or "")
                digits = "".join(ch for ch in raw_vram.split(" ")[0] if ch.isdigit())
                if digits:
                    # "8192 MB" / "8 GB"
                    unit = raw_vram.upper()
                    vram_gib = round(int(digits) / 1024) if "MB" in unit else int(digits)
                gpus.append(
                    {
                        "vendor": vendor,
                        "name": name,
                        "arch": "",
                        "vram_gib": vram_gib,
                        "unified": vendor == "apple",
                        "source": "system_profiler",
                    }
                )
        return gpus

    def cuda(self) -> dict:
        # Modern Macs have no NVIDIA CUDA toolchain; keep the generic probe.
        return super().cuda()

    def rocm(self) -> dict:
        from .base import empty_rocm

        return empty_rocm()

    def vulkan(self) -> dict:
        glslc = shutil.which("glslc") or ""
        prefixes = [Path("/opt/homebrew"), Path("/usr/local")]
        headers = any((prefix / "include" / "vulkan" / "vulkan.h").exists() for prefix in prefixes)
        loader = any(
            (prefix / "lib" / name).exists()
            for prefix in prefixes
            for name in ("libvulkan.dylib", "libvulkan.1.dylib")
        )
        glslc_ok = False
        glslc_error = ""
        if glslc:
            rc_g, out_g = run([glslc, "--version"], 8)
            lowered = out_g.lower()
            glslc_ok = rc_g == 0 and any(word in lowered for word in ("shaderc", "glslc", "glslang"))
            if not glslc_ok:
                glslc_error = first_line(out_g) or f"退出码 {rc_g}"
        return {
            "available": bool(glslc_ok and headers and loader),
            "detected": bool(glslc or headers or loader),
            "icds": [],
            "loader": loader,
            "headers": headers,
            "glslc": glslc,
            "glslc_ok": glslc_ok,
            "glslc_error": glslc_error,
        }
