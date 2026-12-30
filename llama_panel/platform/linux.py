"""Linux (X11 / Wayland, XDG directories) platform adapter."""

from __future__ import annotations

import glob
import re
import shutil
from pathlib import Path

from .base import PosixPlatform, is_file_safe, run


class LinuxPlatform(PosixPlatform):
    key = "linux"
    display_name = "Linux"

    # -- directories ---------------------------------------------------------
    def config_dir(self) -> Path:
        return self._override("CONFIG") or self._xdg("XDG_CONFIG_HOME", ".config") / "llama-panel"

    def data_dir(self) -> Path:
        return self._override("DATA") or self._xdg("XDG_DATA_HOME", ".local/share") / "llama-panel"

    def state_dir(self) -> Path:
        return self._override("STATE") or self._xdg("XDG_STATE_HOME", ".local/state") / "llama-panel"

    def cache_dir(self) -> Path:
        return self._override("CACHE") or self._xdg("XDG_CACHE_HOME", ".cache") / "llama-panel"

    # -- hardware ------------------------------------------------------------
    def memory_total_mib(self) -> int:
        try:
            with open("/proc/meminfo", encoding="utf-8") as handle:
                for line in handle:
                    if line.startswith("MemTotal:"):
                        return round(int(line.split()[1]) / 1024)
        except (OSError, ValueError):
            pass
        return 0

    def cpu(self) -> dict:
        model = ""
        try:
            with open("/proc/cpuinfo", encoding="utf-8") as handle:
                for line in handle:
                    if line.startswith("model name"):
                        model = line.split(":", 1)[1].strip()
                        break
        except OSError:
            pass
        mem_gib = round(self.memory_total_mib() / 1024)
        return {
            "model": model or "Unknown CPU",
            "threads": __import__("os").cpu_count() or 1,
            "mem_gib": mem_gib,
        }

    def gpu_total_mib(self) -> int:
        total = 0
        for path in glob.glob("/sys/class/drm/card*/device/mem_info_vram_total"):
            try:
                with open(path, encoding="utf-8") as handle:
                    total += round(int(handle.read().strip()) / (1024 * 1024))
            except (OSError, ValueError):
                continue
        return total

    def _amd_gfx(self) -> list[dict]:
        rc, out = run(["rocminfo"], 15)
        if rc != 0:
            return []
        gpus: list[dict] = []
        block: dict = {}

        def flush() -> None:
            if block.get("arch") and block.get("device") == "GPU":
                gpus.append(
                    {
                        "vendor": "amd",
                        "name": block.get("name") or "AMD GPU",
                        "arch": block["arch"],
                        "vram_gib": round(self.gpu_total_mib() / 1024),
                        "source": "rocminfo",
                    }
                )
            block.clear()

        for line in out.splitlines():
            if re.match(r"\s*\*+\s*$", line) or re.match(r"\s*Agent \d+", line):
                flush()
                continue
            match = re.match(r"\s*Marketing Name:\s*(.+?)\s*$", line)
            if match:
                block["name"] = match.group(1)
                continue
            match = re.match(r"\s*Name:\s*(gfx[0-9a-f]+)\s*$", line)
            if match:
                block["arch"] = match.group(1)
                continue
            match = re.match(r"\s*Device Type:\s*(\S+)\s*$", line)
            if match:
                block["device"] = match.group(1)
        flush()
        return gpus

    def _lspci_gpus(self) -> list[dict]:
        rc, out = run(["lspci"], 10)
        if rc != 0:
            return []
        gpus = []
        for line in out.splitlines():
            if not re.search(r"(VGA compatible controller|3D controller|Display controller)", line):
                continue
            if re.search(r"AMD|ATI", line, re.I):
                vendor = "amd"
            elif re.search(r"NVIDIA", line, re.I):
                vendor = "nvidia"
            elif re.search(r"Intel", line, re.I):
                vendor = "intel"
            else:
                vendor = "unknown"
            name = line.split(": ", 1)[-1]
            gpus.append(
                {
                    "vendor": vendor,
                    "name": name,
                    "arch": "",
                    "vram_gib": round(self.gpu_total_mib() / 1024) if vendor == "amd" else 0,
                    "source": "lspci",
                }
            )
        return gpus

    def gpus(self) -> list[dict]:
        amd = self._amd_gfx()
        nvidia = self.nvidia_gpus()
        gpus = amd + nvidia
        covered = {gpu["vendor"] for gpu in gpus if gpu.get("arch") or gpu.get("source") == "nvidia-smi"}
        seen = {(g["vendor"], g["name"]) for g in gpus}
        for fallback in self._lspci_gpus():
            if fallback["vendor"] in covered:
                continue
            if (fallback["vendor"], fallback["name"]) in seen:
                continue
            gpus.append(fallback)
            seen.add((fallback["vendor"], fallback["name"]))
        return gpus

    def rocm(self) -> dict:
        info = super().rocm()
        info["kfd"] = Path("/dev/kfd").exists()
        return info

    def tools(self) -> dict:
        self._prepend_env_path([self.managed_tools_dir() / "cmake" / "bin"])
        return super().tools()

    def vulkan(self) -> dict:
        icds = sorted(glob.glob("/usr/share/vulkan/icd.d/*.json"))
        loader = glob.glob("/usr/lib/x86_64-linux-gnu/libvulkan.so*") + glob.glob("/usr/lib/libvulkan.so*")
        glslc = shutil.which("glslc") or ""
        if not glslc:
            for candidate in ("/usr/bin/glslc", "/usr/local/bin/glslc"):
                if is_file_safe(candidate):
                    glslc = candidate
                    break
        headers = Path("/usr/include/vulkan/vulkan.h").exists()
        return {
            "available": bool(icds and loader and glslc and headers),
            "icds": [Path(p).stem for p in icds],
            "loader": bool(loader),
            "headers": headers,
            "glslc": glslc,
        }
