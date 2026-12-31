"""Platform adapter base class and shared helpers."""

from __future__ import annotations

import glob
import os
import platform as _pyplatform
import re
import shutil
import signal
import subprocess
from pathlib import Path

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def run(cmd: list[str], timeout: float = 10, env: dict | None = None) -> tuple[int, str]:
    """Run a command and return (returncode, stdout+stderr). Never raises."""
    kwargs: dict = {}
    if _CREATE_NO_WINDOW:
        kwargs["creationflags"] = _CREATE_NO_WINDOW
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=env,
            **kwargs,
        )
        return proc.returncode, (proc.stdout or "") + (proc.stderr or "")
    except FileNotFoundError:
        return 127, f"command not found: {cmd[0]}"
    except subprocess.TimeoutExpired:
        return 124, f"command timed out: {' '.join(cmd)}"
    except OSError as exc:
        return 126, str(exc)


def first_line(text: str) -> str:
    text = (text or "").strip()
    return text.splitlines()[0].strip() if text else ""


def is_dir_safe(path) -> bool:
    """Path.is_dir() that never raises.

    On Windows, PATH or environment entries can point at reparse points / untrusted mount
    points (e.g. nvm's `.nodejs` directory); Path.is_dir() raises OSError WinError 448 there.
    """
    try:
        return os.path.isdir(os.fspath(path))
    except (OSError, ValueError, TypeError):
        return False


def is_file_safe(path) -> bool:
    try:
        return os.path.isfile(os.fspath(path))
    except (OSError, ValueError, TypeError):
        return False


def _list_dir_safe(path: Path) -> list[Path]:
    try:
        return list(path.iterdir())
    except OSError:
        return []


def tool_version(path: str, args: list[str]) -> str:
    if not path:
        return ""
    rc, out = run([path, *args], 8)
    if rc != 0 and not out:
        return ""
    return first_line(out)


def probe_tool(path: str, args: list[str], timeout: float = 8) -> dict:
    """Run a tool to verify it is actually usable (not just present on disk).

    Returns ``{"ok", "version", "error"}``: ``ok`` is True only when the command exits with
    code 0 and prints something (used as the version line).
    """
    rc, out = run([path, *args], timeout)
    line = first_line(out)
    if rc == 0 and line:
        return {"ok": True, "version": line, "error": ""}
    if rc == 0:
        return {"ok": False, "version": "", "error": "没有任何输出"}
    detail = line or f"退出码 {rc}"
    return {"ok": False, "version": "", "error": detail}


def version_numbers(text: str) -> list[int]:
    """Numeric components of a version-like name (e.g. '5.7', 'rocm-5.7.0' -> [5, 7, 0])."""
    return [int(part) for part in re.findall(r"\d+", str(text or ""))]


def is_store_stub_path(path) -> bool:
    """Whether ``path`` is inside the Microsoft Store alias directory (WindowsApps).

    Store aliases (``python.exe``, ``python3.exe``, ...) are reparse points that either launch
    the Store or exit with code 9009 when the app is missing. They must not be treated as real
    CLI tools or executed while probing.
    """
    if not path:
        return False
    text = os.path.normcase(str(path).replace("/", "\\")).lower().rstrip("\\")
    return text.endswith("\\microsoft\\windowsapps") or "\\microsoft\\windowsapps\\" in text


def which_all(name: str, path: str | None = None) -> list[str]:
    """Return every executable named ``name`` along PATH (or ``path``), in PATH order."""
    search = os.environ.get("PATH", "") if path is None else path
    results: list[str] = []
    seen: set[str] = set()
    for directory in search.split(os.pathsep):
        directory = directory.strip().strip('"')
        if not directory:
            continue
        try:
            found = shutil.which(name, path=directory)
        except TypeError:
            # Test doubles sometimes replace shutil.which with a one-argument callable.
            found = ""
        if not found:
            continue
        key = os.path.normcase(os.path.abspath(found))
        if key in seen:
            continue
        seen.add(key)
        results.append(found)
    return results


def run_tool_path(path: str, args: list[str], timeout: float = 12) -> tuple[int, str]:
    """Run a tool by full path; batch wrappers on Windows (.bat/.cmd) go through cmd.exe."""
    if os.name == "nt" and Path(path).suffix.lower() in (".bat", ".cmd"):
        return run([os.environ.get("COMSPEC", "cmd.exe"), "/c", path, *args], timeout)
    return run([path, *args], timeout)


def cmake_resources_present(path: str) -> bool:
    """Check that CMake's Modules directory exists next to the executable (detect partial extracts)."""
    exe = Path(path)
    roots = []
    for parent in (exe.parent.parent, exe.parent, exe.parent.parent.parent):
        try:
            roots.extend((parent / "share").glob("cmake*/Modules"))
        except OSError:
            continue
    return any(is_file_safe(modules / "CMakeDetermineSystem.cmake") for modules in roots)


def _parse_clang_version(text: str) -> tuple[str, int]:
    """Extract (dotted version, major) from clang/hipcc version output."""
    match = re.search(r"clang version\s+(\d+)\.(\d+)(?:\.(\d+))?", text or "", re.IGNORECASE)
    if not match:
        return "", 0
    version = ".".join(part for part in match.groups() if part)
    return version, int(match.group(1))


def _rocblas_supports_gfx803(root: Path | None) -> bool:
    """Whether the ROCm root ships gfx803 rocBLAS kernel files."""
    if root is None:
        return False
    for relative in ("bin/rocblas/library", "lib/rocblas/library", "lib64/rocblas/library"):
        directory = root / relative
        if not is_dir_safe(directory):
            continue
        for entry in _list_dir_safe(directory):
            try:
                if "gfx803" in entry.name.lower():
                    return True
            except (AttributeError, TypeError):
                continue
    return False


# Headers that a usable MSVC STL include tree must contain; a directory with only yvals_core.h
# is a broken shell (e.g. a partial extract or a stub).
_MSSTL_KEY_HEADERS = ("vector", "type_traits", "string", "cstddef")


def _msstl_key_headers_present(directory: Path) -> bool:
    return all(is_file_safe(directory / name) for name in _MSSTL_KEY_HEADERS)


def _msstl_toolset_series(directory: Path) -> str:
    """Return the MSVC toolset series (``14.4``) for ``.../VC/Tools/MSVC/<ver>/include``."""
    parts = [part.name for part in directory.parents]
    if "MSVC" not in parts:
        return ""
    index = parts.index("MSVC")
    if index == 0:
        return ""
    match = re.match(r"(\d+)\.(\d+)", parts[index - 1])
    return f"{match.group(1)}.{match.group(2)}" if match else ""


def _msstl_compatible(directory: Path, clang_major: int) -> bool:
    """Whether ``directory`` holds MSVC STL headers usable with this clang major."""
    header = directory / "yvals_core.h"
    if not is_file_safe(header):
        return False
    try:
        text = header.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False
    match = re.search(r"expected Clang (\d+)", text)
    if match:
        required = int(match.group(1))
        return clang_major == 0 or required <= clang_major
    # VS 2022 toolsets (14.3x/14.4x) predate the Clang 20 requirement and work with ROCm 5.7's
    # Clang 17; VS 2026 (14.5x) headers require Clang 20+. Other header drops fall back to the
    # conservative rule below.
    series = _msstl_toolset_series(directory)
    if not series:
        name_match = re.search(r"(\d+)\.(\d+)", directory.name)
        if name_match:
            series = f"{name_match.group(1)}.{name_match.group(2)}"
    if series.startswith("14."):
        try:
            second = series.split(".", 1)[1]
            # Toolset versions are 14.3x/14.4x/14.5x (e.g. 14.44.35207); 14.4 -> 4, 14.44 -> 4.
            minor = int(second) // 10 if len(second) > 1 else int(second)
        except ValueError:
            minor = 0
        if 3 <= minor <= 4:
            return clang_major == 0 or clang_major >= 17
        if minor >= 5:
            return clang_major == 0 or clang_major >= 20
    # Headers without a Clang requirement predate the check; only trust them with a new clang.
    return clang_major >= 20


def _vs_msvc_include_dirs() -> list[Path]:
    """MSVC STL include directories shipped with installed Visual Studio instances."""
    bases: list[Path] = []
    for env_name in ("ProgramFiles", "ProgramFiles(x86)"):
        value = os.environ.get(env_name)
        if value:
            bases.append(Path(value) / "Microsoft Visual Studio")
    found: list[Path] = []
    seen: set[str] = set()
    for base in bases:
        if not is_dir_safe(base):
            continue
        for pattern in (
            os.path.join(str(base), "*", "*", "VC", "Tools", "MSVC", "*", "include"),
            os.path.join(str(base), "VC", "Tools", "MSVC", "*", "include"),
        ):
            try:
                matches = glob.glob(pattern)
            except (OSError, ValueError):
                matches = []
            for match in matches:
                directory = Path(match)
                if not is_dir_safe(directory):
                    continue
                key = os.path.normcase(os.path.abspath(str(directory)))
                if key in seen:
                    continue
                seen.add(key)
                found.append(directory)
    found.sort(key=lambda path: version_numbers(path.parent.name), reverse=True)
    return found


def _find_compat_stl(clang_major: int) -> str:
    """First acceptable MSVC STL header directory, or an empty string.

    Priority: the explicit ``LLAMA_PANEL_MSSTL_DIR`` override, then MSVC STL headers shipped
    with an installed Visual Studio 2022/2026 toolset (14.3x/14.4x work with Clang 17), then
    ``MSSTL-*`` drops under ``<SystemDrive>\\Tools``. Auto-discovered trees must contain the
    key headers; the explicit override is trusted as long as yvals_core.h is compatible (this
    keeps existing fixtures with a minimal header tree working).
    """
    env_dir = os.environ.get("LLAMA_PANEL_MSSTL_DIR")
    if env_dir:
        candidate = Path(env_dir)
        if is_dir_safe(candidate) and _msstl_compatible(candidate, clang_major):
            return str(candidate)
    for candidate in _vs_msvc_include_dirs():
        if not _msstl_key_headers_present(candidate):
            continue
        if _msstl_compatible(candidate, clang_major):
            return str(candidate)
    drive = os.environ.get("SystemDrive") or "C:"
    if not drive.endswith(("\\", "/")):
        drive += "\\" if os.name == "nt" else "/"
    try:
        matches = glob.glob(os.path.join(drive, "Tools", "MSSTL-*"))
    except (OSError, ValueError):
        matches = []
    found = [Path(match) for match in matches if is_dir_safe(match)]
    found.sort(key=lambda path: version_numbers(path.name), reverse=True)
    for candidate in found:
        if not _msstl_key_headers_present(candidate):
            continue
        if _msstl_compatible(candidate, clang_major):
            return str(candidate)
    return ""


def empty_rocm() -> dict:
    return {
        "installed": False,
        "detected": False,
        "error": "",
        "version": "",
        "hip_version": "",
        "path": "",
        "hipcc": "",
        "hipconfig": "",
        "clang": "",
        "clang_version": "",
        "clang_major": 0,
        "clang_c": "",
        "supports_gfx803": False,
        "compat_stl": "",
        "kfd": False,
    }


class Platform:
    """Base adapter. Subclasses override the OS-specific parts."""

    key = "base"
    display_name = "Unknown"
    has_posix_signals = False

    # -- directories ---------------------------------------------------------
    @staticmethod
    def _override(kind: str) -> Path | None:
        value = os.environ.get(f"LLAMA_PANEL_{kind}_DIR")
        return Path(value) if value else None

    @staticmethod
    def _xdg(env: str, fallback: str) -> Path:
        value = os.environ.get(env)
        return Path(value) if value else Path.home() / fallback

    def config_dir(self) -> Path:
        return self._override("CONFIG") or self._xdg("XDG_CONFIG_HOME", ".config") / "llama-panel"

    def data_dir(self) -> Path:
        return self._override("DATA") or self._xdg("XDG_DATA_HOME", ".local/share") / "llama-panel"

    def state_dir(self) -> Path:
        return self._override("STATE") or self._xdg("XDG_STATE_HOME", ".local/state") / "llama-panel"

    def cache_dir(self) -> Path:
        return self._override("CACHE") or self._xdg("XDG_CACHE_HOME", ".cache") / "llama-panel"

    # -- binaries / environment ---------------------------------------------
    def exe_suffix(self) -> str:
        # Determined by the adapter class, not by the host OS (keeps adapter tests portable).
        return ""

    def lib_env_var(self) -> str:
        return "LD_LIBRARY_PATH"

    def managed_tools_dir(self) -> Path:
        """Tools downloaded and managed by the panel itself (no admin rights needed)."""
        return self.data_dir() / "tools"

    def _prepend_env_path(self, dirs) -> None:
        """Prepend existing directories to the current process PATH so child processes find them."""
        current = os.environ.get("PATH", "")
        existing = {os.path.normcase(part) for part in current.split(os.pathsep) if part}
        new_parts: list[str] = []
        for directory in dirs:
            if not directory:
                continue
            text = str(directory)
            key = os.path.normcase(text)
            if key not in existing and is_dir_safe(text):
                existing.add(key)
                new_parts.append(text)
        if new_parts:
            os.environ["PATH"] = os.pathsep.join(new_parts + ([current] if current else []))

    def prepend_lib_path(self, env: dict, bindir: Path) -> None:
        """Make the libraries shipped next to llama-server discoverable."""
        var = self.lib_env_var()
        existing = env.get(var, "")
        value = str(bindir)
        if existing:
            value = value + os.pathsep + existing
        env[var] = value

    def git_env(self) -> dict:
        env = os.environ.copy()
        env.update({"GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C", "LANG": "C"})
        if os.name != "nt":
            askpass = shutil.which("true")
            if askpass:
                env["GIT_ASKPASS"] = askpass
        else:
            env.setdefault("GCM_INTERACTIVE", "never")
        return env

    # -- processes -----------------------------------------------------------
    def popen_kwargs(self) -> dict:
        """Keyword arguments for long-running child processes (llama-server, builds)."""
        return {}

    def run_kwargs(self) -> dict:
        """Keyword arguments for short helper commands (git, probes)."""
        return {}

    def adopt_process(self, proc) -> None:
        """Attach a child process to the platform lifecycle (no-op on POSIX)."""
        return None

    def signal_process(self, proc, sig: str) -> None:
        """Send 'int' / 'term' / 'kill' to a child process (and its tree)."""
        if proc.poll() is not None:
            return
        try:
            proc.terminate()
        except OSError:
            pass

    def register_signals(self, glib, callback) -> None:
        """Hook SIGINT/SIGTERM/SIGHUP into the GLib loop when supported."""
        return None

    # -- hardware ------------------------------------------------------------
    def cpu(self) -> dict:
        model = _pyplatform.processor() or _pyplatform.machine() or "Unknown CPU"
        return {
            "model": model,
            "threads": os.cpu_count() or 1,
            "mem_gib": round(self.memory_total_mib() / 1024),
        }

    def memory_total_mib(self) -> int:
        return 0

    def gpu_total_mib(self) -> int:
        total = 0
        for gpu in self.gpus():
            try:
                total += int(float(gpu.get("vram_gib") or 0) * 1024)
            except (TypeError, ValueError):
                continue
        return total

    def nvidia_gpus(self) -> list[dict]:
        base = ["nvidia-smi"]
        rc, out = run(
            base + ["--query-gpu=name,memory.total,compute_cap", "--format=csv,noheader,nounits"],
            8,
        )
        has_cap = rc == 0
        if not has_cap:
            rc, out = run(
                base + ["--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
                8,
            )
            if rc != 0:
                return []
        gpus = []
        for line in out.strip().splitlines():
            parts = [part.strip() for part in line.split(",")]
            if len(parts) < 2:
                continue
            try:
                vram = round(int(float(parts[1])) / 1024)
            except ValueError:
                vram = 0
            arch = ""
            if has_cap and len(parts) >= 3:
                arch = parts[2].replace(".", "")
            gpus.append(
                {
                    "vendor": "nvidia",
                    "name": parts[0],
                    "arch": arch,
                    "vram_gib": vram,
                    "source": "nvidia-smi",
                }
            )
        return gpus

    def gpus(self) -> list[dict]:
        return self.nvidia_gpus()

    def _rocm_roots(self) -> list[Path]:
        """Candidate ROCm install roots, most preferred first (POSIX defaults)."""
        roots: list[Path] = []
        for env_name in ("ROCM_PATH", "HIP_PATH", "HIP_DIR"):
            value = os.environ.get(env_name)
            if value:
                roots.append(Path(os.path.expandvars(value)))
        roots.append(Path("/opt/rocm"))
        versioned = [Path(path) for path in glob.glob("/opt/rocm-*")]
        versioned.sort(key=lambda path: version_numbers(path.name), reverse=True)
        roots.extend(versioned)
        return roots

    def _rocm_tool(self, root: Path, name: str) -> str:
        """Locate a ROCm tool under <root>/bin (or legacy <root>/hip/bin)."""
        suffix = self.exe_suffix()
        names = [f"{name}{suffix}"] if suffix else [name]
        if suffix:
            names.extend([f"{name}.bat", f"{name}.cmd", name])
        for sub in ("bin", "hip/bin"):
            for filename in names:
                candidate = root / sub / filename
                if is_file_safe(candidate):
                    return str(candidate)
        return ""

    def _rocm_bin_tool(self, name: str) -> str:
        """Locate a ROCm tool from PATH or the standard ROCm roots (GUI PATH often lacks them)."""
        found = shutil.which(name) or ""
        if found:
            return found
        for root in self._rocm_roots():
            tool = self._rocm_tool(root, name)
            if tool:
                return tool
        return ""

    def _rocm_clang(self, root: Path | None, libdir: str) -> str:
        suffix = self.exe_suffix()
        names = [f"amdclang++{suffix}", f"clang++{suffix}"]
        directories: list[Path] = []
        if libdir:
            directories.extend([Path(libdir) / "llvm" / "bin", Path(libdir) / "bin", Path(libdir)])
        if root is not None:
            directories.extend(
                [
                    root / "bin",
                    root / "llvm" / "bin",
                    root / "lib" / "llvm" / "bin",
                    root / "compiler" / "bin",
                    root / "hip" / "bin",
                ]
            )
        hip_clang_path = os.environ.get("HIP_CLANG_PATH")
        if hip_clang_path:
            directories.extend([Path(hip_clang_path), Path(hip_clang_path) / "bin"])
        for directory in directories:
            for name in names:
                candidate = directory / name
                if is_file_safe(candidate):
                    return str(candidate)
        return ""

    def _hipconfig_path_ok(self, value: str) -> bool:
        """Whether a path printed by hipconfig is usable on this platform.

        Windows HIP SDK 5.7 ships ``hipconfig.bat``; when ``ROCM_PATH`` is unset and
        ``rocm_agent_enumerator`` is missing its ``hipvars.pm`` falls back to the POSIX default
        ``/opt/rocm``. Such a POSIX-looking value must be ignored on Windows.
        """
        if not value or not is_dir_safe(value):
            return False
        normalized = value.replace("\\", "/")
        if self.exe_suffix() and normalized.startswith("/") and not normalized.startswith("//"):
            return False
        return True

    def rocm(self) -> dict:
        info = empty_rocm()
        which_hipcc = shutil.which("hipcc") or ""
        candidates: list[Path] = []
        seen: set[str] = set()

        def add(path: Path | None) -> None:
            if path is None:
                return
            key = os.path.normcase(str(path))
            if key not in seen:
                seen.add(key)
                candidates.append(Path(path))

        if which_hipcc:
            exe = Path(which_hipcc)
            add(exe.parent.parent)
            if exe.parent.name.lower() == "bin":
                add(exe.parent.parent / "hip")
        for root in self._rocm_roots():
            add(root)
            add(root / "hip")

        root: Path | None = None
        hipcc = ""
        hipconfig = ""
        for candidate in candidates:
            if not is_dir_safe(candidate):
                continue
            tool = self._rocm_tool(candidate, "hipcc")
            cfg = self._rocm_tool(candidate, "hipconfig")
            if tool or cfg:
                root = candidate
                hipcc = tool
                hipconfig = cfg
                break
        if root is None:
            # A leftover install directory is still "detected" so it is reported as incomplete
            # rather than missing; unrelated existing directories (e.g. a parent of a PATH shim)
            # are ignored.
            for candidate in candidates:
                if not is_dir_safe(candidate):
                    continue
                has_bin = is_dir_safe(candidate / "bin") or is_dir_safe(candidate / "hip" / "bin")
                looks_like = "rocm" in candidate.name.lower() or bool(
                    re.match(r"^\d+(\.\d+)+$", candidate.name)
                )
                if has_bin or looks_like:
                    root = candidate
                    break
        if not hipcc and which_hipcc:
            hipcc = which_hipcc
        if root is not None:
            if not hipcc:
                hipcc = self._rocm_tool(root, "hipcc")
            if not hipconfig:
                hipconfig = self._rocm_tool(root, "hipconfig")
        if not hipconfig:
            hipconfig = shutil.which("hipconfig") or ""

        root_exists = bool(root is not None and is_dir_safe(root))
        if root_exists and root is not None:
            self._prepend_env_path([root / "bin", root / "hip" / "bin"])

        hip_version = ""
        hip_error = ""
        hip_ok = False
        hip_out = ""
        if hipcc:
            rc_hip, out = run_tool_path(hipcc, ["--version"], 12)
            hip_out = out
            match = re.search(r"HIP version:\s*(\S+)", out)
            if rc_hip == 0 and out.strip():
                hip_ok = True
                if match:
                    hip_version = match.group(1)
            else:
                hip_error = first_line(out) or f"hipcc 无法运行（退出码 {rc_hip}）"

        root_from_config = ""
        libdir = ""
        if hipconfig:
            rc_cfg, out_cfg = run_tool_path(hipconfig, ["-R"], 8)
            if rc_cfg == 0 and out_cfg.strip():
                value = first_line(out_cfg).strip()
                if self._hipconfig_path_ok(value):
                    root_from_config = value
            rc_lib, out_lib = run_tool_path(hipconfig, ["-l"], 8)
            if rc_lib == 0 and out_lib.strip():
                value = first_line(out_lib).strip()
                if self._hipconfig_path_ok(value):
                    libdir = value
        if root_from_config and (root is None or not root_exists):
            root = Path(root_from_config)
            root_exists = True
            if not hipcc:
                hipcc = self._rocm_tool(root, "hipcc")
            if not hipconfig:
                hipconfig = self._rocm_tool(root, "hipconfig")

        clang = self._rocm_clang(root, libdir)

        clang_version, clang_major = _parse_clang_version(hip_out)
        if not clang_version and clang:
            _rc_clang, clang_out = run_tool_path(clang, ["--version"], 8)
            clang_version, clang_major = _parse_clang_version(clang_out)

        clang_c = ""
        if clang:
            suffix = self.exe_suffix()
            if not suffix and clang.lower().endswith(".exe"):
                suffix = ".exe"
            c_candidate = Path(clang).parent / f"clang{suffix}"
            if is_file_safe(c_candidate):
                clang_c = str(c_candidate)

        supports_gfx803 = _rocblas_supports_gfx803(root)
        compat_stl = _find_compat_stl(clang_major)

        version = ""
        if root is not None:
            for base_dir in (root, root.parent):
                try:
                    version = (base_dir / ".info" / "version").read_text().strip().split("-")[0]
                except OSError:
                    version = ""
                if version:
                    break
        if not version:
            version = hip_version
        if not version and root is not None:
            name = root.name
            if name.lower().startswith("rocm-"):
                name = name[5:]
            if re.match(r"^\d+(\.\d+)+$", name):
                version = name

        installed = bool(hip_ok and root is not None and root_exists and clang)
        detected = bool(root_exists or hipcc or clang)
        error = ""
        if not installed:
            if not hipcc and not detected:
                error = ""
            elif not hipcc:
                error = "未找到 hipcc"
            elif not hip_ok:
                error = hip_error or "hipcc 无法运行"
            elif not root_exists:
                error = "未找到 ROCm / HIP SDK 安装目录"
            elif not clang:
                error = "未找到 ROCm clang++ 编译器（HIP SDK 不完整）"
        if installed and root is not None:
            # Export both variables: hipcc/hipconfig and CMake's HIP support read HIP_PATH and/or
            # ROCM_PATH; on Windows hipconfig falls back to /opt/rocm when ROCM_PATH is unset, so
            # child processes (builds, hipconfig calls) need it set too.
            for env_name in ("ROCM_PATH", "HIP_PATH"):
                if not os.environ.get(env_name) or not is_dir_safe(os.environ[env_name]):
                    os.environ[env_name] = str(root)
        info.update(
            {
                "installed": installed,
                "detected": detected,
                "error": error,
                "version": version,
                "hip_version": hip_version,
                "path": str(root) if root_exists and root is not None else "",
                "hipcc": hipcc,
                "hipconfig": hipconfig,
                "clang": clang,
                "clang_version": clang_version,
                "clang_major": clang_major,
                "clang_c": clang_c,
                "supports_gfx803": supports_gfx803,
                "compat_stl": compat_stl,
            }
        )
        return info

    def find_nvcc(self) -> str:
        """Locate nvcc even when the GUI process PATH lacks /usr/local/cuda/bin."""
        nvcc = shutil.which("nvcc") or ""
        if nvcc:
            return nvcc
        candidates: list[str] = []
        for env_name in ("CUDA_HOME", "CUDA_PATH", "CUDA_ROOT"):
            root = os.environ.get(env_name)
            if root:
                candidates.append(str(Path(root) / "bin" / "nvcc"))
        for name, value in sorted(os.environ.items()):
            if name.upper().startswith("CUDA_PATH_V") and value:
                candidates.append(str(Path(value) / "bin" / "nvcc"))
        candidates.append("/usr/local/cuda/bin/nvcc")
        versioned = sorted(
            glob.glob("/usr/local/cuda-*/bin/nvcc"),
            key=lambda path: version_numbers(Path(path).parent.parent.name),
            reverse=True,
        )
        candidates.extend(versioned)
        for candidate in candidates:
            if is_file_safe(candidate):
                return candidate
        return ""

    def cuda(self) -> dict:
        nvcc = self.find_nvcc()
        version = ""
        arch = ""
        error = ""
        ok = False
        if nvcc:
            self._prepend_env_path([Path(nvcc).parent])
            rc, out = run([nvcc, "--version"], 10)
            match = re.search(r"release (\d+\.\d+)", out)
            if rc == 0 and match:
                version = match.group(1)
                ok = True
            else:
                error = first_line(out) or f"nvcc 无法运行（退出码 {rc}）"
        for gpu in self.nvidia_gpus():
            if gpu.get("arch"):
                arch = gpu["arch"]
                break
        root = Path(nvcc).parent.parent if nvcc else None
        return {
            "installed": ok,
            "detected": bool(nvcc),
            "nvcc": nvcc,
            "version": version,
            "arch": arch,
            "path": str(root) if root is not None else "",
            "error": "" if ok else error,
        }

    def vulkan(self) -> dict:
        return {
            "available": False,
            "icds": [],
            "loader": False,
            "headers": False,
            "glslc": "",
        }

    def tool_names(self) -> list[str]:
        return [
            "cmake",
            "ninja",
            "git",
            "ccache",
            "make",
            "cc",
            "c++",
            "gcc",
            "g++",
            "clang",
            "clang++",
            "cl",
            "python3",
            "pkg-config",
        ]

    def _probe_tool(self, name: str, path: str) -> dict:
        """Verify a tool found on PATH is runnable and returns sane output."""
        if name == "cl":
            return {"ok": bool(path), "version": "", "error": ""}
        probe = probe_tool(path, ["--version"])
        if probe["ok"] and name == "cmake":
            if "cmake version" not in probe["version"].lower():
                return {
                    "ok": False,
                    "version": probe["version"],
                    "error": f"cmake --version 输出异常：{probe['version']}",
                }
            if not cmake_resources_present(path):
                return {
                    "ok": False,
                    "version": probe["version"],
                    "error": "缺少 CMake Modules 文件（安装不完整）",
                }
        if probe["ok"] and name == "git" and "git version" not in probe["version"].lower():
            return {
                "ok": False,
                "version": probe["version"],
                "error": f"git --version 输出异常：{probe['version']}",
            }
        if probe["ok"] and name == "ninja" and not re.match(r"^\d+(?:\.\d+)+", probe["version"]):
            return {
                "ok": False,
                "version": probe["version"],
                "error": f"ninja --version 输出异常：{probe['version']}",
            }
        return probe

    def tools(self) -> dict:
        tools = {}
        for name in self.tool_names():
            primary = shutil.which(name) or ""
            candidates: list[str] = []
            seen: set[str] = set()
            for candidate in (primary, *which_all(name)):
                if not candidate or is_store_stub_path(candidate):
                    continue
                key = os.path.normcase(os.path.abspath(candidate))
                if key in seen:
                    continue
                seen.add(key)
                candidates.append(candidate)
            if not candidates:
                tools[name] = {"path": "", "version": "", "ok": False, "error": ""}
                continue
            path = candidates[0]
            probe = self._probe_tool(name, path)
            if not probe.get("ok"):
                for alt_path in candidates[1:]:
                    alt_probe = self._probe_tool(name, alt_path)
                    if alt_probe.get("ok"):
                        path = alt_path
                        probe = alt_probe
                        break
            tools[name] = {"path": path, "version": "", **probe}
        return tools


class PosixPlatform(Platform):
    has_posix_signals = True

    def popen_kwargs(self) -> dict:
        return {"start_new_session": True}

    def signal_process(self, proc, sig: str) -> None:
        if proc.poll() is not None:
            return
        signum = {
            "int": signal.SIGINT,
            "term": signal.SIGTERM,
            "kill": signal.SIGKILL,
        }.get(sig, signal.SIGTERM)
        try:
            os.killpg(os.getpgid(proc.pid), signum)
        except OSError:
            try:
                proc.send_signal(signum)
            except OSError:
                pass

    def register_signals(self, glib, callback) -> None:
        if not hasattr(glib, "unix_signal_add"):
            return
        for name in ("SIGINT", "SIGTERM", "SIGHUP"):
            signum = getattr(signal, name, None)
            if signum is not None:
                glib.unix_signal_add(glib.PRIORITY_DEFAULT, signum, callback)
