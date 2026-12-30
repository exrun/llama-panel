"""GPU-aware ROCm / HIP SDK version guidance.

ROCm releases do not support every AMD GPU equally: RDNA4 (gfx1200/gfx1201) needs ROCm 6.4+,
RDNA2 gfx1030 was supported up to HIP SDK 6.x on Windows but dropped from the latest SDK,
Polaris (gfx803) is not supported by official ROCm 5.x+ releases. The panel therefore derives
its advice from the detected graphics card (gfx target) instead of assuming one fixed ROCm
version. A custom/community ROCm 5.7 SDK that ships gfx803 rocBLAS kernels is detected through
``rocm["supports_gfx803"]`` and handled by the legacy compatibility build (``legacy_mode``).
"""

from __future__ import annotations

import re

# gfx target -> support window. ``min_version`` / ``max_version`` are (major, minor) ROCm/HIP SDK
# bounds (None = unbounded); ``windows_max_version`` / ``windows_min_version`` override them on
# Windows where the HIP SDK support list differs from Linux. ``windows=False`` means the Windows
# HIP SDK does not officially support that target.
GFX_SUPPORT: dict[str, dict] = {
    "gfx1201": {
        "family": "RDNA4",
        "min_version": (6, 4),
        "windows": True,
        "advice": "RDNA4（RX 9070 / AI PRO R9000，gfx1201）需要 ROCm 6.4+（Windows 需新版 HIP SDK），不支持 ROCm 5.7。",
    },
    "gfx1200": {
        "family": "RDNA4",
        "min_version": (6, 4),
        "windows": True,
        "advice": "RDNA4（RX 9060，gfx1200）需要 ROCm 6.4+（Windows 需新版 HIP SDK），不支持 ROCm 5.7。",
    },
    "gfx1151": {
        "family": "RDNA3.5",
        "min_version": (6, 4),
        "windows": True,
        "advice": "Ryzen AI Max（gfx1151）需要 ROCm 6.4+ / 新版 HIP SDK。",
    },
    "gfx1150": {
        "family": "RDNA3.5",
        "min_version": (6, 4),
        "windows": True,
        "advice": "Ryzen AI 300（gfx1150）需要 ROCm 6.4+ / 新版 HIP SDK。",
    },
    "gfx1102": {
        "family": "RDNA3",
        "min_version": (5, 7),
        "windows": True,
        "advice": "RDNA3（RX 7600 / 7650，gfx1102）：ROCm 5.7 及以上均支持（Windows HIP SDK 5.7+）。",
    },
    "gfx1101": {
        "family": "RDNA3",
        "min_version": (5, 7),
        "windows": True,
        "windows_min_version": (6, 0),
        "advice": "RDNA3（RX 7800 / 7700，gfx1101）：Linux ROCm 5.7+；Windows 建议 HIP SDK 6.x/新版（5.7 未列官方支持）。",
    },
    "gfx1100": {
        "family": "RDNA3",
        "min_version": (5, 7),
        "windows": True,
        "advice": "RDNA3（RX 7900 / PRO W7900，gfx1100）：ROCm 5.7 及以上均支持（Windows HIP SDK 5.7+）。",
    },
    "gfx1030": {
        "family": "RDNA2",
        "min_version": (5, 7),
        "windows": True,
        "windows_max_version": (6, 4),
        "advice": "RDNA2（RX 6800/6900/6950 / W6800，gfx1030）：Linux ROCm 5.7+ 支持；Windows 请安装 HIP SDK 5.7–6.x（最新版已移除支持）。",
    },
    "gfx1031": {
        "family": "RDNA2",
        "min_version": (5, 4),
        "max_version": (6, 4),
        "windows": False,
        "advice": "RDNA2（RX 6700/6750，gfx1031）：仅部分 Linux ROCm 5.x–6.x 支持，Windows HIP SDK 未官方支持；建议 Vulkan 后端或 Linux ROCm 5.x–6.x。",
    },
    "gfx1032": {
        "family": "RDNA2",
        "min_version": (5, 4),
        "max_version": (6, 4),
        "windows": False,
        "advice": "RDNA2（RX 6600/6650，gfx1032）：仅部分 Linux ROCm 5.x–6.x 支持，Windows HIP SDK 未官方支持；建议 Vulkan 后端或 Linux ROCm 5.x–6.x。",
    },
    "gfx906": {
        "family": "Vega 20",
        "min_version": (4, 0),
        "max_version": (5, 7),
        "windows": False,
        "advice": "Vega 20（Radeon VII / PRO VII / MI50，gfx906）：仅旧版 ROCm 5.x（至 5.7）支持，Windows HIP SDK 不支持；建议 Linux ROCm 5.7 或 Vulkan。",
    },
    "gfx900": {
        "family": "Vega 10",
        "min_version": (2, 0),
        "max_version": (5, 7),
        "windows": False,
        "advice": "Vega 10（gfx900）：仅旧版 ROCm 支持，Windows HIP SDK 不支持；建议 Vulkan 或 CPU 后端。",
    },
    "gfx803": {
        "family": "Polaris",
        "max_version": (3, 5),
        "windows": False,
        "advice": (
            "Polaris（RX 470/480/570/580/590，gfx803）：官方 ROCm 5.x+ / HIP SDK 不支持；"
            "若安装的是含 gfx803 内核的 ROCm 5.7 社区/定制版，将启用 gfx803 兼容构建，"
            "否则请使用 Vulkan 或 CPU 后端。"
        ),
    },
    "gfx1010": {
        "family": "RDNA1",
        "min_version": (3, 5),
        "max_version": (5, 7),
        "windows": False,
        "advice": "RDNA1（RX 5700，gfx1010）仅旧版 ROCm 有限支持，Windows HIP SDK 不支持；建议 Vulkan 或 CPU 后端。",
    },
    "gfx1012": {
        "family": "RDNA1",
        "min_version": (3, 5),
        "max_version": (5, 7),
        "windows": False,
        "advice": "RDNA1（RX 5500，gfx1012）仅旧版 ROCm 有限支持，Windows HIP SDK 不支持；建议 Vulkan 或 CPU 后端。",
    },
    "gfx908": {
        "family": "CDNA (Instinct MI100)",
        "min_version": (4, 0),
        "windows": False,
        "advice": "Instinct MI100（gfx908）：Linux ROCm 4.x–7.x 按 AMD 兼容矩阵选择对应版本。",
    },
    "gfx90a": {
        "family": "CDNA2 (Instinct MI200)",
        "min_version": (5, 0),
        "windows": False,
        "advice": "Instinct MI200（gfx90a）：Linux ROCm 5.x–7.x 按 AMD 兼容矩阵选择对应版本。",
    },
    "gfx942": {
        "family": "CDNA3 (Instinct MI300)",
        "min_version": (5, 7),
        "windows": False,
        "advice": "Instinct MI300（gfx942）：Linux ROCm 5.7+ / 7.x 按 AMD 兼容矩阵选择对应版本。",
    },
    "gfx950": {
        "family": "CDNA4 (Instinct MI350)",
        "min_version": (6, 3),
        "windows": False,
        "advice": "Instinct MI350（gfx950）：Linux ROCm 6.3+ / 7.x 按 AMD 兼容矩阵选择对应版本。",
    },
}

# GPU marketing names -> gfx target, used when the platform probe has no arch yet (e.g. Windows
# without HIP SDK tools installed). More specific names must come first.
_NAME_RULES: list[tuple[str, str]] = [
    (r"rx\s*9070\b|ai\s+pro\s+r9700\b|r9700\b|r9600\b", "gfx1201"),
    (r"rx\s*9060\b|rx\s*9050\b", "gfx1200"),
    (r"rx\s*7900\b|pro\s+w7900\b|pro\s+w7800\b", "gfx1100"),
    (r"rx\s*7800\b|rx\s*7700\b|pro\s+w7700\b", "gfx1101"),
    (r"rx\s*7650\b|rx\s*7600\b", "gfx1102"),
    (r"rx\s*6950\b|rx\s*6900\b|rx\s*6800\b|pro\s+w6800\b|pro\s+v620\b", "gfx1030"),
    (r"rx\s*6750\b|rx\s*6700\b", "gfx1031"),
    (r"rx\s*6650\b|rx\s*6600\b|pro\s+w6600\b", "gfx1032"),
    (r"rx\s*5700\b|rx\s*5600\b", "gfx1010"),
    (r"rx\s*5500\b|pro\s+w5500\b", "gfx1012"),
    (r"rx\s*590\b|rx\s*580\b|rx\s*570\b|rx\s*480\b|rx\s*470\b", "gfx803"),
    (r"vega\s*10\b|vega\s*56\b|vega\s*64\b", "gfx900"),
    (r"radeon\s*vii\b|radeon\s*pro\s*vii\b|mi50\b|mi60\b", "gfx906"),
    (r"mi100\b", "gfx908"),
    (r"mi210\b|mi250\b", "gfx90a"),
    (r"mi300\b|mi325\b", "gfx942"),
    (r"mi350\b|mi355\b", "gfx950"),
]


# Closest ROCm-supported gfx target per architecture family. Used when a GPU reports a target
# that is not in GFX_SUPPORT / the ROCm support matrix (new APUs, OEM variants such as gfx806):
# llama.cpp's HIP backend compiles the generic CUDA-derived kernels for a target, so building for
# the closest supported member of the same family (plus HSA_OVERRIDE_GFX_VERSION on Linux) is the
# only way to get a usable binary without patching the compiler.
_FAMILY_FALLBACK: list[tuple[str, str, str]] = [
    (r"^gfx8", "gfx803", "GCN 4 (GFX8)"),
    (r"^gfx9", "gfx900", "GCN 5 (GFX9)"),
    (r"^gfx10[0-2]", "gfx1010", "RDNA1"),
    (r"^gfx10[3-9]", "gfx1030", "RDNA2"),
    (r"^gfx11", "gfx1100", "RDNA3"),
    (r"^gfx12", "gfx1201", "RDNA4"),
]


def normalize_arch(arch: str) -> str:
    """Extract a canonical ``gfxNNN`` token from arbitrary probe output."""
    match = re.search(r"gfx[0-9a-f]+[a-z]*", str(arch or "").lower())
    return match.group(0) if match else ""


def override_version(arch: str) -> str:
    """``gfx1030`` -> ``10.3.0`` (the ``HSA_OVERRIDE_GFX_VERSION`` format)."""
    digits = normalize_arch(arch)[3:]
    if len(digits) == 4 and digits.isdigit():
        if digits[0] == "1":
            major, minor, step = digits[:2], digits[2], digits[3]
        else:
            major, minor, step = digits[:1], digits[1], digits[2]
        return f"{int(major)}.{int(minor)}.{int(step)}"
    if len(digits) == 3 and digits.isdigit():
        return f"{int(digits[0])}.{int(digits[1])}.{int(digits[2])}"
    return ""


def _legacy_gfx803(arch: str, installed_version: str, rocm: dict | None) -> bool:
    """Whether ``arch`` is gfx803 on a ROCm 5.x SDK that actually ships gfx803 kernels."""
    if normalize_arch(arch) != "gfx803":
        return False
    rocm = rocm or {}
    if not rocm.get("supports_gfx803"):
        return False
    version_text = installed_version or str(rocm.get("version") or rocm.get("hip_version") or "")
    version = version_tuple(version_text)
    return bool(version) and (5, 0) <= version <= (5, 7)


def build_target(
    arch: str,
    installed_version: str = "",
    platform_key: str = "",
    rocm: dict | None = None,
) -> dict:
    """Decide which GPU_TARGETS to build for and which runtime overrides are needed.

    Returns keys ``arch``, ``target`` (the gfx value passed to ``GPU_TARGETS``), ``targets``,
    ``level`` (``ok`` / ``fallback`` / ``blocked`` / ``warn``), ``family``, ``compatible``,
    ``runtime_env``, ``note``, ``legacy`` and ``fallback`` (True when arch was mapped to a
    sibling target).

    Known architectures use themselves as target.  Unknown ones (e.g. gfx806) fall back to the
    closest supported target of the same family; on Linux the runtime is told to treat the GPU
    as that target via ``HSA_OVERRIDE_GFX_VERSION``.  Windows ignores/does not support that
    override, so the fallback there is experimental and the note says so.

    ``rocm`` is the detected ROCm info dict.  When a gfx803 GPU runs a custom ROCm 5.7 SDK
    with gfx803 kernels (``supports_gfx803``), the legacy compatibility build is allowed and
    reported as ``level="ok"`` with ``legacy=True``.
    """
    arch = normalize_arch(arch)
    result = {
        "arch": arch,
        "target": arch,
        "targets": [arch] if arch else [],
        "level": "ok",
        "family": "",
        "compatible": None,
        "runtime_env": {},
        "note": "",
        "legacy": False,
        "fallback": False,
    }
    if not arch:
        return result
    windows = platform_key == "windows"
    current = version_tuple(installed_version) if installed_version else ()
    spec = GFX_SUPPORT.get(arch)
    if spec is not None:
        result["family"] = str(spec.get("family", ""))
        if _legacy_gfx803(arch, installed_version, rocm):
            result.update({"level": "ok", "compatible": True, "legacy": True})
            result["note"] = (
                "ROCm 5.7 gfx803 兼容模式：检测到含 gfx803 内核的 ROCm 5.x SDK，"
                "将使用兼容编译参数直接构建 gfx803。"
            )
            return result
        windows_supported = bool(spec.get("windows", True)) if windows else True
        if windows:
            min_version = spec.get("windows_min_version", spec.get("min_version"))
            max_version = spec.get("windows_max_version", spec.get("max_version"))
        else:
            min_version = spec.get("min_version")
            max_version = spec.get("max_version")
        if windows and not windows_supported:
            result.update({"level": "blocked", "compatible": False})
            result["note"] = (
                f"Windows HIP SDK 不支持 {arch}（{result['family']}）；请改用 Vulkan 或 CPU 后端。"
            )
            return result
        if current and min_version and current < min_version:
            result.update({"level": "blocked", "compatible": False})
            result["note"] = (
                f"{arch} 需要 ROCm {_fmt(min_version)} 及以上，当前 ROCm {installed_version} 过旧。"
            )
            return result
        if current and max_version and current > max_version:
            result.update({"level": "blocked", "compatible": False})
            result["note"] = f"{arch} 最高支持 ROCm {_fmt(max_version)}，当前 ROCm {installed_version} 过新。"
            return result
        result["compatible"] = True if current else None
        return result

    family = ""
    target = ""
    for pattern, candidate, label in _FAMILY_FALLBACK:
        if re.match(pattern, arch):
            target, family = candidate, label
            break
    result["family"] = family or "未知架构"
    if not target:
        result["level"] = "warn"
        result["note"] = f"{arch} 不在 ROCm 支持列表中，也没有可用的同家族目标；建议改用 Vulkan 或 CPU 后端。"
        return result
    override = override_version(target)
    runtime_env = {}
    if override and not windows:
        runtime_env["HSA_OVERRIDE_GFX_VERSION"] = override
    result.update(
        {
            "target": target,
            "targets": [target],
            "level": "fallback",
            "compatible": True,
            "runtime_env": runtime_env,
            "fallback": True,
        }
    )
    if windows:
        result["note"] = (
            f"{arch} 不在 ROCm 官方支持列表（ROCm {installed_version or '?'} 无此目标），"
            f"将按同家族最接近的受支持目标 {target} 编译（实验性）。"
            "Windows 不支持 HSA_OVERRIDE_GFX_VERSION，运行依赖驱动把 "
            f"{arch} 调度为 {target}；若编译或运行失败，请改用 Vulkan 或 CPU 后端。"
        )
    else:
        result["note"] = (
            f"{arch} 不在 ROCm 官方支持列表，将按同家族最接近的受支持目标 {target} 编译（实验性），"
            f"运行时通过 HSA_OVERRIDE_GFX_VERSION={override or override_version(target)} "
            f"让驱动按 {target} 调度；若失败请改用 Vulkan 或 CPU 后端。"
        )
    return result


def infer_gfx(gpu_name: str) -> str:
    """Best-effort gfx target from a GPU marketing name (e.g. 'Radeon RX 7900 XTX')."""
    name = str(gpu_name or "").lower()
    for pattern, arch in _NAME_RULES:
        if re.search(pattern, name):
            return arch
    return ""


def version_tuple(text: str) -> tuple[int, ...]:
    numbers = [int(part) for part in re.findall(r"\d+", str(text or ""))]
    return tuple(numbers[:2])


def detected_amd_arch(info: dict) -> str:
    """gfx target of the first AMD GPU, from the probe or the marketing name."""
    info = info or {}
    gpus = [gpu for gpu in (info.get("gpus") or []) if gpu.get("vendor") == "amd"]
    for gpu in gpus:
        candidate = normalize_arch(str(gpu.get("arch") or ""))
        if candidate:
            return candidate
    for gpu in gpus:
        inferred = infer_gfx(str(gpu.get("name") or ""))
        if inferred:
            return inferred
    return ""


def legacy_mode(info: dict) -> bool:
    """True when the detected GPU/SDK combination uses the ROCm 5.7 gfx803 compatibility mode."""
    info = info or {}
    rocm = info.get("rocm") or {}
    installed = str(rocm.get("version") or rocm.get("hip_version") or "")
    return _legacy_gfx803(detected_amd_arch(info), installed, rocm)


def _fmt(version: tuple[int, ...]) -> str:
    return ".".join(str(part) for part in version) if version else "?"


def rocm_advice(info: dict) -> dict:
    """Return GPU-aware ROCm guidance for the detected AMD GPU and installed ROCm version.

    Keys: ``gpu``, ``arch``, ``family``, ``level`` (ok/warn/blocked/info), ``advice``,
    ``compatible`` (True/False/None when unknown or ROCm not installed), ``reason`` and
    ``installed_version``.
    """
    info = info or {}
    platform_key = str(info.get("platform") or "")
    gpus = [gpu for gpu in (info.get("gpus") or []) if gpu.get("vendor") == "amd"]
    rocm = info.get("rocm") or {}
    installed = str(rocm.get("version") or "")
    arch = ""
    gpu_name = ""
    for gpu in gpus:
        candidate = str(gpu.get("arch") or "")
        if candidate.startswith("gfx"):
            arch = candidate
            gpu_name = str(gpu.get("name") or "")
            break
    if not arch:
        for gpu in gpus:
            inferred = infer_gfx(str(gpu.get("name") or ""))
            if inferred:
                arch = inferred
                gpu_name = str(gpu.get("name") or "")
                break
    if not gpu_name and gpus:
        gpu_name = str(gpus[0].get("name") or "")

    result = {
        "gpu": gpu_name,
        "arch": arch,
        "family": "",
        "level": "info",
        "advice": "",
        "compatible": None,
        "reason": "",
        "installed_version": installed,
        "legacy": False,
    }
    if not arch:
        return result
    spec = GFX_SUPPORT.get(arch)
    if spec is not None and legacy_mode(info):
        result.update(
            {
                "family": str(spec.get("family") or "Polaris"),
                "level": "ok",
                "advice": (
                    "检测到含 gfx803 内核的 ROCm 5.7（社区/定制版）：启用 gfx803 兼容构建"
                    "（ROCm 5.7 + Clang 17 专属编译参数），可直接使用 HIP 后端，无需升级 ROCm。"
                ),
                "compatible": True,
                "reason": "",
                "legacy": True,
                "build_target": arch,
            }
        )
        return result
    if spec is None:
        plan = build_target(arch, installed, platform_key)
        result.update(
            {
                "family": str(plan.get("family") or ""),
                "level": "warn",
                "advice": str(plan.get("note") or "")
                or f"未内置 {arch} 的适配信息，请按 AMD 官方 ROCm 支持矩阵选择对应版本。",
                "compatible": plan.get("compatible"),
                "build_target": str(plan.get("target") or ""),
            }
        )
        return result

    windows = platform_key == "windows"
    windows_supported = bool(spec.get("windows", True))
    if windows:
        min_version = spec.get("windows_min_version", spec.get("min_version"))
        max_version = spec.get("windows_max_version", spec.get("max_version"))
    else:
        min_version = spec.get("min_version")
        max_version = spec.get("max_version")
    blocked = bool(max_version and (min_version is None or max_version < min_version))
    level = "blocked" if blocked else ("warn" if windows and not windows_supported else "ok")
    result.update({"family": spec.get("family", ""), "level": level, "advice": spec.get("advice", "")})

    if installed:
        current = version_tuple(installed)
        compatible = None
        reason = ""
        if windows and not windows_supported:
            compatible = False
            reason = f"Windows HIP SDK 不支持 {arch}（{spec.get('family', 'ROCm')}）"
        elif current and min_version and current < min_version:
            compatible = False
            reason = f"当前 ROCm {installed} 过旧：{arch} 需要 ROCm {_fmt(min_version)} 及以上"
        elif current and max_version and current > max_version:
            compatible = False
            reason = f"当前 ROCm {installed} 不支持 {arch}：该显卡最高支持 ROCm {_fmt(max_version)}"
        elif current:
            compatible = True
        result.update({"compatible": compatible, "reason": reason})
    return result
