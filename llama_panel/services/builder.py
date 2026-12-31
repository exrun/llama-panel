"""构建编排：profile → CMake → 编译 → 安装 → 冒烟测试。"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import shutil
import stat
import sys
import tempfile
import time
import uuid
from pathlib import Path

from ..platform import current as current_platform
from ..platform.base import is_store_stub_path, version_numbers
from . import compat, config, detect, gitrepo, installs, rocm_support, toolchain, verification
from .tasks import Job, capture, run_command

DATA_DIR = Path(__file__).resolve().parent.parent / "data"

# 只有 CDNA 架构才有 MFMA；Vega / RDNA 必须关闭，否则会崩。
MFMA_ARCHS = {"gfx908", "gfx90a", "gfx940", "gfx942", "gfx950"}


class BuildError(RuntimeError):
    pass


def load_backends() -> dict:
    with open(DATA_DIR / "build_profiles.json", encoding="utf-8") as handle:
        return json.load(handle)["backends"]


def load_diagnostics() -> list:
    with open(DATA_DIR / "diagnostics.json", encoding="utf-8") as handle:
        return json.load(handle)["rules"]


def backend_label(backend: str) -> str:
    return load_backends().get(backend, {}).get("label", backend)


def platform_key(info: dict | None = None) -> str:
    return (info or {}).get("platform") or current_platform().key


def backend_supported(backend: str, info: dict | None = None) -> bool:
    allowed = load_backends().get(backend, {}).get("os")
    return not allowed or platform_key(info) in allowed


def _default_generator(info: dict) -> str:
    """Pick a CMake generator that works out of the box on this platform."""
    tools = info.get("tools") or {}
    key = platform_key(info)
    if key == "windows":
        # Ninja needs cl.exe in PATH (only true inside a VS developer prompt), so a GUI app
        # should default to the Visual Studio generator; it works as soon as our MSVC Build
        # Tools installer finishes and CMake locates VS via vswhere. Match the generator to the
        # installed Visual Studio version (17 2022, 18 2026, ...) instead of hardcoding 2022.
        if tools.get("ninja", {}).get("path") and tools.get("cl", {}).get("path"):
            return "Ninja"
        msvc = tools.get("msvc") or {}
        return str(msvc.get("generator") or "") or "Visual Studio 17 2022"
    if tools.get("ninja", {}).get("path"):
        return "Ninja"
    return "Unix Makefiles"


def is_multi_config(generator: str) -> bool:
    return (
        generator.startswith("Visual Studio")
        or generator.startswith("Xcode")
        or (generator == "Ninja Multi-Config")
    )


def _effective_generator(profile: dict, info: dict) -> str:
    """Return the profile's generator, or an installed Visual Studio generator if it is unusable.

    CUDA on Windows adds another constraint: nvcc only supports a subset of MSVC versions
    (Visual Studio 2026 / 18.x needs CUDA >= 13.2). If both VS 2026 and VS 2022 are installed
    and the detected CUDA is older, CUDA profiles switch to the VS 2022 generator instead of
    failing with "No CUDA toolset found".
    """
    generator = str(profile.get("generator") or "")
    if platform_key(info) != "windows" or not generator.startswith("Visual Studio"):
        return generator
    msvc = (info.get("tools") or {}).get("msvc") or {}
    available = [str(item) for item in (msvc.get("generators") or []) if item]
    if not available and msvc.get("generator"):
        available = [str(msvc["generator"])]
    if available and generator not in available:
        generator = available[0]
    if profile.get("backend") == "cuda" and (info.get("cuda") or {}).get("installed"):
        generator = compat.pick_generator_for_cuda(generator, info)
    if profile.get("backend") == "hip" and (info.get("tools") or {}).get("ninja", {}).get("path"):
        generator = "Ninja"
    return generator


def _add_msvc_utf8_option(env: dict, info: dict) -> None:
    """Tell cl.exe to read sources as UTF-8 on Windows (also for nvcc's CUDA host pass).

    llama.cpp only adds /utf-8 to C/CXX compiles; CUDA headers/sources contain UTF-8 characters,
    so cl.exe invoked by nvcc otherwise decodes them with the ANSI code page (cp936 on Chinese
    Windows) and floods the log with C4819 warnings. Options in the CL environment variable are
    applied to every cl.exe invocation.
    """
    if platform_key(info) != "windows":
        return
    flags = ""
    for key in list(env):
        if str(key).upper() == "CL":
            if not flags:
                flags = str(env[key] or "")
            if key != "CL":
                del env[key]
    lowered = flags.lower()
    if "/utf-8" in lowered or "/source-charset" in lowered:
        env["CL"] = flags
        return
    env["CL"] = f"{flags} /utf-8".strip()


def _windows_sdk_bin_dirs() -> list[str]:
    """Locate Windows SDK ``bin\\<version>\\<arch>`` dirs that ship mt.exe (newest first)."""
    roots: list[Path] = []
    seen: set[str] = set()

    def add_root(value) -> None:
        if not value:
            return
        root = Path(value)
        try:
            key = os.path.normcase(str(root).rstrip("\\/"))
        except (OSError, ValueError):
            return
        if key not in seen:
            seen.add(key)
            roots.append(root)

    try:
        from ..platform.windows import windows_sdk_roots

        for root in windows_sdk_roots():
            add_root(Path(root) / "bin")
    except Exception:  # noqa: BLE001 - fall back to env/Program Files scanning
        pass
    for env_name in ("WindowsSdkDir", "WindowsSdkDir_10", "WindowsKitsDir"):
        value = os.environ.get(env_name)
        if value:
            add_root(Path(os.path.expandvars(value)) / "bin")
    for env_name in ("ProgramFiles(x86)", "ProgramFiles"):
        value = os.environ.get(env_name)
        if value:
            add_root(Path(value) / "Windows Kits" / "10" / "bin")

    candidates: list[tuple[list[int], int, Path]] = []
    for root in roots:
        try:
            if not root.is_dir():
                continue
        except OSError:
            continue
        try:
            children = [child for child in root.iterdir() if child.is_dir()]
        except OSError:
            continue
        children.sort(key=lambda path: path.name, reverse=True)
        for child in children:
            for arch_rank, arch in enumerate(("x64", "x86")):
                candidate = child / arch
                if (candidate / "mt.exe").is_file():
                    candidates.append((version_numbers(child.name), arch_rank, candidate))
                    break
    candidates.sort(key=lambda item: (item[0], -item[1]), reverse=True)
    result: list[str] = []
    seen_paths: set[str] = set()
    for _version, _arch_rank, path in candidates:
        key = os.path.normcase(str(path))
        if key not in seen_paths:
            seen_paths.add(key)
            result.append(str(path))
    return result


def _prepend_windows_sdk_bin(env: dict, info: dict) -> None:
    """Clang/lld-link needs mt.exe from the Windows SDK to embed manifests.

    A GUI-launched process has no Developer Command Prompt environment, so the SDK's
    ``bin\\<version>\\x64`` directory is not on PATH.  clang itself finds headers/libs via
    the registry, but lld-link invokes ``mt.exe`` by name and fails with "unable to find
    mt.exe in PATH" without this.
    """
    if platform_key(info) != "windows":
        return
    extra = _windows_sdk_bin_dirs()
    if not extra:
        return
    path_value = str(env.get("PATH") or "")
    parts = path_value.split(os.pathsep) if path_value else []
    lowered = {part.lower() for part in parts}
    prepend = [path for path in extra if path.lower() not in lowered]
    if prepend:
        env["PATH"] = os.pathsep.join(prepend + parts)
    # Make the manifest tool discoverable for tools that read the variable directly.
    if not _env_has(env, "WindowsSdkVerBinPath"):
        env["WindowsSdkVerBinPath"] = extra[0]


def _apply_windows_cuda_env(env: dict, info: dict) -> None:
    """Pin CUDA_PATH and CUDA_PATH_V<major>_<minor> to the detected CUDA Toolkit.

    Visual Studio's CUDA build customizations (CUDA <ver>.props) derive CudaToolkitDir from
    $(CUDA_PATH_V<major>_<minor>) (e.g. CUDA_PATH_V13_5), not CUDA_PATH or CMake's
    CUDAToolkit_ROOT. Without the versioned variable MSBuild fails with
    "The CUDA Toolkit directory '' does not exist" even though CMake found the toolkit.
    """
    if platform_key(info) != "windows":
        return
    cuda = info.get("cuda") or {}
    if not isinstance(cuda, dict):
        return
    root = str(cuda.get("path") or "").strip().strip('"')
    if not root:
        nvcc = str(cuda.get("nvcc") or "").strip().strip('"')
        if nvcc and _looks_absolute(nvcc):
            root = str(Path(nvcc).parent.parent)
    if not root or not _looks_absolute(root):
        return
    match = re.match(r"(\d+)\.(\d+)", str(cuda.get("version") or ""))
    if not match:
        match = re.match(r"[vV]?(\d+)\.(\d+)", Path(root).name)
    _env_set(env, "CUDA_PATH", root, case_insensitive=True)
    if not match:
        return
    versioned = f"CUDA_PATH_V{match.group(1)}_{match.group(2)}"
    # Drop versioned entries from another toolkit so MSBuild and CMake agree on the same
    # installation on multi-CUDA machines.
    for key in [key for key in env if str(key).upper().startswith("CUDA_PATH_V") and key != versioned]:
        del env[key]
    _env_set(env, versioned, root, case_insensitive=True)


def _apply_windows_vulkan_env(env: dict, info: dict) -> None:
    """Pin VULKAN_SDK/VK_SDK_PATH to the SDK detected by the platform probe."""
    if platform_key(info) != "windows":
        return
    vulkan = info.get("vulkan") or {}
    if not isinstance(vulkan, dict):
        return
    sdk = str(vulkan.get("sdk") or "").strip().strip('"')
    if not sdk or not _looks_absolute(sdk):
        return
    _env_set(env, "VULKAN_SDK", sdk, case_insensitive=True)
    _env_set(env, "VK_SDK_PATH", sdk, case_insensitive=True)


def _cached_generator(build_dir: Path) -> str:
    cache = build_dir / "CMakeCache.txt"
    try:
        for line in cache.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.startswith("CMAKE_GENERATOR:INTERNAL="):
                return line.split("=", 1)[1].strip()
    except OSError:
        return ""
    return ""


def _cached_variable(build_dir: Path, name: str) -> str:
    cache = build_dir / "CMakeCache.txt"
    prefix = f"{name}:"
    try:
        for line in cache.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.startswith(prefix) and "=" in line:
                return line.split("=", 1)[1].strip()
    except OSError:
        return ""
    return ""


def _same_path(left: str, right: str) -> bool:
    def norm(value: str) -> str:
        text = str(value or "").strip().strip('"')
        return text.replace("\\", "/").rstrip("/").lower()

    return norm(left) == norm(right)


BUILD_FINGERPRINT_FILE = ".llama-panel-build.json"

_ARTIFACT_FILES = (
    "CMakeCache.txt",
    "build.ninja",
    "rules.ninja",
    ".ninja_deps",
    ".ninja_log",
    "compile_commands.json",
    "cmake_install.cmake",
    "CTestTestfile.cmake",
    "install_manifest.txt",
    BUILD_FINGERPRINT_FILE,
)
_ARTIFACT_DIRS = ("CMakeFiles", "bin", "lib", "Testing", "x64")
_ARTIFACT_PATTERNS = (
    ".ninja_*",
    "*.ninja",
    "*.sln",
    "*.slnx",
    "*.vcxproj",
    "*.vcxproj.filters",
    "*.vcxproj.user",
    "*.vcproj",
    "install_manifest_*.txt",
    "*.dir",
)


def _force_remove_readonly(func, target, _exc):
    try:
        os.chmod(target, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
    except OSError:
        pass
    try:
        func(target)
    except OSError:
        pass


def _remove_build_path(path: Path) -> str:
    """Remove a file/dir (readonly-safe, without following symlinks). Returns an error or ''."""
    path = Path(path)
    try:
        if path.is_symlink():
            path.unlink()
            return ""
        is_junction = getattr(path, "is_junction", None)
        if callable(is_junction) and is_junction():
            path.rmdir()
            return ""
    except OSError as exc:
        return f"{path}：{exc}"
    try:
        if path.is_dir():
            if sys.version_info >= (3, 12):
                shutil.rmtree(path, onexc=_force_remove_readonly)
            else:
                shutil.rmtree(path, onerror=_force_remove_readonly)
        else:
            try:
                os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
            except OSError:
                pass
            path.unlink()
    except OSError as exc:
        return f"{path}：{exc}"
    try:
        if path.exists() or path.is_symlink():
            return f"{path}：删除后仍然存在"
    except OSError as exc:
        return f"{path}：{exc}"
    return ""


def clear_build_artifacts(build_dir: Path) -> list[str]:
    """Delete known CMake/Ninja/Visual Studio build products inside ``build_dir``.

    Only top-level, known generated files/directories are removed; nothing outside
    ``build_dir`` is touched and a directory that looks like a source checkout is refused.
    Returns human-readable failure reasons (empty list means success).
    """
    build_dir = Path(build_dir)
    if not build_dir.is_dir():
        return []
    try:
        if (build_dir / ".git").exists() or (build_dir / "CMakeLists.txt").is_file():
            return [f"拒绝清理 {build_dir}：该目录看起来是源码目录而不是构建目录"]
    except OSError as exc:
        return [f"{build_dir}：无法检查目录：{exc}"]

    targets: list[Path] = []
    seen: set[Path] = set()

    def add(target: Path) -> None:
        if target not in seen:
            seen.add(target)
            targets.append(target)

    for name in _ARTIFACT_FILES:
        target = build_dir / name
        try:
            if target.exists() or target.is_symlink():
                add(target)
        except OSError as exc:
            return [f"{target}：{exc}"]
    for name in _ARTIFACT_DIRS:
        target = build_dir / name
        try:
            if target.is_dir() or target.is_symlink():
                add(target)
        except OSError:
            continue
    try:
        children = list(build_dir.iterdir())
    except OSError as exc:
        return [f"{build_dir}：无法列出目录：{exc}"]
    for child in children:
        if child in seen:
            continue
        name = child.name.lower()
        matched = any(fnmatch.fnmatch(name, pattern.lower()) for pattern in _ARTIFACT_PATTERNS)
        if matched:
            add(child)

    errors: list[str] = []
    for target in targets:
        reason = _remove_build_path(target)
        if reason:
            errors.append(reason)
    return errors


def _clear_generator_cache(build_dir: Path) -> bool:
    """Delete CMakeCache.txt/CMakeFiles — CMake refuses to reuse a cache made by another generator."""
    build_dir = Path(build_dir)
    cache = build_dir / "CMakeCache.txt"
    if not cache.is_file():
        return False
    errors = clear_build_artifacts(build_dir)
    if errors:
        return False
    return not cache.exists()


def _is_secret_key(name: str) -> bool:
    return bool(
        re.search(
            r"(TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|API_KEY|ACCESS_KEY|PRIVATE_KEY|COOKIE|AUTH)",
            str(name or ""),
            re.I,
        )
    )


def _tool_snapshot(info: dict) -> dict:
    """JSON-safe summary of detected tools (paths + versions)."""
    tools = info.get("tools") or {}
    snapshot: dict = {}
    for name in (
        "cmake",
        "ninja",
        "git",
        "make",
        "cc",
        "c++",
        "gcc",
        "g++",
        "clang",
        "clang++",
        "cl",
        "msvc",
        "vswhere",
        "python3",
        "pkg-config",
    ):
        entry = tools.get(name)
        if not isinstance(entry, dict):
            continue
        path = str(entry.get("path") or "")
        version = str(entry.get("version") or "")
        if path or version:
            snapshot[name] = {"path": path, "version": version}
    rocm = info.get("rocm") or {}
    if isinstance(rocm, dict) and rocm:
        snapshot["rocm"] = {
            key: rocm.get(key, "")
            for key in ("version", "path", "clang", "clang_c", "clang_major", "compat_stl")
        }
    cuda = info.get("cuda") or {}
    if isinstance(cuda, dict) and cuda:
        snapshot["cuda"] = {key: cuda.get(key, "") for key in ("version", "path", "nvcc", "arch")}
    vulkan = info.get("vulkan") or {}
    if isinstance(vulkan, dict) and (vulkan.get("sdk") or vulkan.get("glslc") or vulkan.get("available")):
        snapshot["vulkan"] = {
            key: vulkan.get(key, "") for key in ("sdk", "glslc", "headers", "loader", "available")
        }
    return snapshot


def _fingerprint_variables(variables: dict) -> dict:
    result: dict = {}
    for key, value in sorted((str(k), str(v)) for k, v in variables.items()):
        if _is_secret_key(key):
            result[key] = "sha256:" + hashlib.sha256(value.encode("utf-8")).hexdigest()
        else:
            result[key] = value
    return result


def build_fingerprint(
    profile: dict,
    info: dict,
    generator: str,
    variables: dict,
    repo_path: str = "",
) -> dict:
    """Stable fingerprint of everything that invalidates an existing CMake build tree."""
    data = {
        "schema": 1,
        "platform": platform_key(info),
        "profile_id": str(profile.get("id") or ""),
        "backend": str(profile.get("backend") or ""),
        "arch": str(profile.get("arch") or ""),
        "native": bool(profile.get("native", True)),
        "repo_path": str(repo_path or ""),
        "generator": str(generator or ""),
        "variables": _fingerprint_variables(variables),
        "tools": _tool_snapshot(info),
    }
    payload = json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    data["fingerprint"] = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return data


def _fingerprint_changes(old: dict, new: dict) -> list[str]:
    changes: list[str] = []
    for key in ("platform", "backend", "arch", "native", "generator", "repo_path"):
        if old.get(key) != new.get(key):
            changes.append(f"{key}: {old.get(key)!r} → {new.get(key)!r}")
    old_vars = old.get("variables") or {}
    new_vars = new.get("variables") or {}
    for key in sorted(set(old_vars) | set(new_vars)):
        if old_vars.get(key) != new_vars.get(key):
            changes.append(f"变量 {key} 已变化")
    old_tools = old.get("tools") or {}
    new_tools = new.get("tools") or {}
    for name in sorted(set(old_tools) | set(new_tools)):
        if old_tools.get(name) != new_tools.get(name):
            changes.append(f"工具 {name} 已变化")
    return changes


def _read_build_fingerprint(build_dir: Path) -> dict:
    path = Path(build_dir) / BUILD_FINGERPRINT_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_build_fingerprint(build_dir: Path, fingerprint: dict) -> None:
    path = Path(build_dir) / BUILD_FINGERPRINT_FILE
    try:
        config.atomic_write_json(path, fingerprint)
    except (OSError, ValueError) as exc:
        raise BuildError(f"写入构建指纹失败：{path}：{exc}") from exc


def default_generator_for_backend(backend: str, info: dict) -> str:
    """Default CMake generator for a backend on this machine."""
    generator = _default_generator(info)
    if backend == "cuda":
        # CUDA 13.1 (and older) cannot use VS 2026 (18.x); pick VS 2022 when both are present.
        generator = compat.pick_generator_for_cuda(generator, info)
    elif backend == "hip" and platform_key(info) == "windows":
        # Windows HIP builds compile .cu sources as C++ with ROCm clang++ (see
        # ggml-hip/CMakeLists.txt); the Visual Studio generator only accepts MSVC/clang-cl,
        # so HIP profiles need Ninja.
        if (info.get("tools") or {}).get("ninja", {}).get("path"):
            generator = "Ninja"
    return generator


def make_profile(repo: dict, backend: str, arch: str, info: dict) -> dict:
    suffix = f"{backend}-{arch}" if arch else backend
    generator = default_generator_for_backend(backend, info)
    threads = int((info.get("cpu") or {}).get("threads") or os.cpu_count() or 1)
    return {
        "id": config.new_id("pf"),
        "name": f"{backend_label(backend)} {arch}".strip(),
        "repo_id": repo["id"],
        "backend": backend,
        "arch": arch,
        "build_dir": str(Path(repo["path"]) / f"build-panel-{suffix}"),
        "generator": generator,
        "jobs": min(threads, 16),
        "native": True,
        "cmake_vars": {},
        "env": {},
        "last_build": None,
    }


def default_profiles(repo: dict, info: dict) -> list[dict]:
    profiles = []
    arch = detect.amd_arch(info)
    rocm = info.get("rocm") or {}
    if arch and rocm.get("installed") and backend_supported("hip", info):
        profiles.append(make_profile(repo, "hip", arch, info))
    cuda = info.get("cuda") or {}
    gpus = info.get("gpus") or []
    has_nvidia = any(gpu.get("vendor") == "nvidia" for gpu in gpus)
    gpu_backend_added = False
    # Offer a CUDA profile whenever an NVIDIA GPU is present, even before nvcc is installed:
    # clicking "Build & Install" then prompts to install the CUDA Toolkit automatically.
    if backend_supported("cuda", info) and (cuda.get("installed") or has_nvidia):
        cuda_arch = cuda.get("arch") or next(
            (gpu.get("arch", "") for gpu in gpus if gpu.get("vendor") == "nvidia" and gpu.get("arch")),
            "",
        )
        profiles.append(make_profile(repo, "cuda", cuda_arch, info))
        gpu_backend_added = True
    vulkan = info.get("vulkan") or {}
    if vulkan.get("available") and backend_supported("vulkan", info):
        profiles.append(make_profile(repo, "vulkan", "", info))
        gpu_backend_added = True
    elif (
        not gpu_backend_added
        and gpus
        and platform_key(info) != "darwin"
        and backend_supported("vulkan", info)
    ):
        # Non-NVIDIA (or NVIDIA without CUDA support) GPU: offer Vulkan; build will prompt to
        # install the Vulkan SDK / glslc. macOS uses Metal, not Vulkan, by default.
        profiles.append(make_profile(repo, "vulkan", "", info))
        gpu_backend_added = True
    if platform_key(info) == "darwin" and backend_supported("metal", info):
        profiles.append(make_profile(repo, "metal", "", info))
    profiles.append(make_profile(repo, "cpu", "", info))
    return profiles


def hip_plan(profile: dict, info: dict) -> dict:
    """Resolve the ROCm build target for a HIP profile (known arch, fallback or blocked)."""
    rocm = info.get("rocm") or {}
    return rocm_support.build_target(
        str(profile.get("arch") or ""),
        str(rocm.get("version") or ""),
        platform_key(info),
        rocm=rocm,
    )


def runtime_env(profile: dict, info: dict) -> dict:
    """Environment variables a built install needs at runtime (e.g. HSA override for gfx806)."""
    if profile.get("backend") != "hip":
        return {}
    return dict(hip_plan(profile, info).get("runtime_env") or {})


# Environment variables kept for a GUI-launched build on Windows. Dropping the whole
# environment breaks MSVC/SDK tools (INCLUDE/LIB/WindowsSdkDir/...) and proxies/CA bundles.
_WINDOWS_ENV_KEEP = frozenset(
    key.upper()
    for key in (
        # Windows / user basics
        "SystemRoot",
        "windir",
        "SystemDrive",
        "ComSpec",
        "OS",
        "PATHEXT",
        "NUMBER_OF_PROCESSORS",
        "PROCESSOR_ARCHITECTURE",
        "PROCESSOR_IDENTIFIER",
        "TEMP",
        "TMP",
        "USERPROFILE",
        "USERNAME",
        "USERDOMAIN",
        "HOMEDRIVE",
        "HOMEPATH",
        "ALLUSERSPROFILE",
        "PUBLIC",
        "ProgramFiles",
        "ProgramFiles(x86)",
        "ProgramData",
        "APPDATA",
        "LOCALAPPDATA",
        "CommonProgramFiles",
        "CommonProgramFiles(x86)",
        "CommonProgramW6432",
        "ProgramW6432",
        "SESSIONNAME",
        "LOGONSERVER",
        "PSModulePath",
        "PATH",
        # MSVC / Windows SDK / Visual Studio
        "INCLUDE",
        "LIB",
        "LIBPATH",
        "CL",
        "_CL_",
        "Platform",
        "CommandPromptType",
        "VCINSTALLDIR",
        "VSINSTALLDIR",
        "VCToolsInstallDir",
        "VCToolsVersion",
        "VisualStudioVersion",
        "DevEnvDir",
        "FrameworkDir",
        "FrameworkVersion",
        "Framework35Version",
        "MSBuildSDKsPath",
        "MSBuildExtensionsPath",
        "WindowsSdkDir",
        "WindowsSdkDir_10",
        "WindowsSdkVerBinPath",
        "WindowsSDKVersion",
        "WindowsSDKLibVersion",
        "WindowsKitsDir",
        "KitsRoot10",
        "UniversalCRTSdkDir",
        "UCRTVersion",
        "UCRTContentRoot",
        "ExtensionSDKs",
        "OneCoreTargetRoot",
        "OneCoreSDKLocation",
        "VCIDEInstallDir",
        # proxy / CA / git
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "FTP_PROXY",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "REQUESTS_CA_BUNDLE",
        "CURL_CA_BUNDLE",
        "NODE_EXTRA_CA_CERTS",
        "GIT_SSL_CAINFO",
        "GIT_SSL_NO_VERIFY",
        "GCM_INTERACTIVE",
        "GIT_TERMINAL_PROMPT",
        # CMake hints some tools rely on (e.g. Homebrew/prefix paths)
        "CMAKE_PREFIX_PATH",
        # GPU SDK hints
        "CUDA_PATH",
        "CUDA_HOME",
        "HIP_PATH",
        "ROCM_PATH",
        "HIP_CLANG_PATH",
        "VULKAN_SDK",
        "VK_SDK_PATH",
    )
)
_WINDOWS_ENV_PREFIX_KEEP = (
    "VS",
    "VC",
    "MSVC",
    "WINDOWS",
    "UCRT",
    "FRAMEWORK",
    "EXTENSIONSDK",
    "MSBUILD",
    "DEVENV",
    "WINSDK",
    "ONECORE",
    "VCTOOLS",
    "CUDA_PATH_V",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
)

# Keys that profile.env must never replace wholesale. PATH is merged instead.
_ENV_PROTECTED_KEYS = frozenset(
    key.upper()
    for key in (
        "PATH",
        "CL",
        "_CL_",
        "INCLUDE",
        "LIB",
        "LIBPATH",
        "SystemRoot",
        "windir",
        "SystemDrive",
        "ComSpec",
        "TEMP",
        "TMP",
        "USERPROFILE",
        "APPDATA",
        "LOCALAPPDATA",
        "ProgramFiles",
        "ProgramFiles(x86)",
        "ProgramData",
        "HIP_PATH",
        "ROCM_PATH",
        "WindowsSdkVerBinPath",
        "WindowsSdkDir",
        "VSINSTALLDIR",
        "VCINSTALLDIR",
        "VCToolsInstallDir",
    )
)

_ENV_SNAPSHOT_KEYS = (
    "VSLANG",
    "CL",
    "CUDA_PATH",
    "VULKAN_SDK",
    "VK_SDK_PATH",
    "HIP_PATH",
    "ROCM_PATH",
    "HSA_OVERRIDE_GFX_VERSION",
    "WindowsSdkVerBinPath",
    "WindowsSdkDir",
    "WindowsSDKVersion",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "REQUESTS_CA_BUNDLE",
    "CURL_CA_BUNDLE",
    "GIT_SSL_CAINFO",
)

_WINDOWS_ABS_RE = re.compile(r"^[A-Za-z]:[\\/]|^\\\\")
_URL_CRED_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^/@\s]+)@")


def _keep_windows_env_key(key: str) -> bool:
    upper = str(key).upper()
    if upper in _WINDOWS_ENV_KEEP:
        return True
    return any(upper.startswith(prefix) for prefix in _WINDOWS_ENV_PREFIX_KEEP)


def _env_has(env: dict, name: str) -> bool:
    lowered = name.lower()
    return any(str(key).lower() == lowered for key in env)


def _env_get(env: dict, name: str) -> str:
    if name in env:
        return str(env[name])
    lowered = name.lower()
    for key, value in env.items():
        if str(key).lower() == lowered:
            return str(value)
    return ""


def _env_set(env: dict, name: str, value: str, case_insensitive: bool = True) -> None:
    if case_insensitive:
        for key in [key for key in env if str(key).lower() == name.lower() and key != name]:
            del env[key]
    env[name] = value


def _env_take_path(env: dict, is_windows: bool) -> str:
    keys = [key for key in env if (str(key).upper() == "PATH" if is_windows else key == "PATH")]
    value = ""
    for key in keys:
        if not value:
            value = str(env[key] or "")
        del env[key]
    return value


def _split_path_list(value: str) -> list[str]:
    parts: list[str] = []
    for part in str(value or "").split(os.pathsep):
        text = part.strip().strip('"')
        if text:
            parts.append(text)
    return parts


def _path_key(entry: str) -> str:
    return os.path.normcase(os.path.normpath(str(entry).strip().strip('"')))


def _organize_path(base_path: str, prepend: list[str], user_fragments: list[str]) -> str:
    """Tool dirs + user fragments first, system PATH next, Store aliases moved to the end."""
    ordered: list[str] = []
    seen: set[str] = set()
    store_entries: list[str] = []
    store_seen: set[str] = set()

    def add(entry: str) -> None:
        text = str(entry or "").strip().strip('"')
        if not text:
            return
        key = _path_key(text)
        if key in seen:
            return
        seen.add(key)
        ordered.append(text)

    def add_store(entry: str) -> None:
        text = str(entry or "").strip().strip('"')
        if not text:
            return
        key = _path_key(text)
        if key in seen or key in store_seen:
            return
        store_seen.add(key)
        store_entries.append(text)

    for entry in prepend:
        add(entry)
    for entry in user_fragments:
        if is_store_stub_path(entry):
            add_store(entry)
        else:
            add(entry)
    for entry in _split_path_list(base_path):
        if is_store_stub_path(entry):
            add_store(entry)
        else:
            add(entry)
    for entry in store_entries:
        add(entry)
    return os.pathsep.join(ordered)


def _looks_absolute(path: str) -> bool:
    text = str(path or "").strip().strip('"')
    if not text:
        return False
    return os.path.isabs(text) or bool(_WINDOWS_ABS_RE.match(text))


def _tool_bin_dirs(info: dict) -> list[str]:
    """Absolute bin directories of the tools discovered by the environment probe."""
    tools = info.get("tools") or {}
    dirs: list[str] = []

    def add_file(path: str) -> None:
        text = str(path or "").strip().strip('"')
        if not text or not _looks_absolute(text):
            return
        candidate = Path(text)
        try:
            parent = candidate if candidate.is_dir() else candidate.parent
        except OSError:
            parent = candidate.parent
        if str(parent) not in ("", "."):
            dirs.append(str(parent))

    def add_dir(path: str) -> None:
        text = str(path or "").strip().strip('"')
        if text and _looks_absolute(text):
            dirs.append(text)

    for name in (
        "cmake",
        "ninja",
        "git",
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
    ):
        entry = tools.get(name) or {}
        if isinstance(entry, dict):
            add_file(str(entry.get("path") or ""))
    msvc = tools.get("msvc") or {}
    if isinstance(msvc, dict):
        add_file(str(msvc.get("path") or ""))
    rocm = info.get("rocm") or {}
    if isinstance(rocm, dict):
        for key in ("clang", "clang_c", "hipcc", "hipconfig"):
            add_file(str(rocm.get(key) or ""))
        rocm_path = str(rocm.get("path") or "")
        if rocm_path and _looks_absolute(rocm_path):
            add_dir(str(Path(rocm_path) / "bin"))
            add_dir(str(Path(rocm_path) / "hip" / "bin"))
    cuda = info.get("cuda") or {}
    if isinstance(cuda, dict):
        add_file(str(cuda.get("nvcc") or ""))
        cuda_path = str(cuda.get("path") or "")
        if cuda_path and _looks_absolute(cuda_path):
            add_dir(str(Path(cuda_path) / "bin"))
    vulkan = info.get("vulkan") or {}
    if isinstance(vulkan, dict):
        add_file(str(vulkan.get("glslc") or ""))
    if platform_key(info) == "windows":
        dirs.extend(_windows_sdk_bin_dirs())
    return dirs


def env_protection_warnings(profile: dict) -> list[str]:
    """Warnings for profile.env keys the build environment will not let it replace."""
    warnings: list[str] = []
    for key in profile.get("env") or {}:
        text = str(key).strip()
        if not text:
            continue
        upper = text.upper()
        if upper == "PATH":
            warnings.append(f"profile.env 的 {text} 已合并进受管 PATH（不会整体替换构建环境）")
        elif upper in _ENV_PROTECTED_KEYS:
            warnings.append(f"忽略 profile.env 中受保护的变量 {text}（由构建环境托管）")
    return warnings


def build_env(profile: dict, info: dict, base_env: dict | None = None) -> dict:
    """Build a controlled configure/build environment.

    Keeps the system/user variables MSVC/SDK/proxies need, prepends the absolute bin dirs
    of the tools we detected, pushes Store alias dirs (WindowsApps) to the end of PATH and
    merges profile.env without letting it replace PATH/CL/INCLUDE/... wholesale.
    """
    is_windows = platform_key(info) == "windows"
    source = os.environ if base_env is None else base_env
    if is_windows:
        env = {str(key): str(value) for key, value in source.items() if _keep_windows_env_key(key)}
    else:
        env = {str(key): str(value) for key, value in source.items()}

    system_path = _env_take_path(env, is_windows)
    user_fragments: list[str] = []
    for key, value in (profile.get("env") or {}).items():
        if value is None:
            continue
        name = str(key).strip()
        if not name:
            continue
        upper = name.upper()
        if upper == "PATH":
            user_fragments.extend(_split_path_list(str(value)))
            continue
        if upper in _ENV_PROTECTED_KEYS:
            continue
        _env_set(env, name, str(value), case_insensitive=is_windows)

    env_path = _organize_path(system_path, _tool_bin_dirs(info), user_fragments)
    if not env_path and not is_windows:
        env_path = os.pathsep.join(["/usr/local/bin", "/usr/bin", "/bin"])
    if env_path:
        env["PATH"] = env_path
    if is_windows and not _env_has(env, "VSLANG"):
        env["VSLANG"] = "1033"
    _add_msvc_utf8_option(env, info)
    if is_windows:
        _prepend_windows_sdk_bin(env, info)
        _apply_windows_cuda_env(env, info)
        _apply_windows_vulkan_env(env, info)

    if profile.get("backend") == "hip":
        rocm_path = str((info.get("rocm") or {}).get("path") or "")
        if rocm_path:
            _env_set(env, "HIP_PATH", rocm_path)
            _env_set(env, "ROCM_PATH", rocm_path)
            rocm_bin = str(Path(rocm_path) / "bin")
            parts = _split_path_list(_env_get(env, "PATH"))
            if _path_key(rocm_bin) not in {_path_key(part) for part in parts}:
                env["PATH"] = os.pathsep.join([rocm_bin, *parts]) if parts else rocm_bin
    for name, value in runtime_env(profile, info).items():
        if not _env_has(env, str(name)):
            _env_set(env, str(name), str(value))
    return env


def _sanitize_env_value(name: str, value: str) -> str:
    text = str(value if value is not None else "")
    if _is_secret_key(name):
        return "***"
    if "://" in text and "@" in text:
        text = _URL_CRED_RE.sub(r"\1***@", text)
    return text


def env_snapshot(env: dict) -> dict:
    """Redacted snapshot of the build environment (no tokens/passwords)."""
    snapshot: dict = {}
    for name in _ENV_SNAPSHOT_KEYS:
        value = _env_get(env, name)
        if value:
            snapshot[name] = _sanitize_env_value(name, value)
    for key in sorted(env):
        upper = str(key).upper()
        if upper.startswith("CUDA_PATH_V") and upper not in snapshot:
            value = str(env[key] or "")
            if value:
                snapshot[str(key)] = _sanitize_env_value(str(key), value)
    parts = _split_path_list(_env_get(env, "PATH"))
    snapshot["PATH_entries"] = len(parts)
    snapshot["PATH_head"] = parts[:8]
    snapshot["store_aliases_at_end"] = bool(parts and is_store_stub_path(parts[-1]))
    return snapshot


def build_snapshot(
    profile: dict,
    info: dict,
    generator: str,
    variables: dict,
    env: dict,
    commit: str = "",
    build_id: str = "",
    repo_path: str = "",
) -> dict:
    """Reproducibility snapshot recorded in the build log and install manifest."""
    key_variables: dict = {}
    for key, value in sorted((str(k), str(v)) for k, v in (variables or {}).items()):
        if _is_secret_key(key):
            key_variables[key] = "***"
        else:
            key_variables[key] = value
    return {
        "build_id": str(build_id or ""),
        "commit": str(commit or ""),
        "profile": {
            "id": str(profile.get("id") or ""),
            "name": str(profile.get("name") or ""),
            "backend": str(profile.get("backend") or ""),
            "arch": str(profile.get("arch") or ""),
            "native": bool(profile.get("native", True)),
            "jobs": profile.get("jobs"),
        },
        "repo_path": str(repo_path or ""),
        "platform": platform_key(info),
        "generator": str(generator or ""),
        "tools": _tool_snapshot(info),
        "variables": key_variables,
        "env": env_snapshot(env or {}),
    }


def _format_snapshot_lines(snapshot: dict) -> list[str]:
    lines: list[str] = []
    lines.append(f"生成器：{snapshot.get('generator') or '(CMake 默认)'}")
    prof = snapshot.get("profile") or {}
    commit = str(snapshot.get("commit") or "")
    lines.append(
        f"配置：{prof.get('name', '')} · {prof.get('backend', '')} {prof.get('arch', '')} · "
        f"build_id={snapshot.get('build_id', '')} · commit={commit[:12] or 'unknown'}"
    )
    tools = snapshot.get("tools") or {}
    for name in ("cmake", "ninja", "cl", "clang", "clang++", "gcc", "git", "msvc"):
        entry = tools.get(name)
        if isinstance(entry, dict) and (entry.get("path") or entry.get("version")):
            lines.append(f"工具 {name}：{entry.get('path', '')}（{entry.get('version', '') or '版本未知'}）")
    rocm = tools.get("rocm") or {}
    if isinstance(rocm, dict) and (rocm.get("version") or rocm.get("clang")):
        lines.append(f"ROCm：{rocm.get('version', '')} · clang={rocm.get('clang', '')}")
    cuda = tools.get("cuda") or {}
    if isinstance(cuda, dict) and (cuda.get("version") or cuda.get("nvcc")):
        lines.append(f"CUDA：{cuda.get('version', '')} · nvcc={cuda.get('nvcc', '')}")
    env = snapshot.get("env") or {}
    if env:
        pairs: list[str] = []
        for key in sorted(env):
            value = env[key]
            if isinstance(value, dict):
                pairs.append(f"{key}={json.dumps(value, ensure_ascii=False, sort_keys=True)}")
            elif isinstance(value, list):
                pairs.append(f"{key}={json.dumps(value, ensure_ascii=False)}")
            else:
                pairs.append(f"{key}={value}")
        lines.append("环境快照：" + "；".join(pairs))
    return lines


# Compatibility header for ROCm < 6.3 SDKs that do not ship <hip/hip_fp8.h>. Current
# llama.cpp only includes it in vendors/hip.h and uses the conversion helper for NVFP4
# scales; the software E4M3 decode below is enough for gfx803 (no FP8 hardware).
_HIP_FP8_SHIM = """#pragma once
#ifndef LP_HIP_FP8_SHIM_H
#define LP_HIP_FP8_SHIM_H
#include <hip/hip_fp16.h>
#include <hip/hip_runtime_api.h>
#ifndef __shfl_sync
#define __shfl_sync(mask, var, lane, width) __shfl((var), (lane), (width))
#endif
#ifndef __shfl_up_sync
#define __shfl_up_sync(mask, var, delta, width) __shfl_up((var), (delta), (width))
#endif
#ifndef __shfl_xor_sync
#define __shfl_xor_sync(mask, var, lane, width) __shfl_xor((var), (lane), (width))
#endif
#ifndef __ballot_sync
#define __ballot_sync(mask, pred) __ballot((pred))
#endif
#ifndef __all_sync
#define __all_sync(mask, pred) __all((pred))
#endif
#ifndef __any_sync
#define __any_sync(mask, pred) __any((pred))
#endif
static inline hipError_t hipStreamWaitEvent(hipStream_t stream, hipEvent_t event) {
    return ::hipStreamWaitEvent(stream, event, 0);
}
struct __hip_fp8_e4m3 { unsigned char __x; };
struct __hip_fp8_e5m2 { unsigned char __x; };
typedef unsigned short __nv_fp8x2_storage_t;
typedef int __nv_fp8_interpretation_t;
#define __NV_E4M3 0
#define __NV_E5M2 1
static __device__ __forceinline__ float lp_fp8_e4m3_to_float(unsigned char b) {
    const unsigned int sign = (b & 0x80u) ? 0x80000000u : 0u;
    const unsigned int mag = b & 0x7Fu;
    if (mag == 0x7Fu) {
        return __builtin_nanf("");
    }
    unsigned int bits;
    const unsigned int e = mag >> 3;
    const unsigned int m = mag & 7u;
    if (e == 0) {
        if (m == 0) {
            bits = 0;
        } else {
            const float f = (float) m * (1.0f / 512.0f);
            return sign ? -f : f;
        }
    } else {
        bits = ((e + 120u) << 23) | (m << 20);
    }
    const unsigned int u = sign | bits;
    return *reinterpret_cast<const float *>(&u);
}
static __device__ __forceinline__ __half2_raw __nv_cvt_fp8x2_to_halfraw2(__nv_fp8x2_storage_t x, __nv_fp8_interpretation_t) {
    const __half2 h = __floats2half2_rn(lp_fp8_e4m3_to_float((unsigned char)(x & 0xFFu)),
                                         lp_fp8_e4m3_to_float((unsigned char)(x >> 8)));
    return static_cast<__half2_raw>(h);
}
#endif
"""

# ROCm 5.7's <hip/hip_bf16.h> defines a plain POD __hip_bfloat16 without conversion
# operators, while current llama.cpp expects the CUDA-style class (and ROCm 5.7 already
# ships it as hip_bfloat16 in <hip/hip_bfloat16.h>). Shadow the header so nv_bfloat16 gets
# the class with float conversions/operators.
_HIP_BF16_SHIM = """#pragma once
#ifndef LP_HIP_BF16_SHIM_H
#define LP_HIP_BF16_SHIM_H
#include <hip/hip_runtime.h>
#include <hip/hip_bfloat16.h>
typedef hip_bfloat16 __hip_bfloat16;
struct __hip_bfloat162 {
    __hip_bfloat16 x;
    __hip_bfloat16 y;
};
static __host__ __device__ __forceinline__ float __bfloat162float(__hip_bfloat16 a) {
    return static_cast<float>(a);
}
static __host__ __device__ __forceinline__ __hip_bfloat16 __float2bfloat16(float f) {
    return __hip_bfloat16(f);
}
static __host__ __device__ __forceinline__ float2 __bfloat1622float2(const __hip_bfloat162 a) {
    return make_float2(static_cast<float>(a.x), static_cast<float>(a.y));
}
static __host__ __device__ __forceinline__ __hip_bfloat16 __low2bfloat16(const __hip_bfloat162 a) {
    return a.x;
}
static __host__ __device__ __forceinline__ __hip_bfloat16 __high2bfloat16(const __hip_bfloat162 a) {
    return a.y;
}
static __host__ __device__ __forceinline__ __hip_bfloat162 __float22bfloat162_rn(const float2 a) {
    __hip_bfloat162 r;
    r.x = __hip_bfloat16(a.x);
    r.y = __hip_bfloat16(a.y);
    return r;
}
#endif
"""

_LEGACY_HIP_VERSION_CMAKE = """set(PACKAGE_VERSION "{version}")
set(PACKAGE_VERSION_COMPATIBLE TRUE)
set(PACKAGE_VERSION_EXACT FALSE)
if(PACKAGE_FIND_VERSION)
  if(PACKAGE_FIND_VERSION VERSION_GREATER PACKAGE_VERSION)
    set(PACKAGE_VERSION_COMPATIBLE FALSE)
  endif()
endif()
"""


def _cmake_flag_path(value: str) -> str:
    """Quote a filesystem path so CMake flags parsing keeps spaces in one argument."""
    text = str(value).replace("\\", "/")
    return '"' + text.replace('"', '\\"') + '"'


def _write_text_if_changed(path: Path, text: str) -> None:
    try:
        if path.is_file() and path.read_text(encoding="utf-8", errors="ignore") == text:
            return
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _is_risky_python_path(path: str) -> bool:
    """True for WindowsApps aliases and reparse points that must not be executed."""
    if not path:
        return True
    try:
        parts = [part.lower() for part in Path(path).parts]
    except (OSError, ValueError):
        return True
    if "windowsapps" in parts:
        return True
    if os.name != "nt":
        return False
    try:
        info = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(info.st_mode):
        return True
    attrs = int(getattr(info, "st_file_attributes", 0) or 0)
    return bool(attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def _py_launcher_candidates() -> list[str]:
    """Python executables reported by the Windows ``py -0p`` launcher."""
    if os.name != "nt":
        return []
    launchers: list[str] = []
    seen_launchers: set[str] = set()

    def add_launcher(path: Path) -> None:
        try:
            if not path.is_file() or _is_risky_python_path(str(path)):
                return
            key = os.path.normcase(os.path.abspath(str(path)))
        except OSError:
            return
        if key not in seen_launchers:
            seen_launchers.add(key)
            launchers.append(str(path))

    for entry in str(os.environ.get("PATH") or "").split(os.pathsep):
        folder = entry.strip().strip('"')
        if folder:
            add_launcher(Path(folder) / "py.exe")
    windir = os.environ.get("WINDIR") or os.environ.get("SystemRoot") or ""
    if windir:
        add_launcher(Path(windir) / "py.exe")

    found: list[str] = []
    for launcher in launchers:
        rc, output = capture([launcher, "-0p"], timeout=5)
        if rc != 0:
            continue
        for line in output.splitlines():
            match = re.search(r"([A-Za-z]:\\.*?\.exe)\s*$", line.strip())
            if match:
                found.append(match.group(1))
    return found


def _registry_python_candidates() -> list[str]:
    r"""Python executables registered in ``HK*\Software\Python\PythonCore``."""
    if os.name != "nt":
        return []
    try:
        import winreg
    except ImportError:
        return []
    found: list[str] = []
    base = r"Software\Python\PythonCore"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(hive, base, 0, winreg.KEY_READ | view) as root:
                    versions: list[str] = []
                    index = 0
                    while True:
                        try:
                            versions.append(winreg.EnumKey(root, index))
                        except OSError:
                            break
                        index += 1
            except OSError:
                continue
            for version in sorted(versions, reverse=True):
                subkey = f"{base}\\{version}\\InstallPath"
                try:
                    with winreg.OpenKey(hive, subkey, 0, winreg.KEY_READ | view) as key:
                        for name in ("ExecutablePath", ""):
                            try:
                                value, _ = winreg.QueryValueEx(key, name)
                            except OSError:
                                continue
                            if not isinstance(value, str) or not value:
                                continue
                            exe = value if name else str(Path(value) / "python.exe")
                            if Path(exe).is_file():
                                found.append(exe)
                except OSError:
                    continue
    return found


def _common_python_candidates() -> list[str]:
    """Well-known Python install locations that may not be on PATH."""
    found: list[str] = []
    if os.name == "nt":
        roots: list[Path] = []
        for env_name, tail in (
            ("LOCALAPPDATA", Path("Programs") / "Python"),
            ("ProgramFiles", Path()),
            ("ProgramFiles(x86)", Path()),
        ):
            value = os.environ.get(env_name)
            if value:
                roots.append(Path(value) / tail)
        for root in roots:
            try:
                entries = sorted(root.glob("Python3*"), reverse=True)
            except OSError:
                continue
            for entry in entries:
                exe = entry / "python.exe"
                try:
                    if exe.is_file():
                        found.append(str(exe))
                except OSError:
                    continue
    else:
        for exe in (
            "/usr/bin/python3",
            "/usr/local/bin/python3",
            "/opt/homebrew/bin/python3",
            "/usr/bin/python",
        ):
            if Path(exe).is_file():
                found.append(exe)
    return found


def _python_candidates() -> list[str]:
    """Ordered Python executables to try for the HIP compiler launcher.

    On Windows a project launched from Explorer often has the user's
    ``...\\Microsoft\\WindowsApps`` directory *before* the real Python entries in
    PATH.  Those entries are Microsoft Store app execution aliases (reparse points
    that exit with 9009), not interpreters; they are filtered out before any process
    is spawned.  Every remaining candidate is verified by actually running it.
    """
    candidates: list[str] = []
    seen: set[str] = set()

    def add(path: str) -> None:
        if _is_risky_python_path(path):
            return
        try:
            key = os.path.normcase(os.path.abspath(path))
        except OSError:
            return
        if key in seen:
            return
        seen.add(key)
        candidates.append(path)

    exe = str(sys.executable or "")
    if exe and Path(exe).name.lower().startswith("python"):
        add(exe)

    if os.name == "nt":
        names = ("python.exe", "python3.exe", "py.exe")
    else:
        names = ("python", "python3", "py")
    for entry in str(os.environ.get("PATH") or "").split(os.pathsep):
        folder = entry.strip().strip('"')
        if not folder:
            continue
        for name in names:
            candidate = Path(folder) / name
            try:
                if candidate.is_file():
                    add(str(candidate))
            except OSError:
                continue
    for path in _py_launcher_candidates():
        add(path)
    for path in _registry_python_candidates():
        add(path)
    for path in _common_python_candidates():
        add(path)
    return candidates


def _python_works(exe: str) -> bool:
    """Return True when ``exe`` is a real, runnable Python 3.10+ interpreter."""
    rc, output = capture(
        [exe, "-c", "import sys; print('ok' if sys.version_info >= (3, 10) else 'old')"],
        timeout=10,
    )
    lines = {line.strip() for line in output.splitlines()}
    return rc == 0 and "ok" in lines


def _launcher_python() -> str:
    """Python executable used by the HIP compiler launcher script."""
    for candidate in _python_candidates():
        if _python_works(candidate):
            return candidate
    return ""


def _bundled_hip_launcher() -> str:
    """Return the bundled helper executable path when running from a frozen bundle."""
    if not getattr(sys, "frozen", False):
        return ""
    name = "llama-panel-hip-launcher.exe" if os.name == "nt" else "llama-panel-hip-launcher"
    try:
        candidate = Path(sys.executable).resolve().parent / name
        if candidate.is_file():
            return str(candidate)
    except OSError:
        return ""
    return ""


def _hip_legacy_launcher_script() -> Path:
    return DATA_DIR / "hip_legacy_compile.py"


def _resolve_hip_legacy_launcher() -> dict:
    """Resolve the gfx803 launcher: bundled helper first, then real Python + script."""
    bundled = _bundled_hip_launcher()
    if bundled:
        return {"kind": "bundled", "path": bundled, "script": ""}
    script = _hip_legacy_launcher_script()
    if not script.is_file():
        raise BuildError(f"HIP 兼容编译器 launcher 脚本不存在：{script}")
    python = _launcher_python()
    if not python:
        raise BuildError(
            "ROCm 5.7 gfx803 兼容构建缺少编译器 launcher：未找到随包内置的 "
            f"llama-panel-hip-launcher，也没有可用的 Python 3.10+ 解释器来运行 {script}"
        )
    return {"kind": "python", "path": python, "script": str(script)}


def _hip_legacy_launcher_value(spec: dict) -> str:
    """CMake ``CMAKE_CXX_COMPILER_LAUNCHER`` value for a resolved launcher spec."""
    if spec.get("kind") == "python":
        script = str(spec.get("script") or "")
        return f"{spec['path']};{script}" if script else str(spec.get("path") or "")
    return str(spec.get("path") or "")


def _hip_legacy_launcher_metadata(value: str) -> dict:
    """Manifest-friendly launcher metadata derived from the CMake launcher value."""
    text = str(value or "")
    if ";" in text:
        python, _, script = text.partition(";")
        return {"kind": "python", "path": python, "script": script}
    if text:
        return {"kind": "bundled", "path": text, "script": ""}
    return {"kind": "", "path": "", "script": ""}


def _hip_legacy_assets(
    info: dict, required_version: str = "", require_launcher: bool = True
) -> tuple[str, str, str]:
    """Create gfx803 compatibility headers, shadow HIP CMake package and locate launcher.

    Returns ``(include_dir, hip_dir, launcher)``.  ``include_dir`` provides the
    ``hip/hip_fp8.h`` and ``hip/hip_bf16.h`` shims for current llama.cpp on ROCm 5.7.
    ``hip_dir`` is a shadow CMake package whose version file reports the version required
    by the checkout (e.g. 6.3) while including the real ROCm 5.7 HIP config, so
    llama.cpp's version gate passes without editing the repository.  ``launcher`` is
    either the bundled ``llama-panel-hip-launcher`` helper or a CMake launcher list
    ``"<python>;<script>"`` running ``hip_legacy_compile.py`` directly, which pads kernel
    arguments to 16 bytes to avoid the ROCm 5.7 Windows runtime crash on odd 8-byte arg
    slot counts.  Raises ``BuildError`` when no launcher is available.
    """
    spec = _resolve_hip_legacy_launcher() if require_launcher else {}
    launcher = _hip_legacy_launcher_value(spec) if spec else ""
    base = config.cache_dir() / "hip-legacy"
    include_dir = base / "include"
    _write_text_if_changed(include_dir / "hip" / "hip_fp8.h", _HIP_FP8_SHIM)
    _write_text_if_changed(include_dir / "hip" / "hip_bf16.h", _HIP_BF16_SHIM)
    for stale in (base / "hip-compile-launcher.cmd", base / "hip_legacy_compile.py"):
        try:
            if stale.is_file():
                stale.unlink()
        except OSError:
            pass

    hip_dir = ""
    rocm_path = str((info.get("rocm") or {}).get("path") or "")
    if rocm_path:
        real_config = Path(rocm_path) / "lib" / "cmake" / "hip" / "hip-config.cmake"
        if real_config.is_file():
            shadow = base / "cmake" / "hip"
            version = str(required_version or "6.3")
            if version.count(".") < 2:
                version += ".0"
            _write_text_if_changed(
                shadow / "hip-config.cmake",
                f'include("{real_config.as_posix()}")\n',
            )
            _write_text_if_changed(
                shadow / "hip-config-version.cmake",
                _LEGACY_HIP_VERSION_CMAKE.format(version=version),
            )
            hip_dir = str(shadow)
    return str(include_dir), hip_dir, launcher


def _windows_hip_variables(profile: dict, info: dict, repo_path: str = "") -> dict:
    """Windows HIP compiler/flag adaptation (ROCm clang 17 + MSVC STL 14.5x, gfx803 legacy)."""
    rocm = info.get("rocm") or {}
    variables: dict = {}
    clang = str(rocm.get("clang") or "")
    clang_c = str(rocm.get("clang_c") or "")
    if clang and not clang_c:
        candidate = Path(clang).with_name("clang.exe" if clang.lower().endswith("clang++.exe") else "clang")
        clang_c = str(candidate)
    if clang:
        variables["CMAKE_CXX_COMPILER"] = clang
    if clang_c:
        variables["CMAKE_C_COMPILER"] = clang_c

    legacy = rocm_support.legacy_mode(info)
    try:
        clang_major = int(rocm.get("clang_major") or 0)
    except (TypeError, ValueError):
        clang_major = 0
    old_clang = 0 < clang_major < 20
    if not (legacy or old_clang):
        return variables

    # The Visual Studio generator cannot use ROCm clang++ (non-clang-cl); rescale the CPU
    # backend to SSE4.2 because ROCm clang 17's optimizer hangs in InstCombine on the
    # AVX2/FMA code of ggml-cpu (ops.cpp) and llama.cpp's OpenMP runtime is not shipped by
    # the HIP SDK.
    variables.update(
        {
            "GGML_NATIVE": "OFF",
            "GGML_AVX": "OFF",
            "GGML_AVX2": "OFF",
            "GGML_FMA": "OFF",
            "GGML_F16C": "OFF",
            "GGML_BMI2": "OFF",
            "GGML_OPENMP": "OFF",
            "GGML_LLAMAFILE": "OFF",
            "GGML_HIP_MMQ_MFMA": "OFF",
            "CMAKE_CXX_FLAGS_RELEASE": "-O2 -DNDEBUG -D_DLL -D_MT -Xclang --dependent-lib=msvcrt",
            "CMAKE_C_FLAGS_RELEASE": "-O2 -DNDEBUG -D_DLL -D_MT -Xclang --dependent-lib=msvcrt",
            # Wuffs (vendor image decoder) assumes clang-cl exposes AVX2 intrinsics through
            # MSVC's <intrin.h>; without -mavx2 that fails. Use its scalar fallback.
            "CMAKE_C_FLAGS": "-DWUFFS_CONFIG__AVOID_CPU_ARCH=1",
        }
    )

    flags: list[str] = []
    stl_dir = str(rocm.get("compat_stl") or "").replace("\\", "/")
    if stl_dir:
        # C:\Tools\MSSTL-14.40 style header-only MSVC STL compatible with Clang 17; VS 2026's
        # STL 14.5x rejects Clang < 20 and uses builtins that Clang 17 lacks.
        flags += ["-nostdinc++", "-isystem", _cmake_flag_path(stl_dir)]
    else:
        # Fallback for machines without an older STL: bypass the STL version guard and
        # provide the two Clang 20 builtins used by MSVC STL 14.5x; disable implicit
        # host+device constexpr so the STL's constexpr isgreater() overloads do not clash
        # with clang's __device__ math declarations.
        flags += [
            "-D_ALLOW_COMPILER_AND_STL_VERSION_MISMATCH=1",
            "-D__is_trivially_equality_comparable(...)=false",
            "-D__builtin_verbose_trap(a,b)=__builtin_trap()",
            "-Xclang",
            "-fno-cuda-host-device-constexpr",
            "-mfma",
        ]
    required = compat.hip_source_requirement(repo_path) if repo_path else ""
    include_dir, hip_dir, launcher = _hip_legacy_assets(info, required) if legacy else ("", "", "")
    if include_dir:
        flags += [f"-I{_cmake_flag_path(include_dir)}"]
    if legacy:
        variables["GGML_CUDA_FA"] = "OFF"
        variables["GGML_CCACHE"] = "OFF"
        # Pad kernel args to 16 bytes via a split device-asm/host compile launcher
        # (works around the ROCm 5.7 Windows runtime crash on odd arg slots).  The
        # bundled helper exe is used when present; source runs pass a CMake launcher
        # list "<python>;<script>" instead of a .cmd wrapper.
        variables["CMAKE_CXX_COMPILER_LAUNCHER"] = launcher
        if hip_dir and required:
            installed = rocm_support.version_tuple(str(rocm.get("version") or ""))
            need = compat._major_minor(required)
            if need > installed:
                variables["hip_DIR"] = hip_dir
    if flags:
        variables["CMAKE_CXX_FLAGS"] = " ".join(flags)
    return variables


_BASE_MANAGED_CMAKE_VARS = frozenset(
    {
        "CMAKE_BUILD_TYPE",
        "GGML_BUILD_TESTS",
        "GGML_BUILD_EXAMPLES",
        "LLAMA_BUILD_TESTS",
        "LLAMA_BUILD_EXAMPLES",
        "GGML_NATIVE",
    }
)
HARD_PROTECTED_CMAKE_VARS = frozenset(
    {
        "CMAKE_CXX_COMPILER",
        "CMAKE_C_COMPILER",
        "CMAKE_HIP_COMPILER",
        "CMAKE_CXX_COMPILER_LAUNCHER",
        "hip_DIR",
        "GGML_HIP",
        "GGML_CUDA",
        "GGML_VULKAN",
        "GGML_METAL",
        "GPU_TARGETS",
        "GGML_HIP_MMQ_MFMA",
        "CUDAToolkit_ROOT",
        "CMAKE_CUDA_ARCHITECTURES",
    }
)
LEGACY_PROTECTED_CMAKE_VARS = frozenset(
    {
        "CMAKE_POLICY_VERSION_MINIMUM",
        "GGML_AVX",
        "GGML_AVX2",
        "GGML_FMA",
        "GGML_F16C",
        "GGML_BMI2",
        "GGML_OPENMP",
        "GGML_LLAMAFILE",
        "GGML_CUDA_FA",
        "GGML_CCACHE",
        "CMAKE_CXX_FLAGS",
        "CMAKE_CXX_FLAGS_RELEASE",
        "CMAKE_C_FLAGS_RELEASE",
        "CMAKE_C_FLAGS",
    }
)


def protected_cmake_vars(profile: dict, info: dict) -> set[str]:
    """CMake variables currently managed by the builder/backend that profile.cmake_vars
    must not silently override."""
    backend = str(profile.get("backend") or "cpu")
    keys = set(_BASE_MANAGED_CMAKE_VARS) | set(HARD_PROTECTED_CMAKE_VARS)
    template = load_backends().get(backend, {}).get("cmake", {})
    keys.update(str(key) for key in template)
    if backend == "hip" and (platform_key(info) == "windows" or rocm_support.legacy_mode(info)):
        keys |= LEGACY_PROTECTED_CMAKE_VARS
    return keys


def cmake_var_warnings(profile: dict, info: dict) -> list[str]:
    """Messages for profile.cmake_vars keys that will be ignored because the builder manages them."""
    protected = protected_cmake_vars(profile, info)
    warnings: list[str] = []
    for key, value in (profile.get("cmake_vars") or {}).items():
        if value in (None, ""):
            continue
        text = str(key)
        if text in protected:
            warnings.append(f"忽略 profile.cmake_vars 中受保护的变量 {text}（由后端/兼容构建托管）")
    return warnings


def _resolve_managed_vars(profile: dict, info: dict, repo_path: str = "") -> dict:
    variables = {
        "CMAKE_BUILD_TYPE": "Release",
        "GGML_BUILD_TESTS": "OFF",
        "GGML_BUILD_EXAMPLES": "OFF",
        "LLAMA_BUILD_TESTS": "OFF",
        "LLAMA_BUILD_EXAMPLES": "OFF",
        "GGML_NATIVE": "ON" if profile.get("native", True) else "OFF",
    }
    backend = profile.get("backend", "cpu")
    arch = profile.get("arch", "")
    template = load_backends().get(backend, {}).get("cmake", {})
    # For HIP, unknown gfx targets (e.g. gfx806) are compiled as the closest supported member
    # of the same family; known targets resolve to themselves.
    plan = hip_plan(profile, info) if backend == "hip" else {}
    target_arch = str(plan.get("target") or arch) if backend == "hip" else arch
    context = {
        "arch": target_arch,
        "rocm": (info.get("rocm") or {}).get("path", ""),
        "hip_clang": (info.get("rocm") or {}).get("clang", ""),
        "cuda_arch": str((info.get("cuda") or {}).get("arch") or ""),
    }
    for key, value in template.items():
        rendered = str(value)
        for name, replacement in context.items():
            rendered = rendered.replace(f"${{{name}}}", replacement or "")
        if not rendered or "${" in rendered:
            continue
        variables[key] = rendered
    if backend == "hip":
        variables["GGML_HIP_MMQ_MFMA"] = "ON" if target_arch in MFMA_ARCHS else "OFF"
        if platform_key(info) == "windows":
            variables.update(_windows_hip_variables(profile, info, repo_path))
        elif rocm_support.legacy_mode(info):
            required = compat.hip_source_requirement(repo_path) if repo_path else ""
            _, hip_dir, _launcher = _hip_legacy_assets(info, required, require_launcher=False)
            if hip_dir and required:
                installed = rocm_support.version_tuple(str((info.get("rocm") or {}).get("version") or ""))
                if compat._major_minor(required) > installed:
                    variables["hip_DIR"] = hip_dir
        if rocm_support.legacy_mode(info):
            # ROCm 5.7's hip-config.cmake uses cmake_minimum_required(VERSION 3.3), which
            # CMake 4.x rejects unless the compatibility floor is lowered explicitly.
            cmake_version = str(((info.get("tools") or {}).get("cmake") or {}).get("version") or "")
            match = re.search(r"(\d+)\.", cmake_version)
            if match and int(match.group(1)) >= 4:
                variables["CMAKE_POLICY_VERSION_MINIMUM"] = "3.5"
    elif backend == "cuda":
        # Pin CMake to the CUDA Toolkit detected by the panel: a GUI process may have a stale
        # CUDA_PATH and multi-CUDA machines often have several toolkits installed.
        cuda_path = str((info.get("cuda") or {}).get("path") or "")
        if cuda_path:
            variables.setdefault("CUDAToolkit_ROOT", cuda_path)
        if str(profile.get("arch") or "").strip():
            variables["CMAKE_CUDA_ARCHITECTURES"] = str(profile.get("arch")).strip()
    return variables


def resolve_vars(profile: dict, info: dict, repo_path: str = "") -> dict:
    variables = _resolve_managed_vars(profile, info, repo_path)
    protected = protected_cmake_vars(profile, info)
    for key, value in (profile.get("cmake_vars") or {}).items():
        if value in (None, ""):
            continue
        text = str(key)
        if text in protected:
            continue
        variables[text] = str(value)
    return variables


def preflight(profile: dict, repo: dict, info: dict) -> list[dict]:
    items: list[dict] = []
    tools = info.get("tools") or {}
    key = platform_key(info)
    add = lambda level, text, hint="": items.append(  # noqa: E731
        {"level": level, "text": text, "hint": hint}
    )

    for entry in toolchain.missing_for_profile(profile, info):
        if entry.get("state") == toolchain.STATE_BROKEN:
            text = f"{entry['label']} 不完整或不可用（{entry.get('missing_detail') or '可用性检测未通过'}）"
            hint = "点击「编译并安装」时会先清理残余文件并完整重装，也可以在「环境」页清理重装"
        else:
            text = f"缺少 {entry['label']}"
            hint = "点击「编译并安装」时会提示自动安装，也可以在「环境」页安装"
        if not entry["installable"]:
            hint = entry["install_hint"] or entry["detail"]
            if entry.get("recommendation"):
                hint = f"{hint}\n显卡适配：{entry['recommendation']}"
        add("error", text, hint)

    if not Path(repo["path"]).is_dir():
        add("error", f"仓库目录不存在：{repo['path']}")
    if key == "windows":
        generator = str(profile.get("generator") or "")
        effective = _effective_generator(profile, info)
        if generator and effective != generator:
            msvc = tools.get("msvc") or {}
            available = [str(item) for item in (msvc.get("generators") or []) if item]
            cuda_version = str((info.get("cuda") or {}).get("version") or "")
            if profile.get("backend") == "hip" and effective == "Ninja":
                add(
                    "warn",
                    f"Windows HIP 构建将改用 Ninja 生成器（ROCm clang++ 不能配合 {generator}）",
                    "编译时会自动切换并清理旧 CMake 缓存",
                )
            elif generator in available and cuda_version and profile.get("backend") == "cuda":
                add(
                    "warn",
                    f"{generator} 与 CUDA {cuda_version} 不兼容，将改用 {effective}",
                    "CUDA 13.2 起才支持 Visual Studio 2026（18.x）；编译时会自动切换并清理旧的 CMake 缓存",
                )
            else:
                add(
                    "warn",
                    f"生成器 {generator} 在本机不可用，将改用 {effective}",
                    "编译时会自动切换并清理旧的 CMake 缓存",
                )
        if generator == "Ninja" and not (tools.get("cl") or {}).get("path"):
            add(
                "warn",
                "Ninja 生成器需要 cl.exe 在 PATH 中",
                "请从「x64 Native Tools Command Prompt for VS」启动，或改用 Visual Studio 生成器",
            )

    backend = profile.get("backend")
    backend_info = load_backends().get(backend or "", {})
    allowed = backend_info.get("os")
    if allowed and key not in allowed:
        add("error", f"{backend_info.get('label', backend)} 后端不支持当前系统（{key}）")

    if backend == "hip":
        rocm = info.get("rocm") or {}
        if not profile.get("arch"):
            add("error", "HIP 构建需要指定 gfx 架构", "例如 gfx1030 / gfx1100")
        if rocm.get("installed") and not rocm.get("clang"):
            add("warn", "找不到 ROCm 的 clang++", "将依赖 CMake 自行探测 HIP 编译器")
        if rocm.get("installed"):
            # 1) llama.cpp's ggml-hip CMakeLists.txt hard-fails when the installed HIP is older
            # than its minimum (currently 6.3; 5.5 before 2025-08). Advise a concrete way out
            # instead of letting CMake fail with a cryptic FATAL_ERROR.
            hip = compat.hip_compat(info, repo.get("path", ""))
            if hip.get("ok") is False:
                add("error", hip["reason"], hip["advice"])
            # 2) Unknown gfx targets (e.g. gfx806) are built for the closest supported target of
            # the same family instead of passing an invalid GPU_TARGETS to clang.
            plan = hip_plan(profile, info)
            if plan.get("level") == "fallback":
                add(
                    "warn",
                    f"{plan['arch']} 不在 ROCm 支持列表，将按兼容目标 {plan['target']} 编译（实验性）",
                    plan["note"],
                )
    elif backend == "cuda":
        cuda = info.get("cuda") or {}
        arch = str(profile.get("arch") or cuda.get("arch") or "")
        if not arch:
            add(
                "warn",
                "未能识别 NVIDIA 显卡的计算能力",
                "将使用 CMake 的 native 检测；若配置时报找不到 GPU，请在配置里填写 "
                "CMAKE_CUDA_ARCHITECTURES（RTX 3060 为 86）",
            )
        problem = compat.cuda_arch_problem(arch, str(cuda.get("version") or ""))
        if problem:
            add("error", problem, "在构建配置里改正 CMAKE_CUDA_ARCHITECTURES 后重试")
        if key == "windows" and cuda.get("installed"):
            cuda_version = str(cuda.get("version") or "")
            effective = _effective_generator(profile, info)
            check = compat.cuda_msvc_compat(cuda_version, compat.visual_studio_major(effective))
            if check.get("ok") is False:
                add("error", check["reason"], check["advice"])
            elif effective.startswith("Visual Studio"):
                integration = compat.cuda_vs_integration(info, effective, cuda_version)
                if integration.get("ok") is False:
                    add(
                        "error",
                        f"CUDA {cuda_version} 未安装 {effective} 的 Visual Studio 集成",
                        integration["advice"],
                    )
    elif backend == "metal":
        if key != "darwin":
            add("error", "Metal 后端只支持 macOS", "请改用当前系统对应的后端")

    if backend == "hip":
        rocm = info.get("rocm") or {}
        if key == "windows" and not (tools.get("ninja") or {}).get("path"):
            add(
                "error",
                "Windows HIP 构建需要 Ninja 生成器",
                "ROCm clang++ 不能配合 Visual Studio 生成器；请安装 Ninja（例如 Strawberry Perl 自带或 winget install Ninja-build.Ninja）后重新检测",
            )
        if rocm_support.legacy_mode(info) and key == "windows":
            try:
                _resolve_hip_legacy_launcher()
            except BuildError as exc:
                add(
                    "error",
                    "ROCm 5.7 gfx803 兼容构建缺少编译器 launcher",
                    str(exc) + "；请安装真实 Python 3.10+（Microsoft Store 的 WindowsApps 占位符会被跳过），"
                    "或使用包含 llama-panel-hip-launcher 的打包版",
                )
            add(
                "info",
                "已启用 ROCm 5.7 gfx803 兼容构建",
                "使用 ROCm clang 17、兼容 STL 与 gfx803 编译参数；自动绕过 ROCm 6.3 版本门禁并修补内核参数对齐，无需切换仓库版本",
            )

    for message in cmake_var_warnings(profile, info) + env_protection_warnings(profile):
        add("warn", message, "由构建器托管的关键变量不会被 profile 覆盖，构建日志会记录实际使用值")

    disk_free = info.get("disk_free_gib", 100)
    if disk_free < 3:
        add("error", f"磁盘可用空间只有 {disk_free} GiB", "至少留 3 GiB")

    build_dir = Path(profile.get("build_dir", ""))
    try:
        build_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        add("error", f"无法创建构建目录：{exc}")
    else:
        probe = build_dir / ".write-test"
        try:
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
        except OSError:
            add("error", f"构建目录不可写：{build_dir}")

    if not items:
        add("info", "预检通过")
    return items


def diagnose(lines: list[str]) -> list[str]:
    rules = load_diagnostics()
    hints: list[str] = []
    for line in reversed(lines):
        for rule in rules:
            if re.search(rule["pattern"], line, re.I):
                if rule["hint"] not in hints:
                    hints.append(rule["hint"])
        if len(hints) >= 3:
            break
    return hints


_LLAMA_BINARY_BASES = ("llama-cli", "llama-server")


def _is_llama_binary_name(name: str) -> bool:
    lowered = str(name or "").lower()
    return any(lowered in (f"{base}", f"{base}.exe") for base in _LLAMA_BINARY_BASES)


def _has_llama_binary(directory: Path) -> bool:
    if not directory.is_dir():
        return False
    try:
        entries = list(directory.iterdir())
    except OSError:
        return False
    for entry in entries:
        try:
            if entry.is_file() and _is_llama_binary_name(entry.name):
                return True
        except OSError:
            continue
    return False


def _artifact_dir(build_dir: Path, generator: str = "") -> Path:
    """Locate built binaries. Multi-config generators (Visual Studio/Xcode) place them in
    bin/<Config>/ instead of bin/.

    Only accepts directories that actually contain llama-cli/llama-server. For single-config
    generators (Ninja/Makefiles) a valid flat bin/ wins over stale bin/Release leftovers.
    """
    build_dir = Path(build_dir)
    bin_dir = build_dir / "bin"
    if not bin_dir.is_dir():
        raise BuildError(f"构建成功但找不到产物目录：{bin_dir}")
    config_dirs = [
        bin_dir / name
        for name in ("Release", "RelWithDebInfo", "MinSizeRel", "Debug")
        if _has_llama_binary(bin_dir / name)
    ]
    single_config = bool(generator) and not is_multi_config(generator)
    if single_config and _has_llama_binary(bin_dir):
        return bin_dir
    if config_dirs:
        return config_dirs[0]
    if _has_llama_binary(bin_dir):
        return bin_dir
    raise BuildError(f"构建成功但产物目录中没有 llama-cli/llama-server 可执行文件：{bin_dir}")


def _copy_install(build_dir: Path, dest: Path, generator: str = "") -> int:
    """Copy built artifacts into ``dest`` atomically via a same-volume staging directory.

    The previous installation is moved aside as a backup and restored if any step fails, so
    a failed copy/rename never destroys an existing working install.
    """
    src = _artifact_dir(build_dir, generator=generator)
    dest = Path(dest)
    parent = dest.parent
    try:
        parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise BuildError(f"无法创建安装目录的父目录：{parent}：{exc}") from exc
    try:
        staging: Path | None = Path(tempfile.mkdtemp(prefix=f".{dest.name}.staging-", dir=str(parent)))
    except OSError as exc:
        raise BuildError(f"无法创建安装暂存目录（{parent}）：{exc}") from exc
    backup = parent / f".{dest.name}.backup-{uuid.uuid4().hex[:12]}"
    moved_old = False
    try:
        try:
            entries = sorted(src.iterdir(), key=lambda path: path.name.lower())
        except OSError as exc:
            raise BuildError(f"无法读取产物目录 {src}：{exc}") from exc
        count = 0
        for entry in entries:
            try:
                if entry.is_dir():
                    continue
            except OSError:
                continue
            name = entry.name
            if name.startswith("test-") or name.endswith((".a", ".o", ".d", ".lib", ".pdb", ".exp")):
                continue
            target = staging / name
            if entry.is_symlink():
                os.symlink(os.readlink(entry), target)
            else:
                shutil.copy2(entry, target)
            count += 1
        if count == 0:
            raise BuildError(f"产物目录中没有可安装的文件：{src}")
        if not _has_llama_binary(staging):
            raise BuildError(f"安装暂存目录缺少 llama-cli/llama-server 可执行文件：{src}")
        try:
            if dest.exists() or dest.is_symlink():
                os.replace(dest, backup)
                moved_old = True
        except OSError as exc:
            raise BuildError(
                f"无法替换现有安装（可能有正在运行的 llama-server 占用文件或权限不足）：{dest}：{exc}"
            ) from exc
        try:
            os.replace(staging, dest)
            staging = None
        except OSError as exc:
            restore_note = ""
            if moved_old and backup.exists():
                try:
                    if dest.exists() or dest.is_symlink():
                        _remove_build_path(dest)
                    os.replace(backup, dest)
                    moved_old = False
                except OSError:
                    restore_note = f"；旧安装备份保留在 {backup}"
            raise BuildError(
                f"无法启用新安装（目标可能被占用或权限不足）：{dest}：{exc}{restore_note}"
            ) from exc
        if moved_old and backup.exists():
            _remove_build_path(backup)
        return count
    except BuildError:
        raise
    except OSError as exc:
        raise BuildError(f"复制安装产物失败：{exc}") from exc
    finally:
        if staging is not None:
            try:
                if staging.exists():
                    _remove_build_path(staging)
            except OSError:
                pass


def build(
    job: Job,
    cfg: config.Config,
    profile: dict,
    repo: dict,
    info: dict,
) -> None:
    checks = preflight(profile, repo, info)
    errors = [item for item in checks if item["level"] == "error"]
    if errors:
        lines = [item["text"] for item in errors]
        for item in errors:
            if item.get("hint"):
                lines.append(f"  → {item['hint']}")
        job.add_line("\n".join(lines))
        raise BuildError("预检未通过：" + "；".join(item["text"] for item in errors))
    for item in checks:
        if item["level"] == "info":
            line = f"提示：{item['text']}"
            if item.get("hint"):
                line += f"（{item['hint']}）"
            job.add_line(line)
        elif item["level"] == "warn":
            line = f"警告：{item['text']}"
            if item.get("hint"):
                line += f"（{item['hint']}）"
            job.add_line(line)

    tools = info.get("tools") or {}
    cmake = tools["cmake"]["path"]
    build_dir = Path(profile["build_dir"])
    build_dir.mkdir(parents=True, exist_ok=True)
    generator = _effective_generator(profile, info)
    configured_generator = str(profile.get("generator") or "")
    if generator != configured_generator:
        job.add_line(f"配置的生成器 {configured_generator} 在本机不可用，改用 {generator}")

    # Read the revision before configuring/building: a concurrent checkout during a long
    # build must not mislabel the installed artifact.
    rc, commit = gitrepo.run(repo["path"], ["rev-parse", "HEAD"], 20)
    commit = commit.strip() if rc == 0 else ""
    rc, subject = gitrepo.run(repo["path"], ["log", "-1", "--format=%s"], 20)
    subject = subject.strip() if rc == 0 else ""
    build_id = config.new_id("bld")

    variables = resolve_vars(profile, info, repo.get("path", ""))
    env = build_env(profile, info)
    # e.g. HSA_OVERRIDE_GFX_VERSION for gfx806 built as gfx803 on Linux; also needed by the
    # smoke test that runs the freshly built binary.
    plan_env = runtime_env(profile, info)
    snapshot = build_snapshot(
        profile,
        info,
        generator,
        variables,
        env,
        commit=commit,
        build_id=build_id,
        repo_path=repo.get("path", ""),
    )
    fingerprint = build_fingerprint(profile, info, generator, variables, repo.get("path", ""))

    cached_generator = _cached_generator(build_dir)
    cache_reasons: list[str] = []
    old_fingerprint = _read_build_fingerprint(build_dir)
    if old_fingerprint:
        if old_fingerprint.get("fingerprint") != fingerprint.get("fingerprint"):
            changes = _fingerprint_changes(old_fingerprint, fingerprint)
            cache_reasons.append(
                "构建配置/工具链指纹已变化" + ("：" + "；".join(changes[:8]) if changes else "")
            )
    elif cached_generator:
        cache_reasons.append("检测到旧 CMake 缓存（缺少构建指纹）")
    if generator and cached_generator and cached_generator != generator:
        cache_reasons.append(f"生成器已从 {cached_generator} 切换为 {generator}")
    for name in ("CMAKE_CXX_COMPILER", "CMAKE_C_COMPILER", "hip_DIR"):
        if name not in variables:
            continue
        cached_value = _cached_variable(build_dir, name)
        if cached_value and not _same_path(cached_value, variables[name]):
            cache_reasons.append(f"{name} 已变更")
    if cache_reasons:
        cache_reasons = list(dict.fromkeys(cache_reasons))
        cleanup_errors = clear_build_artifacts(build_dir)
        if cleanup_errors:
            for error in cleanup_errors:
                job.add_line(f"清理失败：{error}")
            raise BuildError("清理旧构建缓存失败：" + "；".join(cleanup_errors))
        job.add_line("清理旧构建缓存：" + "；".join(cache_reasons))

    configure = [cmake, "-S", repo["path"], "-B", str(build_dir)]
    if generator:
        configure += ["-G", generator]
        if generator.startswith("Visual Studio"):
            configure += ["-A", "x64"]
    configure += [f"-D{key}={value}" for key, value in variables.items()]

    job.progress = 0.01
    job.add_line(f"构建目录：{build_dir}")
    job.add_line(f"源码版本：{commit[:12] or 'unknown'} {subject}".rstrip())
    job.add_line(f"构建 ID：{build_id}")
    for line in _format_snapshot_lines(snapshot):
        job.add_line(line)
    rc = run_command(job, configure, env=env)
    if rc != 0:
        hints = diagnose(list(job.log))
        for hint in hints:
            job.add_line(f"提示：{hint}")
        raise BuildError("CMake 配置失败" + (f"（{hints[0]}）" if hints else ""))
    _write_build_fingerprint(build_dir, fingerprint)

    job.progress = 0.10
    jobs = max(1, int(profile.get("jobs") or 1))
    build_cmd = [cmake, "--build", str(build_dir), "--parallel", str(jobs)]
    if is_multi_config(generator):
        build_cmd += ["--config", "Release"]

    def on_line(line: str) -> None:
        match = re.search(r"\[(\d+)/(\d+)\]", line)
        if match:
            done = int(match.group(1))
            total = max(1, int(match.group(2)))
            job.progress = 0.10 + 0.75 * done / total

    rc = run_command(job, build_cmd, env=env, on_line=on_line)
    if rc != 0:
        hints = diagnose(list(job.log))
        for hint in hints:
            job.add_line(f"提示：{hint}")
        raise BuildError("编译失败" + (f"（{hints[0]}）" if hints else ""))

    job.progress = 0.88
    short = commit[:7] or "unknown"
    dest = config.installs_dir() / f"{config.slugify(profile['name'])}-{short}"
    job.add_line(f"安装到：{dest}")
    _copy_install(build_dir, dest, generator=generator)
    job.progress = 0.94

    launcher_meta = _hip_legacy_launcher_metadata(str(variables.get("CMAKE_CXX_COMPILER_LAUNCHER") or ""))
    runtime_paths = installs.runtime_paths_for(str(profile.get("backend") or ""), info)
    meta = {
        "schema": 1,
        "name": f"{profile['name']} · {short}",
        "kind": "built",
        "backend": profile["backend"],
        "arch": profile.get("arch", ""),
        "commit": commit,
        "commit_subject": subject,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "build_id": build_id,
        "generator": generator,
        "launcher": launcher_meta,
        "build_dir": str(build_dir),
        "repo_path": repo["path"],
        "tools": {
            "cmake": tools.get("cmake", {}).get("version", ""),
            "gcc": tools.get("gcc", {}).get("version", ""),
            "rocm": (info.get("rocm") or {}).get("version", ""),
            "cuda": (info.get("cuda") or {}).get("version", ""),
        },
        "cmake_vars": variables,
        "runtime_env": plan_env,
        "runtime_paths": runtime_paths,
        "build_snapshot": snapshot,
    }
    if rocm_support.legacy_mode(info):
        meta["hip_legacy"] = True
        launcher_value = str(variables.get("CMAKE_CXX_COMPILER_LAUNCHER") or "")
        if not launcher_value:
            try:
                launcher_value = _hip_legacy_launcher_value(_resolve_hip_legacy_launcher())
            except BuildError:
                launcher_value = ""
        meta["hip_legacy_launcher"] = _hip_legacy_launcher_metadata(launcher_value)
    try:
        installs.write_manifest(dest, meta)
    except (OSError, ValueError) as exc:
        cleanup_error = _remove_build_path(dest)
        detail = f"（清理失败：{cleanup_error}）" if cleanup_error else ""
        job.add_line(f"写入安装 manifest 失败：{exc}{detail}")
        raise BuildError(f"写入安装 manifest 失败：{exc}") from exc

    expected_backend = str(profile.get("backend") or "")
    probed = installs.probe(dest, runtime_env=plan_env, expected_backend=expected_backend)
    if probed.get("error"):
        job.add_line(f"警告：冒烟测试失败：{probed['error']}")
        meta["probe_error"] = probed["error"]
    else:
        job.add_line(f"版本：{probed.get('version_line', '')}")
        for device in probed.get("devices", []):
            job.add_line(f"设备：{device['id']}  {device['name']}")
        meta.update(
            {
                "version_line": probed.get("version_line", ""),
                "devices": probed.get("devices", []),
                "bindir": probed.get("bindir", str(dest)),
            }
        )
        if probed.get("backend") and probed["backend"] != "cpu":
            meta["backend"] = probed["backend"]
    verify_result = verification.verify_install(
        dest,
        backend=expected_backend,
        expected_backend=expected_backend,
        runtime_env=plan_env,
    )
    verify_summary = verification.verification_summary(verify_result)
    meta["verification"] = verify_result
    meta["verification_summary"] = verify_summary
    meta["verified"] = verify_result.get("status") == "verified"
    job.add_line(f"验证：{verify_summary}")
    if verify_result.get("status") == "failed":
        meta["degraded"] = True
        try:
            installs.write_manifest(dest, meta)
        except (OSError, ValueError) as exc:
            job.add_line(f"警告：更新安装 manifest 失败：{exc}")
        raise BuildError(f"构建完成但验证失败：{verify_result.get('error') or verify_summary}")
    try:
        installs.write_manifest(dest, meta)
    except (OSError, ValueError) as exc:
        job.add_line(f"警告：更新安装 manifest 失败：{exc}")
    job.progress = 0.99

    install = {
        "id": config.new_id("in"),
        "name": meta["name"],
        "kind": "built",
        "path": str(dest),
        "bindir": meta.get("bindir", str(dest)),
        "backend": meta["backend"],
        "arch": meta.get("arch", ""),
        "commit": commit,
        "commit_subject": subject,
        "created_at": meta["created_at"],
        "managed": True,
        "devices": meta.get("devices", []),
        "version_line": meta.get("version_line", ""),
        "toolchain": meta["tools"],
        "runtime_env": plan_env,
        "runtime_paths": runtime_paths,
        "verification": verify_result,
    }
    install = installs.upsert(cfg, install)
    profile["last_build"] = {
        "at": install["created_at"],
        "commit": commit,
        "result": "ok",
        "install_id": install["id"],
        "verification": verify_result.get("status", ""),
    }
    cfg.save()
    job.result["install_id"] = install["id"]
    job.progress = 1.0
    job.add_line("完成。")
