"""Platform adapter base class and shared helpers."""

from __future__ import annotations

import glob
import os
import platform as _pyplatform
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


def empty_rocm() -> dict:
    return {
        "installed": False,
        "version": "",
        "hip_version": "",
        "path": "",
        "hipcc": "",
        "clang": "",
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

    def rocm(self) -> dict:
        info = empty_rocm()
        hipcc = shutil.which("hipcc") or ""
        hip_version = ""
        if hipcc:
            _rc, out = run([hipcc, "--version"], 12)
            import re

            match = re.search(r"HIP version:\s*(\S+)", out)
            if match:
                hip_version = match.group(1)
        root = ""
        rc, out = run(["hipconfig", "-R"], 8)
        if rc == 0 and out.strip():
            root = out.strip().splitlines()[0].strip()
        clang = ""
        rc, out = run(["hipconfig", "-l"], 8)
        suffix = self.exe_suffix()
        if rc == 0 and out.strip():
            libdir = out.strip().splitlines()[0].strip()
            for name in (f"clang++{suffix}", f"clang{suffix}"):
                candidate = Path(libdir) / "llvm" / "bin" / name
                if is_file_safe(candidate):
                    clang = str(candidate)
                    break
        if not clang and root:
            for pattern in ("lib/llvm/bin", "llvm/bin", "bin"):
                for name in (f"clang++{suffix}", f"clang{suffix}"):
                    candidate = Path(root) / pattern / name
                    if is_file_safe(candidate):
                        clang = str(candidate)
                        break
                if clang:
                    break
        version = ""
        if root:
            try:
                version = Path(root, ".info", "version").read_text().strip().split("-")[0]
            except OSError:
                version = ""
        if not version:
            version = hip_version
        info.update(
            {
                "installed": bool(hipcc and root),
                "version": version,
                "hip_version": hip_version,
                "path": root,
                "hipcc": hipcc,
                "clang": clang,
            }
        )
        return info

    def find_nvcc(self) -> str:
        """Locate nvcc even when the GUI process PATH lacks /usr/local/cuda/bin."""
        nvcc = shutil.which("nvcc") or ""
        if nvcc:
            return nvcc
        candidates: list[str] = []
        for env_name in ("CUDA_HOME", "CUDA_PATH"):
            root = os.environ.get(env_name)
            if root:
                candidates.append(str(Path(root) / "bin" / "nvcc"))
        candidates.append("/usr/local/cuda/bin/nvcc")
        candidates.extend(sorted(glob.glob("/usr/local/cuda-*/bin/nvcc"), reverse=True))
        for candidate in candidates:
            if is_file_safe(candidate):
                return candidate
        return ""

    def cuda(self) -> dict:
        nvcc = self.find_nvcc()
        version = ""
        arch = ""
        if nvcc:
            import re

            self._prepend_env_path([Path(nvcc).parent])
            _rc, out = run([nvcc, "--version"], 10)
            match = re.search(r"release (\d+\.\d+)", out)
            if match:
                version = match.group(1)
        for gpu in self.nvidia_gpus():
            if gpu.get("arch"):
                arch = gpu["arch"]
                break
        return {"installed": bool(nvcc), "nvcc": nvcc, "version": version, "arch": arch}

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

    def tools(self) -> dict:
        tools = {}
        for name in self.tool_names():
            path = shutil.which(name) or ""
            version = ""
            if path and name != "cl":
                version = tool_version(path, ["--version"])
            tools[name] = {"path": path, "version": version}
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
