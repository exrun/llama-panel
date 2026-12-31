"""构建编排：profile → CMake → 编译 → 安装 → 冒烟测试。"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

from ..platform import current as current_platform
from . import compat, config, detect, gitrepo, installs, rocm_support, toolchain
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
    flags = str(env.get("CL", ""))
    lowered = flags.lower()
    if "/utf-8" in lowered or "/source-charset" in lowered:
        return
    env["CL"] = f"{flags} /utf-8".strip()


def _prepend_windows_sdk_bin(env: dict, info: dict) -> None:
    """Clang/lld-link needs mt.exe from the Windows SDK to embed manifests.

    A GUI-launched process has no Developer Command Prompt environment, so the SDK's
    ``bin\\<version>\\x64`` directory is not on PATH.  clang itself finds headers/libs via
    the registry, but lld-link invokes ``mt.exe`` by name and fails with "unable to find
    mt.exe in PATH" without this.
    """
    if platform_key(info) != "windows":
        return
    roots: list[Path] = []
    for env_name in ("WindowsSdkDir", "WindowsKitsDir"):
        value = os.environ.get(env_name)
        if value:
            roots.append(Path(os.path.expandvars(value)) / "bin")
    for env_name in ("ProgramFiles(x86)", "ProgramFiles"):
        value = os.environ.get(env_name)
        if value:
            roots.append(Path(value) / "Windows Kits" / "10" / "bin")
    candidates: list[Path] = []
    for root in roots:
        if not root.is_dir():
            continue
        try:
            children = [child for child in root.iterdir() if child.is_dir()]
        except OSError:
            continue
        children.sort(key=lambda path: path.name, reverse=True)
        for child in children:
            for arch in ("x64", "x86"):
                candidate = child / arch
                if (candidate / "mt.exe").is_file():
                    candidates.append(candidate)
                    break
    if not candidates:
        return
    extra = [str(path) for path in candidates]
    path_value = str(env.get("PATH") or "")
    parts = path_value.split(os.pathsep) if path_value else []
    lowered = {part.lower() for part in parts}
    prepend = [path for path in extra if path.lower() not in lowered]
    if prepend:
        env["PATH"] = os.pathsep.join(prepend + parts)
    # Make the manifest tool discoverable for tools that read the variable directly.
    env.setdefault("WindowsSdkVerBinPath", extra[0])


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


def _clear_generator_cache(build_dir: Path) -> bool:
    """Delete CMakeCache.txt/CMakeFiles — CMake refuses to reuse a cache made by another generator."""
    cache = build_dir / "CMakeCache.txt"
    if not cache.is_file():
        return False
    try:
        cache.unlink()
    except OSError:
        return False
    shutil.rmtree(build_dir / "CMakeFiles", ignore_errors=True)
    return True


def make_profile(repo: dict, backend: str, arch: str, info: dict) -> dict:
    suffix = f"{backend}-{arch}" if arch else backend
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
    return {
        "id": config.new_id("pf"),
        "name": f"{backend_label(backend)} {arch}".strip(),
        "repo_id": repo["id"],
        "backend": backend,
        "arch": arch,
        "build_dir": str(Path(repo["path"]) / f"build-panel-{suffix}"),
        "generator": generator,
        "jobs": min(info["cpu"]["threads"], 16),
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


def _write_text_if_changed(path: Path, text: str) -> None:
    try:
        if path.is_file() and path.read_text(encoding="utf-8", errors="ignore") == text:
            return
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _python_candidates() -> list[str]:
    """Ordered Python executables to try for the HIP compiler launcher.

    On Windows a project launched from Explorer often has the user's
    ``...\\Microsoft\\WindowsApps`` directory *before* the real Python entries in
    PATH.  ``shutil.which("python")`` then returns the Microsoft Store app
    execution alias, which is not an interpreter (it exits with 9009).  Scan
    every PATH entry and let the caller verify each candidate by running it.
    """
    candidates: list[str] = []
    seen: set[str] = set()

    def add(path: str) -> None:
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
    return candidates


def _python_works(exe: str) -> bool:
    """Return True when ``exe`` is a real, runnable Python 3.10+ interpreter."""
    rc, output = capture(
        [exe, "-c", "import sys; print('ok' if sys.version_info >= (3, 10) else 'old')"],
        timeout=10,
    )
    return rc == 0 and output.strip().splitlines()[-1:] == ["ok"]


def _launcher_python() -> str:
    """Python executable used by the HIP compiler launcher script."""
    for candidate in _python_candidates():
        if _python_works(candidate):
            return candidate
    return ""


def _hip_legacy_assets(info: dict, required_version: str = "") -> tuple[str, str, str]:
    """Create gfx803 compatibility headers, shadow HIP CMake package and compiler launcher.

    Returns ``(include_dir, hip_dir, launcher)``.  ``include_dir`` provides the
    ``hip/hip_fp8.h`` and ``hip/hip_bf16.h`` shims for current llama.cpp on ROCm 5.7.
    ``hip_dir`` is a shadow CMake package whose version file reports the version required
    by the checkout (e.g. 6.3) while including the real ROCm 5.7 HIP config, so
    llama.cpp's version gate passes without editing the repository.  ``launcher`` is a
    .cmd wrapper around ``hip_legacy_compile.py`` which pads kernel arguments to 16 bytes
    to avoid the ROCm 5.7 Windows runtime crash on odd 8-byte arg slot counts.
    """
    base = config.cache_dir() / "hip-legacy"
    include_dir = base / "include"
    _write_text_if_changed(include_dir / "hip" / "hip_fp8.h", _HIP_FP8_SHIM)
    _write_text_if_changed(include_dir / "hip" / "hip_bf16.h", _HIP_BF16_SHIM)

    launcher = ""
    script_src = DATA_DIR / "hip_legacy_compile.py"
    python = _launcher_python()
    if script_src.is_file() and python:
        script_dst = base / "hip_legacy_compile.py"
        _write_text_if_changed(script_dst, script_src.read_text(encoding="utf-8"))
        cmd = base / "hip-compile-launcher.cmd"
        content = f'@echo off\r\n"{python}" "{script_dst}" %*\r\n'
        _write_text_if_changed(cmd, content)
        launcher = str(cmd)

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
        flags += ["-nostdinc++", "-isystem", stl_dir]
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
        flags += [f"-I{include_dir.replace(chr(92), '/')}"]
    if legacy:
        variables["GGML_CUDA_FA"] = "OFF"
        variables["GGML_CCACHE"] = "OFF"
        if launcher:
            # Pad kernel args to 16 bytes via a split device-asm/host compile launcher
            # (works around the ROCm 5.7 Windows runtime crash on odd arg slots).
            variables["CMAKE_CXX_COMPILER_LAUNCHER"] = launcher
        if hip_dir and required:
            installed = rocm_support.version_tuple(str(rocm.get("version") or ""))
            need = compat._major_minor(required)
            if need > installed:
                variables["hip_DIR"] = hip_dir
    if flags:
        variables["CMAKE_CXX_FLAGS"] = " ".join(flags)
    return variables


def resolve_vars(profile: dict, info: dict, repo_path: str = "") -> dict:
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
            _, hip_dir, _launcher = _hip_legacy_assets(info, required)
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
    for key, value in (profile.get("cmake_vars") or {}).items():
        if value in (None, ""):
            continue
        variables[str(key)] = str(value)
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
        if rocm_support.legacy_mode(info):
            if not _launcher_python():
                add(
                    "error",
                    "ROCm 5.7 gfx803 兼容构建需要 Python",
                    "运行时需要 Python 执行内核参数对齐补丁（把奇数 8 字节参数槽补齐到 16 字节，避免 ROCm 5.7 Windows 运行时崩溃）"
                    "；请安装真实 Python 并在 PATH 中提供可运行的 python.exe（Microsoft Store 的 WindowsApps 占位符会被跳过）",
                )
            add(
                "info",
                "已启用 ROCm 5.7 gfx803 兼容构建",
                "使用 ROCm clang 17、兼容 STL 与 gfx803 编译参数；自动绕过 ROCm 6.3 版本门禁并修补内核参数对齐，无需切换仓库版本",
            )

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


def _artifact_dir(build_dir: Path) -> Path:
    """Locate built binaries. Multi-config generators (Visual Studio/Xcode) place them in
    bin/<Config>/ instead of bin/."""
    bin_dir = build_dir / "bin"
    if not bin_dir.is_dir():
        raise BuildError(f"构建成功但找不到产物目录：{bin_dir}")
    for config_name in ("Release", "RelWithDebInfo", "MinSizeRel", "Debug"):
        candidate = bin_dir / config_name
        if candidate.is_dir() and any(entry.is_file() for entry in candidate.iterdir()):
            return candidate
    return bin_dir


def _copy_install(build_dir: Path, dest: Path) -> int:
    src = _artifact_dir(build_dir)
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    count = 0
    for entry in src.iterdir():
        if entry.is_dir():
            continue
        name = entry.name
        if name.startswith("test-") or name.endswith((".a", ".o", ".d", ".lib", ".pdb", ".exp")):
            continue
        target = dest / name
        if entry.is_symlink():
            os.symlink(os.readlink(entry), target)
        else:
            shutil.copy2(entry, target)
        count += 1
    return count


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

    tools = info["tools"]
    cmake = tools["cmake"]["path"]
    build_dir = Path(profile["build_dir"])
    build_dir.mkdir(parents=True, exist_ok=True)
    generator = _effective_generator(profile, info)
    configured_generator = str(profile.get("generator") or "")
    if generator != configured_generator:
        job.add_line(f"配置的生成器 {configured_generator} 在本机不可用，改用 {generator}")
    variables = resolve_vars(profile, info, repo.get("path", ""))
    cached_generator = _cached_generator(build_dir)
    switch_reason = ""
    if generator and cached_generator and cached_generator != generator:
        switch_reason = f"生成器已从 {cached_generator} 切换为 {generator}"
    else:
        for name in ("CMAKE_CXX_COMPILER", "CMAKE_C_COMPILER", "hip_DIR"):
            if name not in variables:
                continue
            cached_value = _cached_variable(build_dir, name)
            if cached_value and not _same_path(cached_value, variables[name]):
                switch_reason = f"{name} 已变更，已清理旧 CMake 缓存"
                break
    if switch_reason and _clear_generator_cache(build_dir):
        job.add_line(switch_reason)

    env = os.environ.copy()
    env.update({str(k): str(v) for k, v in (profile.get("env") or {}).items()})
    _add_msvc_utf8_option(env, info)
    if profile.get("backend") == "hip":
        _prepend_windows_sdk_bin(env, info)
    if profile.get("backend") == "hip" and info["rocm"]["path"]:
        rocm_path = str(info["rocm"]["path"])
        env["HIP_PATH"] = rocm_path
        env["ROCM_PATH"] = rocm_path
        rocm_bin = str(Path(rocm_path) / "bin")
        path_value = str(env.get("PATH") or "")
        if rocm_bin and rocm_bin.lower() not in path_value.lower():
            env["PATH"] = rocm_bin + os.pathsep + path_value
    # e.g. HSA_OVERRIDE_GFX_VERSION for gfx806 built as gfx803 on Linux; also needed by the
    # smoke test that runs the freshly built binary.
    plan_env = runtime_env(profile, info)
    for name, value in plan_env.items():
        env.setdefault(name, value)

    configure = [cmake, "-S", repo["path"], "-B", str(build_dir)]
    if generator:
        configure += ["-G", generator]
        if generator.startswith("Visual Studio"):
            configure += ["-A", "x64"]
    configure += [f"-D{key}={value}" for key, value in variables.items()]

    job.progress = 0.01
    job.add_line(f"构建目录：{build_dir}")
    rc = run_command(job, configure, env=env)
    if rc != 0:
        hints = diagnose(list(job.log))
        for hint in hints:
            job.add_line(f"提示：{hint}")
        raise BuildError("CMake 配置失败" + (f"（{hints[0]}）" if hints else ""))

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
    rc, commit = gitrepo.run(repo["path"], ["rev-parse", "HEAD"], 20)
    commit = commit.strip() if rc == 0 else ""
    rc, subject = gitrepo.run(repo["path"], ["log", "-1", "--format=%s"], 20)
    subject = subject.strip() if rc == 0 else ""

    short = commit[:7] or "unknown"
    dest = config.installs_dir() / f"{config.slugify(profile['name'])}-{short}"
    job.add_line(f"安装到：{dest}")
    _copy_install(build_dir, dest)
    job.progress = 0.94

    meta = {
        "schema": 1,
        "name": f"{profile['name']} · {short}",
        "kind": "built",
        "backend": profile["backend"],
        "arch": profile.get("arch", ""),
        "commit": commit,
        "commit_subject": subject,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "build_dir": str(build_dir),
        "repo_path": repo["path"],
        "tools": {
            "cmake": tools["cmake"]["version"],
            "gcc": tools["gcc"]["version"],
            "rocm": info["rocm"]["version"],
            "cuda": info["cuda"]["version"],
        },
        "cmake_vars": variables,
        "runtime_env": plan_env,
    }
    if rocm_support.legacy_mode(info):
        meta["hip_legacy"] = True
    installs.write_manifest(dest, meta)

    probed = installs.probe(dest, runtime_env=plan_env)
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
    installs.write_manifest(dest, meta)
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
    }
    install = installs.upsert(cfg, install)
    profile["last_build"] = {
        "at": install["created_at"],
        "commit": commit,
        "result": "ok",
        "install_id": install["id"],
    }
    cfg.save()
    job.result["install_id"] = install["id"]
    job.progress = 1.0
    job.add_line("完成。")
