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
import threading
from pathlib import Path

from .base import Platform, first_line, run

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_CREATE_NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)


def _powershell(command: str, timeout: float = 10) -> tuple[int, str]:
    return run(["powershell", "-NoProfile", "-Command", command], timeout)


class WindowsPlatform(Platform):
    key = "windows"
    display_name = "Windows"
    has_posix_signals = False

    def __init__(self):
        super().__init__()
        self._job_handle = None
        self._job_lock = threading.Lock()

    def exe_suffix(self) -> str:
        return ".exe"

    def lib_env_var(self) -> str:
        return "PATH"

    # -- directories ---------------------------------------------------------
    def _local_appdata(self) -> Path:
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local")

    def config_dir(self) -> Path:
        override = self._override("CONFIG")
        if override:
            return override
        return Path(os.environ.get("APPDATA") or Path.home() / "AppData/Roaming") / "llama-panel"

    def data_dir(self) -> Path:
        override = self._override("DATA")
        if override:
            return override
        return self._local_appdata() / "llama-panel"

    def state_dir(self) -> Path:
        override = self._override("STATE")
        if override:
            return override
        return self._local_appdata() / "llama-panel" / "state"

    def cache_dir(self) -> Path:
        override = self._override("CACHE")
        if override:
            return override
        return self._local_appdata() / "llama-panel" / "cache"

    # -- processes -----------------------------------------------------------
    def popen_kwargs(self) -> dict:
        flags = _CREATE_NO_WINDOW | _CREATE_NEW_PROCESS_GROUP
        return {"creationflags": flags} if flags else {}

    def run_kwargs(self) -> dict:
        return {"creationflags": _CREATE_NO_WINDOW} if _CREATE_NO_WINDOW else {}

    def adopt_process(self, proc) -> None:
        """Put the child into a Job Object so it dies if the panel process dies."""
        if os.name != "nt":
            return
        try:
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateJobObjectW.restype = wintypes.HANDLE
            kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
            kernel32.SetInformationJobObject.argtypes = [
                wintypes.HANDLE,
                ctypes.c_int,
                wintypes.LPVOID,
                wintypes.DWORD,
            ]
            kernel32.SetInformationJobObject.restype = wintypes.BOOL
            kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
            kernel32.AssignProcessToJobObject.restype = wintypes.BOOL

            class _IoCounters(ctypes.Structure):
                _fields_ = [
                    (name, ctypes.c_ulonglong)
                    for name in (
                        "ReadOperationCount",
                        "WriteOperationCount",
                        "OtherOperationCount",
                        "ReadTransferCount",
                        "WriteTransferCount",
                        "OtherTransferCount",
                    )
                ]

            class _BasicLimits(ctypes.Structure):
                _fields_ = [
                    ("PerProcessUserTimeLimit", ctypes.c_longlong),
                    ("PerJobUserTimeLimit", ctypes.c_longlong),
                    ("LimitFlags", wintypes.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD),
                ]

            class _ExtendedLimits(ctypes.Structure):
                _fields_ = [
                    ("BasicLimitInformation", _BasicLimits),
                    ("IoInfo", _IoCounters),
                    ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t),
                ]

            with self._job_lock:
                if self._job_handle is None:
                    job = kernel32.CreateJobObjectW(None, None)
                    if not job:
                        return
                    info = _ExtendedLimits()
                    info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                    kernel32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))
                    self._job_handle = job
                handle = getattr(proc, "_handle", None)
                if handle is None:
                    return
                kernel32.AssignProcessToJobObject(self._job_handle, wintypes.HANDLE(int(handle)))
        except Exception:  # noqa: BLE001 - best effort only; never break spawning
            pass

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

    def tools(self) -> dict:
        tools = super().tools()
        roots = [
            Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")),
            Path(os.environ.get("ProgramFiles", r"C:\Program Files")),
        ]
        vswhere = ""
        for root in roots:
            candidate = root / "Microsoft Visual Studio" / "Installer" / "vswhere.exe"
            if candidate.is_file():
                vswhere = str(candidate)
                break
        tools["vswhere"] = {"path": vswhere, "version": ""}
        return tools
