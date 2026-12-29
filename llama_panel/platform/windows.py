"""Windows 10/11 platform adapter.

Best-effort: the Linux backend is the primary supported target for now, but the
paths, process handling and hardware probes below keep the service layer portable.
"""

from __future__ import annotations

import ctypes
import os
import shutil
import signal
import subprocess
from pathlib import Path

from .base import Platform, first_line, run


def _powershell(command: str, timeout: float = 10) -> tuple[int, str]:
    return run(["powershell", "-NoProfile", "-Command", command], timeout)


class WindowsPlatform(Platform):
    key = "windows"
    display_name = "Windows"
    has_posix_signals = False

    def exe_suffix(self) -> str:
        return ".exe"

    def lib_env_var(self) -> str:
        return "PATH"

    # -- directories ---------------------------------------------------------
    def config_dir(self) -> Path:
        base = self._override("CONFIG") or Path(os.environ.get("APPDATA") or Path.home() / "AppData/Roaming")
        return base / "llama-panel"

    def data_dir(self) -> Path:
        base = self._override("DATA") or Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local")
        return base / "llama-panel"

    def state_dir(self) -> Path:
        base = self._override("STATE") or Path(
            os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local"
        )
        return base / "llama-panel" / "state"

    def cache_dir(self) -> Path:
        base = self._override("CACHE") or Path(
            os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local"
        )
        return base / "llama-panel" / "cache"

    # -- processes -----------------------------------------------------------
    def popen_kwargs(self) -> dict:
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        return {"creationflags": flags} if flags else {}

    def signal_process(self, proc, sig: str) -> None:
        if proc.poll() is not None:
            return
        if sig == "kill":
            try:
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    capture_output=True,
                    timeout=10,
                )
                return
            except (OSError, subprocess.TimeoutExpired):
                pass
        if sig == "int":
            ctrl_break = getattr(signal, "CTRL_BREAK_EVENT", None)
            if ctrl_break is not None:
                try:
                    os.kill(proc.pid, ctrl_break)
                    return
                except OSError:
                    pass
        try:
            proc.terminate()
        except OSError:
            pass

    def git_env(self) -> dict:
        env = super().git_env()
        env["GCM_INTERACTIVE"] = "never"
        return env

    # -- hardware ------------------------------------------------------------
    def memory_total_mib(self) -> int:
        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        try:
            status = MEMORYSTATUSEX()
            status.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
            return round(status.ullTotalPhys / (1024 * 1024))
        except (AttributeError, OSError, ValueError):
            return 0

    def cpu(self) -> dict:
        model = ""
        rc, out = _powershell("(Get-CimInstance Win32_Processor | Select-Object -First 1).Name")
        if rc == 0 and out.strip():
            model = first_line(out)
        if not model:
            rc, out = run(["wmic", "cpu", "get", "name"], 8)
            lines = [line.strip() for line in out.splitlines() if line.strip() and "Name" not in line]
            if rc == 0 and lines:
                model = lines[0]
        if not model:
            model = os.environ.get("PROCESSOR_IDENTIFIER", "Unknown CPU")
        return {
            "model": model,
            "threads": os.cpu_count() or 1,
            "mem_gib": round(self.memory_total_mib() / 1024),
        }

    def _video_controllers(self) -> list[dict]:
        gpus: list[dict] = []
        rc, out = _powershell(
            'Get-CimInstance Win32_VideoController | ForEach-Object { "$($_.Name)|$($_.AdapterRAM)" }'
        )
        if rc != 0:
            return gpus
        for line in out.splitlines():
            if "|" not in line:
                continue
            name, _ram = line.split("|", 1)
            name = name.strip()
            if not name:
                continue
            lowered = name.lower()
            if "nvidia" in lowered:
                vendor = "nvidia"
            elif "amd" in lowered or "radeon" in lowered:
                vendor = "amd"
            elif "intel" in lowered:
                vendor = "intel"
            else:
                vendor = "unknown"
            gpus.append({"vendor": vendor, "name": name, "arch": "", "vram_gib": 0, "source": "cim"})
        return gpus

    def gpus(self) -> list[dict]:
        nvidia = self.nvidia_gpus()
        gpus = list(nvidia)
        covered = {gpu["name"].lower() for gpu in nvidia}
        for gpu in self._video_controllers():
            lowered = gpu["name"].lower()
            if any(known and (known in lowered or lowered in known) for known in covered):
                continue
            gpus.append(gpu)
        return gpus

    def vulkan(self) -> dict:
        glslc = shutil.which("glslc") or ""
        sdk = os.environ.get("VULKAN_SDK", "")
        loader = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "vulkan-1.dll"
        headers = False
        if sdk and Path(sdk, "Include", "vulkan", "vulkan.h").exists():
            headers = True
        return {
            "available": bool(glslc and loader.exists() and headers),
            "icds": [],
            "loader": loader.exists(),
            "headers": headers,
            "glslc": glslc,
        }
