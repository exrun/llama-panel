"""Windows 10/11 platform adapter.

Best-effort: the Linux backend is the primary supported target for now, but the
paths, process handling and hardware probes below keep the service layer portable.
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import signal
import subprocess
import threading
from pathlib import Path

from .base import (
    Platform,
    _list_dir_safe,
    first_line,
    is_dir_safe,
    is_file_safe,
    is_store_stub_path,
    run,
    version_numbers,
)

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


def msvc_version_from_output(output: str) -> str:
    """Extract the MSVC compiler version from ``cl.exe`` output.

    ``cl.exe`` without arguments prints the banner to stderr ("Microsoft (R) C/C++ Optimizing
    Compiler Version 19.44.35207 for x64") and the usage text to stdout, and its exit code
    differs between toolset versions (often non-zero because no source file was given). Only the
    banner/version matters, not the exit code or the localized usage text.
    """
    text = output or ""
    match = re.search(r"Version\s+(\d+\.\d+\.\d+)", text, re.I)
    if match:
        return match.group(1)
    # Localized banners still contain the numeric compiler version (e.g. 19.44.35207).
    match = re.search(r"\b(\d{2}\.\d{2}\.\d{4,5})\b", text)
    return match.group(1) if match else ""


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


def _registry_sdk_roots() -> list[str]:
    """Windows 10/11 SDK roots recorded by the SDK installer (KitsRoot10/InstallationFolder)."""
    if os.name != "nt":
        return []
    try:
        import winreg
    except ImportError:
        return []
    locations = (
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Microsoft SDKs\Windows\v10.0"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Microsoft SDKs\Windows\v10.0"),
        (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Microsoft SDKs\Windows\v10.0"),
    )
    roots: list[str] = []
    for hive, subkey in locations:
        for value_name in ("KitsRoot10", "InstallationFolder"):
            try:
                with winreg.OpenKey(hive, subkey) as key:
                    value, _kind = winreg.QueryValueEx(key, value_name)
            except OSError:
                continue
            text = os.path.expandvars(str(value or "")).strip()
            if text:
                roots.append(text)
    return roots


def windows_sdk_roots() -> list[Path]:
    """Candidate Windows SDK roots in priority order (env, registry, Program Files)."""
    roots: list[Path] = []
    seen: set[str] = set()

    def add(value) -> None:
        if not value:
            return
        path = Path(os.path.expandvars(str(value)))
        key = os.path.normcase(str(path).rstrip("\\/"))
        if key in seen:
            return
        seen.add(key)
        roots.append(path)

    for env_name in ("WindowsSdkDir", "WindowsSdkDir_10", "WindowsKitsDir", "KitsRoot10"):
        add(os.environ.get(env_name))
    for env_name in ("ProgramFiles(x86)", "ProgramFiles"):
        base = os.environ.get(env_name)
        if base:
            add(Path(base) / "Windows Kits" / "10")
    for value in _registry_sdk_roots():
        add(value)
    return roots


def probe_windows_sdk(roots: list[Path] | None = None, arch: str = "x64") -> dict:
    """Probe a Windows 10/11 SDK for headers, import libraries and mt.exe/rc.exe.

    Layout checked under a kit root (e.g. ``C:\\Program Files (x86)\\Windows Kits\\10``):
    ``Include/<ver>/um/windows.h``, ``Lib/<ver>/um/<arch>/kernel32.lib`` and
    ``bin/<ver>/<arch>/mt.exe`` (rc.exe is accepted as the manifest/resource tool fallback).
    """
    empty = {
        "ok": False,
        "version": "",
        "root": "",
        "include_ok": False,
        "lib_ok": False,
        "mt_ok": False,
        "mt_path": "",
        "missing": [],
    }
    candidates = list(roots) if roots is not None else windows_sdk_roots()
    best: dict | None = None
    saw_root = False
    for root in candidates:
        root = Path(root)
        if not is_dir_safe(root):
            continue
        saw_root = True
        include_root = root / "Include"
        versions = [child for child in _list_dir_safe(include_root) if is_dir_safe(child)]
        versions.sort(key=lambda path: version_numbers(path.name), reverse=True)
        if not versions:
            if best is None or len(best.get("missing", [])) > 1:
                best = {
                    **empty,
                    "root": str(root),
                    "missing": [f"Include\\<ver>（{include_root} 下没有 SDK 版本目录）"],
                }
            continue
        for version_dir in versions:
            version = version_dir.name
            include_ok = is_file_safe(version_dir / "um" / "windows.h")
            lib_ok = is_file_safe(root / "Lib" / version / "um" / arch / "kernel32.lib")
            bin_dir = root / "bin" / version / arch
            mt = bin_dir / "mt.exe"
            rc = bin_dir / "rc.exe"
            mt_exe_ok = is_file_safe(mt)
            rc_ok = is_file_safe(rc)
            mt_ok = mt_exe_ok or rc_ok
            mt_path = str(mt) if mt_exe_ok else (str(rc) if rc_ok else "")
            missing: list[str] = []
            if not include_ok:
                missing.append(f"Include\\{version}\\um\\windows.h")
            if not lib_ok:
                missing.append(f"Lib\\{version}\\um\\{arch}\\kernel32.lib")
            if not mt_ok:
                missing.append(f"bin\\{version}\\{arch}\\mt.exe")
            entry = {
                "ok": not missing,
                "version": version,
                "root": str(root),
                "include_ok": include_ok,
                "lib_ok": lib_ok,
                "mt_ok": mt_ok,
                "mt_path": mt_path,
                "missing": missing,
            }
            if entry["ok"]:
                return entry
            if best is None or len(entry["missing"]) < len(best.get("missing", [])):
                best = entry
    if best is not None:
        return best
    if not saw_root:
        return {**empty, "missing": ["Windows SDK 10（未找到 Windows Kits 10 安装目录）"]}
    return {**empty, "missing": ["Windows SDK 10（Kits 目录缺少 Include 版本）"]}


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

    def _amd_gfx_arches(self) -> list[str]:
        """Ask HIP SDK tools for all target gfx ids (Windows has no rocminfo/lspci)."""
        for name in ("amdgpu-arch", "hipInfo"):
            tool = self._rocm_bin_tool(name)
            if not tool:
                continue
            rc, out = run([tool], 10)
            if rc != 0:
                continue
            arches: list[str] = []
            for match in re.finditer(r"gfx[0-9a-f]+[a-z]*", out.lower()):
                value = match.group(0)
                if value not in arches:
                    arches.append(value)
            if arches:
                return arches
        return []

    def _amd_gfx_arch(self) -> str:
        """Target gfx id of the first AMD GPU reported by HIP SDK tools."""
        arches = self._amd_gfx_arches()
        return arches[0] if arches else ""

    def gpus(self) -> list[dict]:
        nvidia = self.nvidia_gpus()
        gpus = list(nvidia)
        covered = {gpu["name"].lower() for gpu in nvidia}
        for gpu in self._video_controllers():
            lowered = gpu["name"].lower()
            if any(known and (known in lowered or lowered in known) for known in covered):
                continue
            gpus.append(gpu)
        amd = [gpu for gpu in gpus if gpu.get("vendor") == "amd" and not gpu.get("arch")]
        if amd:
            arches = self._amd_gfx_arches()
            if arches:
                for index, gpu in enumerate(amd):
                    gpu["arch"] = arches[index] if index < len(arches) else arches[0]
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
            cuda_children = [child for child in _list_dir_safe(cuda_root) if child.name.startswith("v")]
            cuda_children.sort(key=lambda path: version_numbers(path.name), reverse=True)
            for child in cuda_children:
                extra.append(child / "bin")
        for vulkan_root in self._vulkan_sdk_roots():
            if is_dir_safe(vulkan_root):
                vulkan_children = [child for child in _list_dir_safe(vulkan_root) if is_dir_safe(child)]
                vulkan_children.sort(key=lambda path: version_numbers(path.name), reverse=True)
                for child in vulkan_children:
                    extra.append(child / "Bin")
        for rocm_root in (program_files / "AMD" / "ROCm", program_files_x86 / "AMD" / "ROCm"):
            if is_dir_safe(rocm_root):
                children = [child for child in _list_dir_safe(rocm_root) if is_dir_safe(child)]
                children.sort(key=lambda path: version_numbers(path.name), reverse=True)
                for child in children:
                    extra.append(child / "bin")
        current = os.environ.get("PATH", "")
        parts = [str(p) for p in extra if is_dir_safe(p)]
        parts.extend(self._registry_path_entries())
        parts.extend(current.split(os.pathsep))
        # WindowsApps holds Microsoft Store aliases (python/python3/... stubs). Keep it only as a
        # last resort instead of letting it shadow real tools earlier on PATH.
        store_dir = local / "Microsoft" / "WindowsApps"
        if is_dir_safe(store_dir):
            parts.append(str(store_dir))
        merged: list[str] = []
        deferred_store: list[str] = []
        seen: set[str] = set()
        for part in parts:
            if not part:
                continue
            key = os.path.normcase(part.rstrip("\\/"))
            if key in seen:
                continue
            seen.add(key)
            if is_store_stub_path(part):
                deferred_store.append(part)
            else:
                merged.append(part)
        merged.extend(deferred_store)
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
        info = {
            "path": "",
            "version": "",
            "install_path": "",
            "generator": "",
            "generators": [],
            "ok": False,
            "error": "",
            "link_ok": False,
            "link_path": "",
            "sdk_ok": False,
            "sdk_version": "",
            "sdk_root": "",
            "sdk_missing": [],
            "mt_ok": False,
            "mt_path": "",
            "complete": False,
            "installations": [],
            "generator_paths": {},
        }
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
        sdk = probe_windows_sdk()
        info["sdk_ok"] = bool(sdk["ok"])
        info["sdk_version"] = str(sdk["version"])
        info["sdk_root"] = str(sdk["root"])
        info["sdk_missing"] = list(sdk["missing"])
        info["mt_ok"] = bool(sdk["mt_ok"])
        info["mt_path"] = str(sdk["mt_path"])
        if candidates:
            cl = candidates[-1]
            toolset = cl.parents[3]
            info["path"] = str(cl)
            info["version"] = toolset.name
            link = cl.parent / "link.exe"
            info["link_ok"] = is_file_safe(link)
            info["link_path"] = str(link) if info["link_ok"] else ""
            # Verify the compiler actually runs and the C++ headers exist: a partial Build
            # Tools install can leave cl.exe behind while still being unusable. `cl.exe` prints
            # its banner to stderr and localized usage text to stdout, and may exit non-zero
            # when invoked without input files, so judge usability by the banner, not rc.
            rc_cl, out_cl = run([str(cl)], 10)
            cl_version = msvc_version_from_output(out_cl)
            if not cl_version and rc_cl not in (124, 126, 127):
                rc_cl, out_cl = run([str(cl), "/?"], 10)
                cl_version = msvc_version_from_output(out_cl)
            if cl_version:
                info["version"] = cl_version
            if rc_cl in (124, 126, 127):
                info["error"] = "cl.exe 无法启动（文件不完整、缺少依赖或执行超时）"
            elif not cl_version:
                info["error"] = "cl.exe 输出异常（未识别到 MSVC 编译器版本）"
            elif not is_file_safe(toolset / "include" / "vcruntime.h"):
                info["error"] = "缺少 MSVC 头文件 vcruntime.h（C++ 工具链不完整）"
            else:
                info["ok"] = True
            info["complete"] = bool(info["ok"] and info["link_ok"] and info["sdk_ok"] and info["mt_ok"])
        else:
            info["path"] = install_path
            info["error"] = "未找到 cl.exe（C++ 工具链不完整）"
        # CMake's "Visual Studio 17 2022" generator only accepts VS 17 instances that have the
        # C++ toolset; machines with only VS 18 Build Tools (2026) need the matching generator.
        rc_ver, out_ver = run([*base_args, "-all", "-property", "installationVersion"], 20)
        if rc_ver == 0:
            generators = visual_studio_generators(out_ver.splitlines())
            info["generators"] = generators
            if generators:
                info["generator"] = generators[0]

        # Record each VC-tools instance's installation path keyed by generator. Machines often
        # have several VS versions (e.g. VS 2026 Build Tools + VS 2022); CUDA 13.1 builds switch
        # to VS 2022, and its MSBuild integration lives under that instance, not the newest one.
        installations: list[dict] = []
        rc_json, out_json = run([*base_args, "-format", "json"], 25)
        if rc_json == 0 and out_json.strip():
            try:
                data = json.loads(out_json.lstrip("\ufeff \r\n\t"))
            except ValueError:
                data = None
            if isinstance(data, list):
                for item in data:
                    if not isinstance(item, dict):
                        continue
                    path = str(item.get("installationPath") or "").strip()
                    version = str(item.get("installationVersion") or "").strip()
                    match = re.match(r"\s*(\d+)", version)
                    generator = VS_GENERATORS.get(int(match.group(1))) if match else None
                    if path and generator and is_dir_safe(path):
                        installations.append({"generator": generator, "path": path, "version": version})
        installations.sort(key=lambda item: version_numbers(item.get("version", "")), reverse=True)
        unique: list[dict] = []
        seen_generators: set[str] = set()
        for item in installations:
            if item["generator"] in seen_generators:
                continue
            seen_generators.add(item["generator"])
            unique.append(item)
        info["installations"] = unique
        info["generator_paths"] = {item["generator"]: item["path"] for item in unique}
        generators = info.get("generators") or [item["generator"] for item in unique]
        if not info.get("generator") and generators:
            info["generator"] = generators[0]
        if generators and not info.get("generators"):
            info["generators"] = generators
        if not info["generator_paths"] and generators and install_path:
            # Fallback for older snapshots / mocked vswhere JSON: map the primary generator.
            info["installations"] = [{"generator": generators[0], "path": install_path, "version": ""}]
            info["generator_paths"] = {generators[0]: install_path}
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
        seen: set[str] = set()

        def add(path: str) -> None:
            if not path:
                return
            key = os.path.normcase(os.path.abspath(path))
            if key not in seen:
                seen.add(key)
                candidates.append(path)

        add(nvcc)
        for env_name in ("CUDA_PATH", "CUDA_HOME"):
            root = os.environ.get(env_name)
            if root:
                add(str(Path(root) / "bin" / "nvcc.exe"))
        for name, value in sorted(os.environ.items()):
            if name.upper().startswith("CUDA_PATH_V") and value:
                add(str(Path(value) / "bin" / "nvcc.exe"))
        program_files = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        cuda_root = program_files / "NVIDIA GPU Computing Toolkit" / "CUDA"
        if is_dir_safe(cuda_root):
            children = [child for child in _list_dir_safe(cuda_root) if child.name.startswith("v")]
            children.sort(key=lambda path: version_numbers(path.name), reverse=True)
            for child in children:
                add(str(child / "bin" / "nvcc.exe"))

        arch = ""
        for gpu in self.nvidia_gpus():
            if gpu.get("arch"):
                arch = gpu["arch"]
                break

        # Probe candidates in priority order; a broken PATH shim or leftover old toolkit must
        # not hide a working CUDA installation elsewhere on the machine.
        chosen = ""
        version = ""
        error = ""
        ok = False
        for candidate in candidates:
            if not is_file_safe(candidate):
                continue
            if not chosen:
                chosen = candidate
            rc, out = run([candidate, "--version"], 10)
            match = re.search(r"release (\d+\.\d+)", out) if rc == 0 else None
            if rc == 0 and match:
                chosen = candidate
                version = match.group(1)
                ok = True
                error = ""
                break
            if not error:
                error = first_line(out) or f"nvcc 无法运行（退出码 {rc}）"
        if not chosen:
            return {
                "installed": False,
                "detected": False,
                "nvcc": "",
                "version": "",
                "arch": arch,
                "error": "",
            }
        nvcc = chosen
        root = Path(nvcc).parent.parent
        self._prepend_env_path([Path(nvcc).parent])
        # MSBuild's CUDA build customizations (used by the Visual Studio generator) locate the
        # toolkit through the versioned variable (e.g. CUDA_PATH_V13_5), not CUDA_PATH. A GUI app
        # started before CUDA was installed lacks it, so provide it from the detected root.
        version_part = re.sub(r"^[vV]", "", root.name)
        if not version_part[:1].isdigit() and version:
            version_part = version
        versioned = ""
        if version_part[:1].isdigit():
            versioned = "CUDA_PATH_V" + version_part.replace(".", "_")
        for key in [key for key in os.environ if key.upper().startswith("CUDA_PATH_V")]:
            if key != versioned:
                del os.environ[key]
        os.environ["CUDA_PATH"] = str(root)
        if versioned:
            os.environ[versioned] = str(root)
        if not ok:
            error = error or "nvcc 无法运行或版本解析失败"
        return {
            "installed": ok,
            "detected": True,
            "nvcc": nvcc,
            "version": version,
            "arch": arch,
            "path": str(root),
            "error": "" if ok else error,
        }

    def rocm(self) -> dict:
        self._refresh_environment_path()
        return super().rocm()

    def _rocm_roots(self) -> list[Path]:
        """AMD HIP SDK installs to <Program Files>\\AMD\\ROCm\\<version> (e.g. ...\\ROCm\\5.7)."""
        roots: list[Path] = []
        for env_name in ("HIP_PATH", "HIP_DIR", "ROCM_PATH"):
            value = os.environ.get(env_name)
            if value:
                roots.append(Path(os.path.expandvars(value)))
        for env_name in ("ProgramFiles", "ProgramFiles(x86)"):
            base = os.environ.get(env_name)
            if not base:
                continue
            sdk_root = Path(base) / "AMD" / "ROCm"
            if not is_dir_safe(sdk_root):
                continue
            children = [child for child in _list_dir_safe(sdk_root) if is_dir_safe(child)]
            children.sort(key=lambda path: version_numbers(path.name), reverse=True)
            roots.extend(children)
        return roots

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
        env_path = Path(env_sdk) if env_sdk and is_dir_safe(env_sdk) else None

        def sdk_complete(path: Path) -> bool:
            return is_file_safe(path / "Include" / "vulkan" / "vulkan.h") or is_file_safe(
                path / "Bin" / "glslc.exe"
            )

        if env_path is not None and sdk_complete(env_path):
            sdk_dir = env_path
        if sdk_dir is None:
            for vulkan_root in self._vulkan_sdk_roots():
                if not is_dir_safe(vulkan_root):
                    continue
                children = [child for child in _list_dir_safe(vulkan_root) if is_dir_safe(child)]
                children.sort(key=lambda path: version_numbers(path.name), reverse=True)
                for child in children:
                    if sdk_complete(child):
                        sdk_dir = child
                        break
                if sdk_dir is not None:
                    break
        if sdk_dir is None and env_path is not None:
            sdk_dir = env_path
        if sdk_dir is not None:
            os.environ["VULKAN_SDK"] = str(sdk_dir)
            os.environ["VK_SDK_PATH"] = str(sdk_dir)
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
        glslc_ok = False
        glslc_error = ""
        if glslc:
            rc_g, out_g = run([glslc, "--version"], 8)
            lowered = out_g.lower()
            glslc_ok = rc_g == 0 and any(word in lowered for word in ("shaderc", "glslc", "glslang"))
            if not glslc_ok:
                glslc_error = first_line(out_g) or f"退出码 {rc_g}"
        return {
            "available": bool(glslc_ok and loader_ok and headers),
            "detected": bool(sdk_dir is not None or glslc or loader_ok or headers),
            "icds": [],
            "loader": loader_ok,
            "headers": headers,
            "glslc": glslc,
            "glslc_ok": glslc_ok,
            "glslc_error": glslc_error,
            "sdk": str(sdk_dir) if sdk_dir is not None else "",
        }
