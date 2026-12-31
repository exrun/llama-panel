"""Cross-toolchain compatibility rules (CUDA <-> MSVC/Visual Studio, llama.cpp <-> ROCm/HIP).

Machines in the wild ship very different combinations: CUDA 12.x/13.x with Visual Studio 2019,
2022 or 2026 Build Tools, ROCm 5.7 up to 7.x.  Two hard constraints regularly break builds even
when every tool is installed correctly:

* ``nvcc`` only accepts a subset of MSVC versions.  NVIDIA's "Windows Compiler Support" table
  lists VS 2026 (MSVC 19.5x / 18.x) support starting with CUDA 13.2; CUDA 13.1 and older only
  accept VS 2022 (17.x) / VS 2019 (16.x).  The Visual Studio generator additionally needs the
  CUDA MSBuild integration (``CUDA <ver>.props`` in ``BuildCustomizations``), otherwise CMake
  fails with ``No CUDA toolset found``.
* llama.cpp bumps the minimum HIP version over time: 5.5 -> 6.1 (2025-08) -> 6.3 (2026-11).
  The check lives in ``ggml/src/ggml-hip/CMakeLists.txt`` (``message(FATAL_ERROR "At least
  ROCM/HIP Vx.y is required")``); newer code also uses APIs that do not exist in older ROCm
  (e.g. ``__hip_fp8_e4m3`` only exists from ROCm 6.3), so lowering the gate alone is not enough.

Everything here is pure/read-only so it can be unit tested without real toolchains.
"""

from __future__ import annotations

import re
from pathlib import Path

from . import rocm_support

# Visual Studio installationVersion major -> minimum CUDA Toolkit (major, minor).
# CUDA 13.2 release notes: "Added support for new host compilers, including Microsoft Visual
# Studio 2026"; CUDA 13.5 supports MSVC 195x (VS 2026) and 193x (VS 2022).
VS_MIN_CUDA: dict[int, tuple[int, int]] = {
    18: (13, 2),
    17: (11, 0),
    16: (10, 0),
}

VS_LABELS = {
    18: "Visual Studio 2026（18.x / MSVC 19.5x）",
    17: "Visual Studio 2022（17.x / MSVC 19.3x）",
    16: "Visual Studio 2019（16.x / MSVC 19.2x）",
}

# MSBuild "MSBuild\Microsoft\VC\<dir>" for each Visual Studio major version.
_VS_MSBUILD_DIR = {18: "v180", 17: "v170", 16: "v160"}

# llama.cpp revisions that still build with older ROCm/HIP releases.
#   b12413: last tag before 278a89cb7 (2026-11-15) bumped the requirement 6.1 -> 6.3
#   b6150 : last tag before 29c8fbe4e (2025-08-13) bumped the requirement 5.5 -> 6.1
# ``min_hip`` is the requirement *of that revision*; a ROCm version >= min_hip can build it.
HIP_COMPATIBLE_TAGS: list[tuple[tuple[int, int], str, str]] = [
    ((6, 1), "b12413", "2025-08 ~ 2026-11"),
    ((5, 5), "b6150", "2025-08 之前"),
]

# CUDA 13.0 release notes: offline compilation for Maxwell, Pascal and Volta (sm_50/60/61/70)
# has been removed.  Turing (75) is the oldest remaining target.
CUDA13_MIN_COMPUTE = 75

_CUDA_ARCH_RE = re.compile(r"^\d{2,3}[a-z]?(?:-real|-virtual)?$")
_HIP_REQUIREMENT_RE = re.compile(r"hip_VERSION\s*\}?\s*VERSION_LESS\s+([0-9]+(?:\.[0-9]+)*)", re.I)


def _major_minor(version: str) -> tuple[int, int]:
    match = re.search(r"(\d+)\.(\d+)", str(version or ""))
    if not match:
        return (0, 0)
    return (int(match.group(1)), int(match.group(2)))


def _fmt(version: tuple[int, int]) -> str:
    return f"{version[0]}.{version[1]}"


# -- HIP / ROCm ------------------------------------------------------------------
def hip_source_requirement(repo_path: str | Path) -> str:
    """Minimum HIP version required by the llama.cpp checkout, read from its CMake files.

    Returns e.g. ``"6.3"``; empty string when the file is missing or has no such check (very
    old checkouts used a different layout or no gate at all).
    """
    if not repo_path:
        return ""
    cmake = Path(str(repo_path)) / "ggml" / "src" / "ggml-hip" / "CMakeLists.txt"
    try:
        text = cmake.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""
    match = _HIP_REQUIREMENT_RE.search(text)
    if not match:
        return ""
    parts = match.group(1).split(".")
    if len(parts) < 2:
        return parts[0]
    return f"{int(parts[0])}.{int(parts[1])}"


def hip_compatible_tag(rocm_version: str) -> str:
    """Newest known llama.cpp tag that still builds with this ROCm version."""
    current = _major_minor(rocm_version)
    if not current[0]:
        return ""
    for min_hip, tag, _span in HIP_COMPATIBLE_TAGS:
        if current >= min_hip:
            return tag
    return ""


def hip_compat(info: dict, repo_path: str | Path) -> dict:
    """Compare the installed ROCm version with what the llama.cpp checkout requires.

    Keys: ``required``, ``installed``, ``ok`` (True/False/None when unknown), ``reason``,
    ``advice`` and ``tag`` (suggested llama.cpp revision for the installed ROCm).
    """
    rocm = (info or {}).get("rocm") or {}
    installed = str(rocm.get("version") or "")
    required = hip_source_requirement(repo_path)
    result = {
        "required": required,
        "installed": installed,
        "ok": None,
        "reason": "",
        "advice": "",
        "tag": "",
        "legacy": False,
    }
    if not required or not installed:
        return result
    req = _major_minor(required)
    cur = _major_minor(installed)
    if not req[0] or not cur[0]:
        return result
    if cur >= req:
        result["ok"] = True
        return result
    tag = hip_compatible_tag(installed)
    if rocm_support.legacy_mode(info):
        # gfx803 compatibility build: the builder shadows the CMake HIP package version via
        # hip_DIR (no source edit, no repo switch) and applies ROCm 5.7 build flags instead of
        # requiring a newer SDK.
        result.update(
            {
                "ok": True,
                "tag": tag,
                "legacy": True,
                "advice": (
                    f"ROCm {installed} gfx803 兼容模式：当前 llama.cpp 要求 HIP {required}，"
                    "构建时会自动使用兼容编译参数与 HIP 版本兼容配置绕过版本门禁，"
                    "无需升级 ROCm，也无需切换 llama.cpp 版本。"
                ),
            }
        )
        return result
    options = [f"升级 ROCm 到 {required} 及以上"]
    if tag:
        options.append(f"或把 llama.cpp 切换到 {tag} 或更早的版本（支持 ROCm {installed}）")
    options.append("或改用 Vulkan / CPU 后端编译")
    result.update(
        {
            "ok": False,
            "tag": tag,
            "reason": (
                f"当前 llama.cpp 要求 ROCm/HIP ≥ {required}，本机 ROCm {installed} 过旧，"
                "CMake 配置会直接报 “At least ROCM/HIP V... is required”"
            ),
            "advice": "；".join(options),
        }
    )
    return result


# -- CUDA / MSVC -----------------------------------------------------------------
def visual_studio_major(generator: str) -> int | None:
    """``"Visual Studio 18 2026"`` -> 18."""
    match = re.match(r"\s*Visual Studio\s+(\d+)", str(generator or ""))
    return int(match.group(1)) if match else None


def cuda_msvc_compat(cuda_version: str, vs_major: int | None) -> dict:
    """Can nvcc from ``cuda_version`` use the MSVC shipped with this Visual Studio major?"""
    result = {"ok": None, "required": "", "reason": "", "advice": ""}
    if not cuda_version or not vs_major:
        return result
    cuda = _major_minor(cuda_version)
    if not cuda[0]:
        return result
    minimum = VS_MIN_CUDA.get(vs_major)
    if minimum and cuda < minimum:
        required = _fmt(minimum)
        label = VS_LABELS.get(vs_major, f"Visual Studio {vs_major}")
        result.update(
            {
                "ok": False,
                "required": required,
                "reason": (
                    f"CUDA {cuda_version} 不支持 {label}："
                    "CMake 的 Visual Studio 生成器会报 “No CUDA toolset found”，"
                    "Ninja 生成器会因 nvcc 的 host_config.h 报 “unsupported Microsoft Visual Studio version”"
                ),
                "advice": (
                    f"升级 CUDA Toolkit 到 {required} 及以上（推荐 13.5），"
                    "或安装 Visual Studio 2022 Build Tools 并改用 “Visual Studio 17 2022” 生成器；"
                    "也可改用 Ninja 生成器（仍需 nvcc 支持该 MSVC，必要时只能加 -allow-unsupported-compiler，不推荐）"
                ),
            }
        )
        return result
    result["ok"] = True
    return result


def _installed_generators(info: dict) -> list[str]:
    msvc = ((info or {}).get("tools") or {}).get("msvc") or {}
    generators = [str(item) for item in (msvc.get("generators") or []) if item]
    if not generators and msvc.get("generator"):
        generators = [str(msvc["generator"])]
    return generators


def pick_generator_for_cuda(generator: str, info: dict) -> str:
    """Prefer an installed Visual Studio generator that the detected CUDA version supports.

    Example: CUDA 13.1 + VS 2026 (18.x) + VS 2022 (17.x) both installed -> keep 17 2022.
    Returns the original generator when nothing better is known.
    """
    if (info.get("platform") or "") != "windows" or not generator.startswith("Visual Studio"):
        return generator
    cuda_version = str(((info.get("cuda") or {}).get("version")) or "")
    if not cuda_version:
        return generator
    if cuda_msvc_compat(cuda_version, visual_studio_major(generator)).get("ok") is not False:
        return generator
    for candidate in _installed_generators(info):
        if candidate == generator:
            continue
        if cuda_msvc_compat(cuda_version, visual_studio_major(candidate)).get("ok") is not False:
            return candidate
    return generator


def cuda_advice(info: dict) -> dict:
    """GPU/driver-independent CUDA <-> Visual Studio advice for the environment page."""
    result = {"level": "info", "compatible": None, "reason": "", "advice": "", "generator": ""}
    if (info or {}).get("platform") != "windows":
        return result
    cuda = (info or {}).get("cuda") or {}
    version = str(cuda.get("version") or "")
    if not cuda.get("installed") or not version:
        return result
    generators = _installed_generators(info)
    if not generators:
        return result
    first_problem: dict = {}
    for generator in generators:
        check = cuda_msvc_compat(version, visual_studio_major(generator))
        if check.get("ok") is not False:
            result.update({"level": "ok", "compatible": True, "generator": generator})
            if generator != generators[0]:
                result["advice"] = f"CUDA {version} 不支持 {generators[0]}，CUDA 构建会自动使用 {generator}"
            return result
        first_problem = first_problem or check
    result.update(
        {
            "level": "warn",
            "compatible": False,
            "reason": first_problem.get("reason", ""),
            "advice": first_problem.get("advice", ""),
        }
    )
    return result


def cuda_vs_integration(info: dict, generator: str, cuda_version: str) -> dict:
    """Check that CUDA's MSBuild integration files exist for the Visual Studio generator.

    The Visual Studio generator drives nvcc through MSBuild and needs ``CUDA <ver>.props`` in
    the VS instance's ``BuildCustomizations`` directory; without it CMake fails with
    ``No CUDA toolset found``.  CUDA's installer only copies them into VS versions it supports
    and only when "Visual Studio Integration" is selected.

    Keys: ``checked`` (False when the VS path is unknown, e.g. in unit tests), ``ok``,
    ``path``, ``available`` (installed CUDA integration versions), ``advice``.
    """
    result = {"checked": False, "ok": None, "path": "", "available": [], "advice": ""}
    if (info or {}).get("platform") != "windows" or not generator.startswith("Visual Studio"):
        return result
    major = visual_studio_major(generator)
    vc_dir = _VS_MSBUILD_DIR.get(major or 0)
    msvc = ((info.get("tools") or {}).get("msvc")) or {}
    install_path = ""
    generator_paths = msvc.get("generator_paths")
    if isinstance(generator_paths, dict):
        install_path = str(generator_paths.get(generator) or "")
    if not install_path:
        installations = msvc.get("installations")
        if isinstance(installations, list):
            for item in installations:
                if isinstance(item, dict) and str(item.get("generator") or "") == generator:
                    install_path = str(item.get("path") or "")
                    break
    if not install_path:
        # Older snapshots only record the newest VS instance. Only reuse it when it actually
        # belongs to the requested generator, otherwise an auto-switch to VS 2022 would check
        # VS 2026's BuildCustomizations and report a false mismatch on multi-VS machines.
        primary = str(msvc.get("generator") or "")
        known = [str(item) for item in (msvc.get("generators") or []) if item]
        has_mapping = isinstance(generator_paths, dict) and bool(generator_paths)
        if not has_mapping and (not primary or primary == generator or len(known) <= 1):
            install_path = str(msvc.get("install_path") or "")
    if not vc_dir or not install_path:
        return result
    path = Path(install_path) / "MSBuild" / "Microsoft" / "VC" / vc_dir / "BuildCustomizations"
    if not path.is_dir():
        result.update(
            {
                "checked": True,
                "ok": False,
                "path": str(path),
                "advice": (
                    f"未找到 {generator} 的 CUDA 集成目录（{path}）："
                    "请重新运行 CUDA 安装程序勾选 Visual Studio Integration，"
                    "或安装 Visual Studio 2022 Build Tools / 改用 Ninja 生成器"
                ),
            }
        )
        return result
    try:
        available = sorted(
            child.name[len("CUDA ") : -len(".props")]
            for child in path.glob("CUDA *.props")
            if ".Version." not in child.name
        )
    except OSError:
        available = []
    wanted = _major_minor(cuda_version)
    ok = any(_major_minor(item) == wanted for item in available)
    result.update({"checked": True, "ok": ok, "path": str(path), "available": available})
    if not ok:
        installed = "、".join(available) if available else "无"
        result["advice"] = (
            f"{generator} 的 BuildCustomizations 里没有 CUDA {cuda_version} 的集成文件"
            f"（现有：{installed}）。CUDA 安装程序只会为它支持的 VS 版本写入集成；"
            "请升级 CUDA（VS 2026 需要 13.2+）或改用 Ninja 生成器"
        )
    return result


# -- CUDA architecture ------------------------------------------------------------
def cuda_arch_problem(arch: str, cuda_version: str = "") -> str:
    """Return a user-facing problem for ``CMAKE_CUDA_ARCHITECTURES``, or '' when fine."""
    value = str(arch or "").strip()
    if not value or value == "native":
        return ""
    if not _CUDA_ARCH_RE.match(value):
        return (
            f"CMAKE_CUDA_ARCHITECTURES 的值 “{value}” 格式无效："
            "应填纯数字计算能力（RTX 3060 为 86），不要写 sm_86 / compute_86"
        )
    base = int(re.match(r"\d+", value).group(0))
    if _major_minor(cuda_version)[0] >= 13 and base < CUDA13_MIN_COMPUTE:
        return (
            f"CUDA {cuda_version} 已移除对计算能力 {base} 的支持（Maxwell / Pascal / Volta）；"
            "请改用 CUDA 12.x，或改用 Vulkan / CPU 后端"
        )
    return ""
