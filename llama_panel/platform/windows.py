"""Windows 10/11 platform adapter.

Best-effort: the Linux backend is the primary supported target for now, but the
paths, process handling and hardware probes below keep the service layer portable.
"""

from __future__ import annotations

import ctypes
import os
import re
import shutil
import signal
import subprocess
import threading
from pathlib import Path

from .base import Platform, _list_dir_safe, first_line, is_dir_safe, is_file_safe, run

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_CREATE_NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)

VS_REQUIREMENT = "Microsoft.VisualStudio.Component.VC.Tools.x86.x64"

# Visual Studio installationVersion major -> CMake generator name.
VS_GENERATORS = {
    18: "Visual Studio 18 2026",
    17: "Visual Studio 17 2022",
    16: "Visual Studio 16 2019",
    15: "Visual Studio 15 2017",
}


def visual_studio_generators(versions: list[str]) -> list[str]:
    """Map vswhere installationVersion values to CMake generators, newest first."""
    found: dict[int, str] = {}
    for version in versions:
        match = re.match(r"\s*(\d+)", str(version or ""))
        if not match:
            continue
        major = int(match.group(1))
        generator = VS_GENERATORS.get(major)
        if generator:
            found.setdefault(major, generator)
    return [found[major] for major in sorted(found, reverse=True)]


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

    # -- tools / environment -------------------------------------------------
    def _registry_path_entries(self) -> list[str]:
        if os.name != "nt":
            return []
        try:
            import winreg
        except ImportError:
            return []
        entries: list[str] = []
        locations = (
            (
                winreg.HKEY_LOCAL_MACHINE,
                r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment",
            ),
            (winreg.HKEY_CURRENT_USER, "Environment"),
        )
        for root, subkey in locations:
            try:
                with winreg.OpenKey(root, subkey) as key:
                    value, _kind = winreg.QueryValueEx(key, "Path")
            except OSError:
                continue
            expanded = os.path.expandvars(str(value))
            entries.extend(part.strip() for part in expanded.split(";") if part.strip())
        return entries

    def _refresh_environment_path(self) -> None:
        """Pick up PATH changes made after this process started (e.g. winget install cmake).

        A GUI app keeps the PATH it was launched with. Installing a tool with winget updates the
        registry, so merge registry PATH entries plus well-known install locations into our PATH.
        """
        local = self._local_appdata()
        program_files = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        program_files_x86 = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
        managed = self.managed_tools_dir()
        extra = [
            managed / "cmake" / "bin",
            managed / "git" / "cmd",
            managed / "git" / "bin",
            managed / "ninja",
            local / "Microsoft" / "WindowsApps",
            program_files / "CMake" / "bin",
            program_files_x86 / "CMake" / "bin",
            local / "Programs" / "CMake" / "bin",
            program_files / "Git" / "cmd",
            program_files / "Git" / "bin",
            program_files_x86 / "Git" / "cmd",
            local / "Programs" / "Git" / "cmd",
        ]
        cuda_root = program_files / "NVIDIA GPU Computing Toolkit" / "CUDA"
        if is_dir_safe(cuda_root):
            for child in sorted(_list_dir_safe(cuda_root), reverse=True):
                if child.name.startswith("v"):
                    extra.append(child / "bin")
        for vulkan_root in self._vulkan_sdk_roots():
            if is_dir_safe(vulkan_root):
                for child in sorted(_list_dir_safe(vulkan_root), reverse=True):
                    extra.append(child / "Bin")
        current = os.environ.get("PATH", "")
        parts = [str(p) for p in extra if is_dir_safe(p)]
        parts.extend(self._registry_path_entries())
        parts.extend(current.split(os.pathsep))
        merged: list[str] = []
        seen: set[str] = set()
        for part in parts:
            if not part:
                continue
            key = os.path.normcase(part.rstrip("\\/"))
            if key in seen:
                continue
            seen.add(key)
            merged.append(part)
        if merged:
            os.environ["PATH"] = os.pathsep.join(merged)

    def _find_vswhere(self) -> str:
        roots = [
            Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")),
            Path(os.environ.get("ProgramFiles", r"C:\Program Files")),
        ]
        for root in roots:
            candidate = root / "Microsoft Visual Studio" / "Installer" / "vswhere.exe"
            if is_file_safe(candidate):
                return str(candidate)
        return ""

    def _probe_msvc(self, vswhere: str) -> dict:
        info = {"path": "", "version": "", "install_path": "", "generator": "", "generators": []}
        if not vswhere:
            return info
        base_args = [vswhere, "-products", "*", "-requires", VS_REQUIREMENT]
        rc, out = run([*base_args, "-latest", "-property", "installationPath"], 20)
        install_path = first_line(out) if rc == 0 else ""
        if not install_path or not is_dir_safe(install_path):
            return info
        try:
            candidates = sorted(Path(install_path).glob("VC/Tools/MSVC/*/bin/Hostx64/x64/cl.exe"))
        except OSError:
            candidates = []
        info["install_path"] = install_path
        if candidates:
            cl = candidates[-1]
            info["path"] = str(cl)
            info["version"] = cl.parents[3].name
        else:
            info["path"] = install_path
        # CMake's "Visual Studio 17 2022" generator only accepts VS 17 instances that have the
        # C++ toolset; machines with only VS 18 Build Tools (2026) need the matching generator.
        rc_ver, out_ver = run([*base_args, "-all", "-property", "installationVersion"], 20)
        if rc_ver == 0:
            generators = visual_studio_generators(out_ver.splitlines())
            info["generators"] = generators
            if generators:
                info["generator"] = generators[0]
        return info

    def tools(self) -> dict:
        self._refresh_environment_path()
        tools = super().tools()
        vswhere = self._find_vswhere()
        tools["vswhere"] = {"path": vswhere, "version": ""}
        tools["msvc"] = self._probe_msvc(vswhere)
        return tools

    def cuda(self) -> dict:
        self._refresh_environment_path()
        nvcc = shutil.which("nvcc") or ""
        candidates: list[str] = []
        for env_name in ("CUDA_PATH", "CUDA_HOME"):
            root = os.environ.get(env_name)
            if root:
                candidates.append(str(Path(root) / "bin" / "nvcc.exe"))
        for name, value in os.environ.items():
            if name.startswith("CUDA_PATH_V") and value:
                candidates.append(str(Path(value) / "bin" / "nvcc.exe"))
        program_files = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        cuda_root = program_files / "NVIDIA GPU Computing Toolkit" / "CUDA"
        if is_dir_safe(cuda_root):
            for child in sorted(_list_dir_safe(cuda_root), reverse=True):
                if child.name.startswith("v"):
                    candidates.append(str(child / "bin" / "nvcc.exe"))
        if not nvcc:
            nvcc = next((candidate for candidate in candidates if is_file_safe(candidate)), "")
        arch = ""
        for gpu in self.nvidia_gpus():
            if gpu.get("arch"):
                arch = gpu["arch"]
                break
        if not nvcc:
            return {"installed": False, "nvcc": "", "version": "", "arch": arch}
        root = Path(nvcc).parent.parent
        self._prepend_env_path([Path(nvcc).parent])
        if not os.environ.get("CUDA_PATH") or not is_dir_safe(os.environ["CUDA_PATH"]):
            os.environ["CUDA_PATH"] = str(root)
        # MSBuild's CUDA build customizations (used by the Visual Studio generator) locate the
        # toolkit through the versioned variable (e.g. CUDA_PATH_V13_5), not CUDA_PATH. A GUI app
        # started before CUDA was installed lacks it, so provide it from the detected root.
        version_part = re.sub(r"^[vV]", "", root.name)
        if version_part[:1].isdigit():
            versioned = "CUDA_PATH_V" + version_part.replace(".", "_")
            if not os.environ.get(versioned) or not is_dir_safe(os.environ[versioned]):
                os.environ[versioned] = str(root)
        rc, out = run([nvcc, "--version"], 10)
        version = ""
        if rc == 0:
            match = re.search(r"release (\d+\.\d+)", out)
            if match:
                version = match.group(1)
        return {
            "installed": True,
            "nvcc": nvcc,
            "version": version,
            "arch": arch,
            "path": str(root),
        }

    def _vulkan_sdk_roots(self) -> list[Path]:
        """LunarG's default install root is C:\\VulkanSDK\\<version> (not Program Files)."""
        roots: list[Path] = []
        drive = os.environ.get("SystemDrive") or "C:"
        roots.append(Path(f"{drive}\\") / "VulkanSDK")
        for env_name in ("ProgramFiles", "ProgramFiles(x86)"):
            value = os.environ.get(env_name)
            if value:
                roots.append(Path(value) / "VulkanSDK")
        return roots

    def vulkan(self) -> dict:
        self._refresh_environment_path()
        sdk_dir: Path | None = None
        env_sdk = os.environ.get("VULKAN_SDK", "")
        if env_sdk and is_dir_safe(env_sdk):
            sdk_dir = Path(env_sdk)
        if sdk_dir is None:
            for vulkan_root in self._vulkan_sdk_roots():
                if not is_dir_safe(vulkan_root):
                    continue
                for child in sorted(_list_dir_safe(vulkan_root), reverse=True):
                    if is_file_safe(child / "Include" / "vulkan" / "vulkan.h") or is_file_safe(
                        child / "Bin" / "glslc.exe"
                    ):
                        sdk_dir = child
                        break
                if sdk_dir is not None:
                    break
        if sdk_dir is not None:
            os.environ["VULKAN_SDK"] = str(sdk_dir)
            self._prepend_env_path([sdk_dir / "Bin"])
        glslc = ""
        if sdk_dir is not None:
            candidate = sdk_dir / "Bin" / "glslc.exe"
            if is_file_safe(candidate):
                glslc = str(candidate)
        if not glslc:
            glslc = shutil.which("glslc") or ""
        loader = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "vulkan-1.dll"
        loader_ok = is_file_safe(loader)
        headers = bool(sdk_dir is not None and is_file_safe(sdk_dir / "Include" / "vulkan" / "vulkan.h"))
        return {
            "available": bool(glslc and loader_ok and headers),
            "icds": [],
            "loader": loader_ok,
            "headers": headers,
            "glslc": glslc,
            "sdk": str(sdk_dir) if sdk_dir is not None else "",
        }
