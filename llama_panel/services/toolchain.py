"""Compiler toolchain checks and cross-platform automatic installation.

The panel can install missing build prerequisites without asking the user to type shell
commands: portable CMake (all platforms), portable Ninja (all platforms), MinGit on Windows,
MSVC Build Tools, CUDA Toolkit, Vulkan SDK, Linux packages via the distro package manager
(pkexec/sudo) and Xcode Command Line Tools on macOS.
"""

from __future__ import annotations

import hashlib
import os
import platform as _platform
import shlex
import shutil
import tarfile
import threading
import time
import zipfile
from pathlib import Path

from ..platform import current as current_platform
from ..platform.base import is_file_safe
from ..platform.base import run as _run_tool
from . import compat, detect, downloader, rocm_support
from .tasks import Cancelled, capture, run_command

LABELS = {
    "git": "Git",
    "cmake": "CMake",
    "ninja": "Ninja",
    "compiler": "C/C++ 编译器",
    "cuda": "CUDA Toolkit",
    "vulkan": "Vulkan SDK",
    "rocm": "ROCm / HIP SDK",
}

DESCRIPTIONS = {
    "git": "克隆 llama.cpp 仓库、获取更新",
    "cmake": "生成构建文件（CMake）",
    "ninja": "生成构建文件（Ninja；Windows HIP 构建必需）",
    "compiler": "编译 C/C++ 源码",
    "cuda": "NVIDIA 显卡加速（nvcc）",
    "vulkan": "跨厂商 GPU 加速（glslc + Vulkan SDK）",
    "rocm": "AMD 显卡加速（HIP / ROCm）",
}

STATE_READY = "ready"
STATE_MISSING = "missing"
STATE_BROKEN = "broken"
STATE_INCOMPATIBLE = "incompatible"
STATE_UNAVAILABLE = "unavailable"

# Cached downloads that belong to a component (removed when cleaning up a broken install).
DOWNLOAD_CACHE_PATTERNS = {
    "cmake": ("cmake-*.zip", "cmake-*.tar.gz"),
    "ninja": ("ninja-*.zip",),
    "git": ("MinGit-*.zip",),
    "compiler": ("vs_BuildTools.exe",),
    "vulkan": ("vulkansdk-windows-X64-*.exe",),
}

CMAKE_ASSET_SUFFIX = {
    ("windows", "x86_64"): "windows-x86_64.zip",
    ("linux", "x86_64"): "linux-x86_64.tar.gz",
    ("linux", "aarch64"): "linux-aarch64.tar.gz",
    ("darwin", "universal"): "macos-universal.tar.gz",
}

NINJA_ASSET_SUFFIX = {
    ("windows", "x86_64"): "ninja-win.zip",
    ("windows", "aarch64"): "ninja-winarm64.zip",
    ("linux", "x86_64"): "ninja-linux.zip",
    ("linux", "aarch64"): "ninja-linux-aarch64.zip",
    ("darwin", "universal"): "ninja-mac.zip",
}

VS_BOOTSTRAPPER_URL = "https://aka.ms/vs/17/release/vs_BuildTools.exe"
WINGET_PACKAGES = {"cuda": "Nvidia.CUDA"}
VULKAN_SDK_LATEST_URL = "https://sdk.lunarg.com/sdk/download/latest/windows/vulkan_sdk.exe"
VULKAN_SDK_FILES_URL = "https://vulkan.lunarg.com/sdk/files.json"
WINGET_ALREADY_INSTALLED_RC = 0x8A15002B  # APPINSTALLER_CLI_ERROR_UPDATE_NOT_APPLICABLE

# Used only when the GitHub release API cannot be reached through any route/mirror.
FALLBACK_RELEASES = {
    "Kitware/CMake": (
        "v4.5.2",
        [
            {
                "name": f"cmake-4.5.2-{suffix}",
                "url": f"https://github.com/Kitware/CMake/releases/download/v4.5.2/cmake-4.5.2-{suffix}",
                "size": 0,
            }
            for suffix in (
                "windows-x86_64.zip",
                "linux-x86_64.tar.gz",
                "linux-aarch64.tar.gz",
                "macos-universal.tar.gz",
            )
        ],
    ),
    "git-for-windows/git": (
        "v2.56.1.windows.2",
        [
            {
                "name": "MinGit-2.56.1.2-64-bit.zip",
                "url": "https://github.com/git-for-windows/git/releases/download/v2.56.1.windows.2/MinGit-2.56.1.2-64-bit.zip",
                "size": 0,
            }
        ],
    ),
    "ninja-build/ninja": (
        "v1.13.2",
        [
            {
                "name": name,
                "url": f"https://github.com/ninja-build/ninja/releases/download/v1.13.2/{name}",
                "size": 0,
            }
            for name in (
                "ninja-win.zip",
                "ninja-winarm64.zip",
                "ninja-linux.zip",
                "ninja-linux-aarch64.zip",
                "ninja-mac.zip",
            )
        ],
    ),
}


class ToolchainError(RuntimeError):
    pass


def _platform_key(info: dict | None = None) -> str:
    return (info or {}).get("platform") or current_platform().key


def component_label(component_id: str, key: str) -> str:
    if component_id == "compiler":
        if key == "windows":
            return "MSVC Build Tools（Visual Studio）"
        if key == "darwin":
            return "Xcode Command Line Tools"
        return "C/C++ 编译器"
    return LABELS.get(component_id, component_id)


def _arch_name() -> str:
    machine = _platform.machine().lower()
    if machine in ("x86_64", "amd64", "x64"):
        return "x86_64"
    if machine in ("aarch64", "arm64"):
        return "aarch64"
    return machine


def _linux_pm() -> str:
    for name in ("apt-get", "pacman", "dnf", "zypper"):
        if shutil.which(name):
            return name
    return ""


def _winget_path() -> str:
    # Prefer the canonical absolute App Installer alias location: PATH order can change and a
    # Store stub earlier on PATH must not shadow a real winget install.
    local = os.environ.get("LOCALAPPDATA")
    if local:
        candidate = Path(local) / "Microsoft" / "WindowsApps" / "winget.exe"
        if is_file_safe(candidate):
            return str(candidate)
    found = shutil.which("winget")
    if found and is_file_safe(found):
        return found
    return ""


def _size_admin(component_id: str, key: str) -> tuple[str, bool]:
    if component_id == "cmake":
        return "约 55–90 MB", False
    if component_id == "ninja":
        return "约 2 MB", False
    if component_id == "git":
        if key == "windows":
            return "约 50 MB", False
        if key == "darwin":
            return "约 1.5–3 GB（含 Xcode 命令行工具）", False
        return "约 10–30 MB", True
    if component_id == "compiler":
        if key == "windows":
            return "约 4–8 GB", True
        if key == "darwin":
            return "约 1.5–3 GB", False
        return "约 100–300 MB", True
    if component_id == "cuda":
        if key == "windows":
            return "约 3–4 GB", True
        return "约 3–5 GB", True
    if component_id == "vulkan":
        if key == "windows":
            return "约 280 MB", True
        if key == "linux":
            return "约 100–300 MB", True
        return "约 500 MB", False
    if component_id == "rocm":
        return "约 5–8 GB", True
    return "大小未知", False


def _install_support(component_id: str, key: str, info: dict) -> tuple[bool, str]:
    """Return (installable, manual hint)."""
    if component_id == "cmake":
        return True, ""
    if component_id == "ninja":
        if key in ("windows", "linux", "darwin"):
            return True, ""
        return False, "请从 https://github.com/ninja-build/ninja/releases 下载 Ninja"
    if component_id == "git":
        if key == "windows":
            return True, ""
        if key == "darwin":
            return True, ""
        if _linux_pm():
            return True, ""
        return False, "未找到 apt/dnf/pacman/zypper，请用系统包管理器安装 git"
    if component_id == "compiler":
        if key == "windows":
            return True, ""
        if key == "darwin":
            return True, ""
        if _linux_pm():
            return True, ""
        return False, "未找到 apt/dnf/pacman/zypper，请手动安装 gcc/g++ 与 make"
    if component_id == "cuda":
        if key == "windows":
            if _winget_path():
                return True, ""
            return False, "未找到 winget，请手动安装：https://developer.nvidia.com/cuda-downloads"
        if key == "darwin":
            return False, "macOS 不支持 CUDA，请使用 Metal 后端"
        pm = _linux_pm()
        if pm in ("apt-get", "pacman", "dnf"):
            return True, ""
        return False, "请手动安装 CUDA Toolkit：https://developer.nvidia.com/cuda-downloads"
    if component_id == "vulkan":
        if key == "windows":
            return True, ""
        if key == "darwin":
            return False, "请从 https://vulkan.lunarg.com/sdk/home 下载 macOS Vulkan SDK"
        pm = _linux_pm()
        if pm in ("apt-get", "pacman"):
            return True, ""
        if pm == "dnf":
            return True, ""
        return False, "请安装 Vulkan SDK（libvulkan-dev、vulkan-tools、glslc）"
    if component_id == "rocm":
        if key == "linux" and _linux_pm() == "pacman":
            return True, ""
        if key == "windows":
            return (
                False,
                "请安装 AMD ROCm HIP SDK：https://www.amd.com/en/developer/resources/rocm-hub/hip-sdk.html",
            )
        return False, "请参考 ROCm 安装文档：https://rocm.docs.amd.com/projects/install-on-linux/"
    return False, "无法自动安装"


def _tool_usable(tool: dict) -> bool:
    """Whether a probed tool is present and passed its usability check.

    Probe dictionaries from the platform layer carry ``ok``; minimal dicts without it (older
    snapshots, tests) fall back to "path exists".
    """
    if not tool or not tool.get("path"):
        return False
    if "ok" in tool:
        return bool(tool.get("ok"))
    return True


def _path_exists(path: Path) -> bool:
    try:
        return path.exists()
    except OSError:
        return False


def _msvc_component_gaps(msvc: dict) -> list[str]:
    """Missing MSVC sub-components reported by a real probe.

    Older snapshots and test fixtures only carry cl.exe/vcruntime.h fields; absent ``link_ok``,
    ``sdk_ok``, ``sdk_missing`` and ``mt_ok`` keys mean "not checked" rather than broken.
    """
    gaps: list[str] = []
    if msvc.get("link_ok") is False:
        gaps.append("缺少 link.exe（MSVC 链接器，应与 cl.exe 同目录）")
    raw_missing = msvc.get("sdk_missing") or []
    if isinstance(raw_missing, str):
        raw_missing = [raw_missing]
    sdk_missing = [str(item) for item in raw_missing if item]
    if msvc.get("sdk_ok") is False or sdk_missing:
        if sdk_missing:
            gaps.append("Windows SDK 不完整：" + "、".join(sdk_missing))
        else:
            gaps.append("Windows SDK 不完整（缺少 Windows 头文件、导入库或 mt.exe）")
    elif msvc.get("mt_ok") is False:
        gaps.append("缺少 Windows SDK 清单工具 mt.exe")
    return gaps


def managed_component_paths(component_id: str) -> list[Path]:
    """Panel-owned files/directories for a component (safe to delete before reinstalling)."""
    managed = current_platform().managed_tools_dir()
    paths = {
        "cmake": [managed / "cmake", managed / ".cmake.extract"],
        "ninja": [managed / "ninja", managed / ".ninja.extract"],
        "git": [managed / "git", managed / ".git.extract"],
    }.get(component_id, [])
    return [Path(path) for path in paths]


def download_cache_files(component_id: str) -> list[Path]:
    patterns = DOWNLOAD_CACHE_PATTERNS.get(component_id, ())
    if not patterns:
        return []
    downloads = current_platform().cache_dir() / "downloads"
    files: list[Path] = []
    for pattern in patterns:
        try:
            files.extend(p for p in sorted(downloads.glob(pattern)) if p.is_file())
        except OSError:
            continue
    return files


def cleanup_component(component_id: str, job=None, info: dict | None = None) -> list[str]:
    """Remove panel-managed remnants of a component so it can be reinstalled from scratch.

    Only files under the panel data/cache directories are deleted; system-wide installs are left
    alone (the reinstall runs the installer again to overwrite/repair them).
    """
    removed: list[str] = []
    targets = [*managed_component_paths(component_id), *download_cache_files(component_id)]
    for target in targets:
        try:
            if target.is_dir():
                shutil.rmtree(target)
                removed.append(str(target))
            elif target.is_file():
                target.unlink()
                removed.append(str(target))
        except OSError as exc:
            if job is not None:
                job.add_line(f"清理 {target} 失败：{exc}")
    if job is not None:
        label = component_label(component_id, _platform_key(info))
        if removed:
            job.add_line(f"已清理 {label} 残余文件：" + "、".join(removed))
        else:
            job.add_line(f"未发现面板管理的 {label} 残余文件；将重新运行系统安装程序进行覆盖/修复。")
    return removed


def _entry(
    component_id: str,
    key: str,
    info: dict,
    *,
    required: bool,
    ok: bool,
    applicable: bool,
    path: str = "",
    version: str = "",
    missing_detail: str = "",
    broken: bool = False,
    incompatible: bool = False,
    problems: list[str] | None = None,
    check: str = "",
    recommendation: str = "",
    fix_action: str = "",
) -> dict:
    label = component_label(component_id, key)
    installable, install_hint = _install_support(component_id, key, info)
    if component_id == "compiler" and key == "darwin" and not ok:
        # Xcode Command Line Tools include clang, make and git.
        installable, install_hint = _install_support("git", key, info)
    size, admin = _size_admin(component_id, key)
    problems = list(problems or [])
    if ok and incompatible:
        state = STATE_INCOMPATIBLE
        detail = path
        if version:
            detail = f"{detail} · {version}" if detail else version
        reason = "；".join(problems) or missing_detail or "版本或硬件组合不兼容"
        detail = f"{detail} · 不兼容：{reason}" if detail else f"不兼容：{reason}"
        check = check or "兼容性检测未通过"
    elif ok:
        state = STATE_READY
        detail = path
        if version:
            detail = f"{detail} · {version}" if detail else version
        check = check or "可用性检测通过"
    elif not applicable:
        state = STATE_UNAVAILABLE
        detail = "未检测到对应硬件，当前不需要"
        check = "不适用（未检测到对应硬件）"
    elif broken:
        state = STATE_BROKEN
        reason = "；".join(problems) or missing_detail or "安装不完整"
        detail = f"检测到不完整或不可用的安装：{reason}"
        check = "可用性检测未通过"
        if installable:
            detail += f" · 可清理残余并完整重装（{size}"
            detail += "，需要管理员权限）" if admin else "，无需管理员权限）"
        elif install_hint:
            detail += f" · {install_hint}"
    else:
        state = STATE_MISSING
        detail = missing_detail or "未安装"
        check = "未安装（尚未进行可用性检测）"
        if installable:
            detail += f" · 可自动安装（{size}"
            detail += "，需要管理员权限）" if admin else "，无需管理员权限）"
        elif install_hint:
            detail += f" · {install_hint}"
    removable = any(_path_exists(item) for item in managed_component_paths(component_id))
    usable = bool(ok and not incompatible)
    return {
        "id": component_id,
        "label": label,
        "description": DESCRIPTIONS.get(component_id, ""),
        "required": required,
        "ok": usable,
        "state": state,
        "broken": state == STATE_BROKEN,
        "incompatible": state == STATE_INCOMPATIBLE,
        "applicable": bool(applicable),
        "path": path if ok else "",
        "version": version if ok else "",
        "detail": detail,
        "check": check,
        "recommendation": recommendation,
        "fix_action": (fix_action or recommendation) if state == STATE_INCOMPATIBLE else "",
        "problems": problems,
        "missing_detail": missing_detail,
        "installable": bool(installable),
        "install_hint": install_hint,
        "size": size,
        "admin": bool(admin),
        "removable": removable,
    }


def status(info: dict | None = None) -> list[dict]:
    info = info if info is not None else detect.detect()
    key = _platform_key(info)
    tools = info.get("tools") or {}
    gpus = info.get("gpus") or []
    entries: list[dict] = []

    git = tools.get("git") or {}
    git_path = str(git.get("path", "") or "")
    git_ok = _tool_usable(git)
    git_broken = bool(git_path and not git_ok)
    git_problem = str(git.get("error") or "git --version 执行失败")
    entries.append(
        _entry(
            "git",
            key,
            info,
            required=True,
            ok=git_ok,
            applicable=True,
            path=git_path,
            version=str(git.get("version", "") or ""),
            missing_detail=git_problem if git_broken else "未安装",
            broken=git_broken,
            problems=[git_problem] if git_broken else [],
            check="可用性检测通过（git --version）",
        )
    )

    cmake = tools.get("cmake") or {}
    cmake_path = str(cmake.get("path", "") or "")
    cmake_ok = _tool_usable(cmake)
    cmake_broken = bool(cmake_path and not cmake_ok)
    cmake_problem = str(cmake.get("error") or "cmake --version 执行失败")
    entries.append(
        _entry(
            "cmake",
            key,
            info,
            required=True,
            ok=cmake_ok,
            applicable=True,
            path=cmake_path,
            version=str(cmake.get("version", "") or ""),
            missing_detail=cmake_problem if cmake_broken else "未安装",
            broken=cmake_broken,
            problems=[cmake_problem] if cmake_broken else [],
            check="可用性检测通过（cmake --version 与 Modules 完整）",
        )
    )

    ninja = tools.get("ninja") or {}
    ninja_path = str(ninja.get("path", "") or "")
    ninja_ok = _tool_usable(ninja)
    ninja_broken = bool(ninja_path and not ninja_ok)
    ninja_problem = str(ninja.get("error") or "ninja --version 执行失败")
    entries.append(
        _entry(
            "ninja",
            key,
            info,
            required=False,
            ok=ninja_ok,
            applicable=key == "windows" or bool(ninja_path),
            path=ninja_path,
            version=str(ninja.get("version", "") or ""),
            missing_detail=ninja_problem if ninja_broken else "未安装",
            broken=ninja_broken,
            problems=[ninja_problem] if ninja_broken else [],
            check="可用性检测通过（ninja --version）",
        )
    )

    compiler_problems: list[str] = []
    compiler_detected = False
    if key == "windows":
        msvc = tools.get("msvc") or {}
        cl = tools.get("cl") or {}
        compiler_path = str(msvc.get("path") or cl.get("path") or "")
        compiler_version = str(msvc.get("version") or cl.get("version") or "")
        if compiler_version:
            compiler_version = f"MSVC {compiler_version}"
        if "ok" in msvc:
            compiler_ok = bool(compiler_path) and bool(msvc.get("ok"))
            compiler_error = str(msvc.get("error") or "MSVC 编译器无法运行")
        elif "ok" in cl:
            compiler_ok = bool(compiler_path) and bool(cl.get("ok"))
            compiler_error = str(cl.get("error") or "MSVC 编译器无法运行")
        else:
            compiler_ok = bool(compiler_path)
            compiler_error = "MSVC 编译器无法运行"
        # A working cl.exe + vcruntime.h is not enough on Windows: CMake also needs link.exe,
        # the Windows SDK headers/import libs and mt.exe (or rc.exe). Only flags present in a
        # real probe trigger this; legacy fixtures without those keys keep the old result.
        msvc_detected = bool(compiler_path or msvc.get("install_path") or cl.get("path"))
        msvc_gaps = _msvc_component_gaps(msvc) if msvc_detected else []
        compiler_detected = msvc_detected
        compiler_missing = "未找到带 C++ 工具链的 Visual Studio / Build Tools"
        if msvc_gaps:
            compiler_ok = False
        if compiler_detected and not compiler_ok:
            parts: list[str] = []
            if not (bool(compiler_path) and bool(msvc.get("ok", cl.get("ok", True)))):
                parts.append(compiler_error)
            parts.extend(msvc_gaps)
            compiler_problems = parts or [compiler_error]
            compiler_missing = "；".join(compiler_problems)
            compiler_path = str(msvc.get("path") or cl.get("path") or msvc.get("install_path") or "")
    elif key == "darwin":
        xcode = tools.get("xcode") or {}
        compiler_path = str(xcode.get("path", "") or "")
        compiler_version = ""
        compiler_ok = bool(compiler_path) and bool(xcode.get("ok", True))
        compiler_detected = bool(compiler_path)
        compiler_missing = str(xcode.get("error") or "未安装 Xcode Command Line Tools")
        if compiler_detected and not compiler_ok:
            compiler_problems = [compiler_missing]
    else:

        def pick(names):
            for name in names:
                tool = tools.get(name) or {}
                if tool.get("path"):
                    return tool
            return {}

        c_tool = pick(("gcc", "clang", "cc"))
        cxx_tool = pick(("g++", "clang++", "c++"))
        build_tool = pick(("make", "ninja"))
        c_ok = _tool_usable(c_tool)
        cxx_ok = _tool_usable(cxx_tool)
        build_ok = _tool_usable(build_tool)
        compiler_ok = c_ok and cxx_ok and build_ok
        compiler_detected = bool(c_tool or cxx_tool or build_tool)
        compiler_path = str(c_tool.get("path") or cxx_tool.get("path") or build_tool.get("path") or "")
        compiler_version = ""
        if compiler_ok:
            driver = cxx_tool.get("path") or c_tool.get("path")
            compiler_version = str(
                (tools.get("g++") or tools.get("clang++") or cxx_tool).get("version") or ""
            )
            if not compiler_version and driver:
                compiler_version = Path(driver).name
        missing_parts = []
        for label, tool, good in (
            ("C 编译器", c_tool, c_ok),
            ("C++ 编译器", cxx_tool, cxx_ok),
            ("make/ninja", build_tool, build_ok),
        ):
            if not tool.get("path"):
                missing_parts.append(label)
            elif not good:
                compiler_problems.append(f"{label}不可用：{tool.get('error') or '执行失败'}")
        if compiler_ok:
            compiler_missing = "未安装"
        elif missing_parts and not compiler_problems:
            compiler_missing = "缺少 " + "、".join(missing_parts)
        else:
            parts = list(compiler_problems)
            if missing_parts:
                parts.append("缺少 " + "、".join(missing_parts))
            compiler_missing = "；".join(parts)
    entries.append(
        _entry(
            "compiler",
            key,
            info,
            required=True,
            ok=compiler_ok,
            applicable=True,
            path=compiler_path,
            version=compiler_version,
            missing_detail=compiler_missing,
            broken=bool(compiler_detected and not compiler_ok),
            problems=compiler_problems,
            check="可用性检测通过（编译器可正常运行）",
        )
    )

    cuda = info.get("cuda") or {}
    cuda_ok = bool(cuda.get("installed"))
    has_nvidia = any(gpu.get("vendor") == "nvidia" for gpu in gpus)
    cuda_detected = bool(cuda.get("detected") or cuda.get("nvcc") or cuda.get("path"))
    cuda_path = str(cuda.get("nvcc") or cuda.get("path") or "")
    cuda_version = str(cuda.get("version") or "")
    if cuda_ok and cuda.get("arch"):
        cuda_version = f"CUDA {cuda_version}" if cuda_version else "CUDA"
        cuda_version += f" · 计算能力 {cuda['arch']}"
    elif cuda_ok and cuda_version:
        cuda_version = f"CUDA {cuda_version}"
    cuda_advice: dict = {}
    cuda_recommendation = ""
    if cuda_ok:
        # nvcc only supports a subset of MSVC versions (Visual Studio 2026 needs CUDA >= 13.2);
        # surface the mismatch as an incompatible state instead of reporting "ready".
        cuda_advice = compat.cuda_advice(info)
        cuda_recommendation = str(cuda_advice.get("advice") or "")
    cuda_incompatible = bool(cuda_ok and cuda_advice.get("compatible") is False)
    cuda_problems = []
    if cuda_incompatible:
        cuda_problems = [str(cuda_advice.get("reason") or "CUDA 与当前 Visual Studio 生成器不兼容")]
    elif not cuda_ok and cuda_detected:
        cuda_problems = [str(cuda.get("error") or "nvcc 无法运行或版本解析失败")]
    cuda_check = "可用性检测通过（nvcc --version）"
    if cuda_incompatible:
        cuda_check = "兼容性检测未通过（CUDA 与当前 Visual Studio 生成器不兼容）"
    if cuda_recommendation:
        cuda_check += "；" + cuda_recommendation
    entries.append(
        _entry(
            "cuda",
            key,
            info,
            required=False,
            ok=cuda_ok,
            applicable=key in ("windows", "linux") and (cuda_ok or cuda_detected or has_nvidia),
            path=cuda_path,
            version=cuda_version,
            missing_detail=cuda_problems[0] if cuda_problems else "未检测到 nvcc（CUDA Toolkit）",
            broken=bool(cuda_detected and not cuda_ok),
            incompatible=cuda_incompatible,
            problems=cuda_problems,
            recommendation=cuda_recommendation,
            fix_action=cuda_recommendation,
            check=cuda_check,
        )
    )

    vulkan = info.get("vulkan") or {}
    glslc = str(vulkan.get("glslc") or "")
    glslc_ok = bool(glslc) and bool(vulkan.get("glslc_ok", True))
    headers = bool(vulkan.get("headers"))
    loader = bool(vulkan.get("loader"))
    raw_icds = vulkan.get("icds")
    icds = [str(item) for item in (raw_icds or []) if item]
    # Linux needs at least one ICD JSON (platform.linux.vulkan() bases availability on it);
    # Windows only checks the loader and SDK files, so its empty icds placeholder is ignored.
    linux_icds_required = key == "linux" and raw_icds is not None
    vulkan_ok = glslc_ok and headers and loader
    if linux_icds_required and not icds:
        vulkan_ok = False
    probe_available = vulkan.get("available")
    if probe_available is False:
        vulkan_ok = False
    elif probe_available is True and linux_icds_required and not icds:
        vulkan_ok = False
    vulkan_detected = bool(
        vulkan.get("detected") or glslc or vulkan.get("sdk") or headers or loader or vulkan.get("icds")
    )
    missing_vulkan = []
    if not glslc:
        missing_vulkan.append("glslc")
    elif not glslc_ok:
        missing_vulkan.append(f"glslc 无法运行（{vulkan.get('glslc_error') or '执行失败'}）")
    if not headers:
        missing_vulkan.append("Vulkan 头文件")
    if not loader:
        missing_vulkan.append("Vulkan loader")
    if linux_icds_required and not icds:
        missing_vulkan.append("Vulkan ICD（/usr/share/vulkan/icd.d/*.json）")
    if not vulkan_ok and not missing_vulkan:
        missing_vulkan.append("Vulkan 运行环境不可用（available=False）")
    vulkan_check = "可用性检测通过（glslc 可运行 + 头文件 + loader"
    if key == "linux":
        vulkan_check += " + Vulkan ICD"
    vulkan_check += "）"
    if key == "linux" and icds:
        vulkan_check += "；ICD：" + "、".join(icds)
    entries.append(
        _entry(
            "vulkan",
            key,
            info,
            required=False,
            ok=vulkan_ok,
            applicable=(key in ("windows", "linux") and (vulkan_ok or vulkan_detected or bool(gpus)))
            or (key == "darwin" and (vulkan_ok or vulkan_detected)),
            path=str(vulkan.get("glslc") or vulkan.get("sdk") or ""),
            version="",
            missing_detail="缺少 " + "、".join(missing_vulkan) if missing_vulkan else "未安装",
            broken=bool(vulkan_detected and not vulkan_ok),
            problems=missing_vulkan if vulkan_detected and not vulkan_ok else [],
            check=vulkan_check,
        )
    )

    rocm = info.get("rocm") or {}
    advice = rocm_support.rocm_advice(info)
    recommendation = str(advice.get("advice") or "")
    hip_ok = bool(rocm.get("installed"))
    rocm_detected = bool(rocm.get("detected") or rocm.get("hipcc") or rocm.get("path") or rocm.get("clang"))
    rocm_incompatible = bool(hip_ok and advice.get("compatible") is False)
    rocm_problems = []
    if rocm_incompatible:
        rocm_problems = [str(advice.get("reason") or "当前 ROCm 版本与显卡不匹配")]
    elif not hip_ok and rocm_detected:
        rocm_problems = [str(rocm.get("error") or "hipcc / ROCm 不可用")]
    rocm_version = ""
    if hip_ok:
        rocm_version = f"ROCm {rocm.get('version') or '已安装'}"
        if advice.get("legacy"):
            rocm_version += "（gfx803 兼容）"
    rocm_check = "可用性检测通过（hipcc / hipconfig）"
    if rocm_incompatible:
        rocm_check = "兼容性检测未通过（ROCm 与当前显卡不兼容）"
    elif hip_ok and advice.get("arch"):
        rocm_check += f"；适配 {advice['arch']}"
        if advice.get("legacy"):
            rocm_check += "（ROCm 5.7 gfx803 兼容模式）"
    # Real-probe extras (older fixtures omit these keys and keep the historical text): Clang
    # major, gfx803 kernel support and the compatible MSVC STL used by Windows HIP builds.
    try:
        clang_major = int(rocm.get("clang_major") or 0)
    except (TypeError, ValueError):
        clang_major = 0
    compat_stl = str(rocm.get("compat_stl") or "")
    stl_notes: list[str] = []
    if clang_major:
        stl_notes.append(f"Clang {clang_major}")
    if rocm.get("supports_gfx803"):
        stl_notes.append("rocBLAS 含 gfx803 内核")
    if compat_stl:
        stl_notes.append(f"兼容 MSVC STL 已找到：{compat_stl}")
    elif clang_major and clang_major < 20:
        stl_notes.append("未找到兼容 MSVC STL（如 MSSTL-14.40），构建将使用 STL shim 回退")
        stl_hint = (
            "未找到与当前 Clang 兼容的 MSVC STL 头文件（如 MSSTL-14.40 或 VS 2022 的 14.4x include）；"
            "构建将使用 STL shim 回退，若报 STL 头文件错误请安装 MSSTL-14.40 或设置 LLAMA_PANEL_MSSTL_DIR。"
        )
        recommendation = f"{recommendation}；{stl_hint}" if recommendation else stl_hint
    if stl_notes:
        rocm_check = f"{rocm_check}；" + "；".join(stl_notes)
    entries.append(
        _entry(
            "rocm",
            key,
            info,
            required=False,
            ok=hip_ok,
            applicable=key in ("windows", "linux")
            and (hip_ok or rocm_detected or any(gpu.get("vendor") == "amd" for gpu in gpus)),
            path=str(rocm.get("path", "")),
            version=rocm_version,
            missing_detail=rocm_problems[0] if rocm_problems else "未检测到 ROCm / hipcc",
            broken=bool(rocm_detected and not hip_ok),
            incompatible=rocm_incompatible,
            problems=rocm_problems,
            recommendation=recommendation,
            fix_action=recommendation,
            check=rocm_check,
        )
    )
    return entries


def _entries_by_id(info: dict | None = None) -> dict[str, dict]:
    return {entry["id"]: entry for entry in status(info)}


def missing(component_ids: list[str], info: dict | None = None) -> list[dict]:
    entries = _entries_by_id(info)
    result = []
    for component_id in component_ids:
        entry = entries.get(component_id)
        if entry is not None and not entry["ok"]:
            result.append(entry)
    return result


def missing_for_profile(profile: dict, info: dict | None = None) -> list[dict]:
    backend = profile.get("backend", "cpu")
    needed = ["git", "cmake", "compiler"]
    backend_component = {"hip": "rocm", "cuda": "cuda", "vulkan": "vulkan"}.get(backend)
    if backend_component and backend_component not in needed:
        needed.append(backend_component)
    if backend == "hip" and _platform_key(info) == "windows" and "ninja" not in needed:
        # Windows HIP builds use Ninja + clang; a stock GUI PATH has no cl.exe, but Ninja itself
        # is mandatory and shipped/installable by the panel.
        needed.append("ninja")
    return missing(needed, info)


# -- downloads / archives -----------------------------------------------------


def _downloads_dir() -> Path:
    path = current_platform().cache_dir() / "downloads"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _http_json(url: str, timeout: float = 8.0) -> dict:
    try:
        return downloader.fetch_json_fastest(url, timeout=timeout)
    except downloader.DownloadError as exc:
        raise ToolchainError(str(exc)) from exc


def _github_assets(repo: str, job=None) -> tuple[str, list[dict]]:
    if job is not None:
        job.add_line(f"查询 {repo} 最新版本（自动选择国内镜像 / 系统代理 / 直连）…")
    try:
        data = _http_json(f"https://api.github.com/repos/{repo}/releases/latest")
        assets = []
        for asset in data.get("assets", []):
            assets.append(
                {
                    "name": str(asset.get("name", "")),
                    "url": str(asset.get("browser_download_url", "")),
                    "size": int(asset.get("size", 0) or 0),
                    "digest": str(asset.get("digest", "") or ""),
                }
            )
        if not assets:
            raise ToolchainError("版本信息里没有下载文件")
        return str(data.get("tag_name", "")), assets
    except Exception as exc:  # noqa: BLE001 - fall back to bundled release metadata
        fallback = FALLBACK_RELEASES.get(repo)
        if fallback is None:
            if isinstance(exc, ToolchainError):
                raise
            raise ToolchainError(f"查询最新版本失败：{exc}") from exc
        tag, assets = fallback
        if job is not None:
            job.add_line(
                f"无法获取最新版本信息（{exc}），使用内置回退版本 {tag}；下载时仍会测速选择最快线路。"
            )
        return tag, [dict(asset) for asset in assets]


def _download_file(
    job,
    url: str,
    dest: Path,
    label: str,
    expected_size: int = 0,
    progress_range: tuple[float, float] | None = None,
) -> None:
    try:
        downloader.download_file(
            job,
            url,
            Path(dest),
            label,
            expected_size=expected_size,
            progress_range=progress_range,
        )
    except downloader.DownloadError as exc:
        raise ToolchainError(str(exc)) from exc


def _extract_archive(job, archive: Path, dest: Path, expected_rel: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    staging = dest.parent / f".{dest.name}.extract"
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    try:
        if archive.name.lower().endswith(".zip"):
            with zipfile.ZipFile(archive) as bundle:
                bundle.extractall(staging)
        else:
            with tarfile.open(archive, "r:*") as bundle:
                try:
                    bundle.extractall(staging, filter="data")
                except TypeError:  # Python 3.10 does not have the filter parameter
                    bundle.extractall(staging)
        children = list(staging.iterdir())
        inner = children[0] if len(children) == 1 and children[0].is_dir() else staging
        if not (inner / expected_rel).exists():
            found = list(inner.rglob(expected_rel.name))
            if found:
                # Keep the directory that contains the expected relative path.
                inner = found[0].parent
                for _part in expected_rel.parts[:-1]:
                    inner = inner.parent
            else:
                raise ToolchainError(f"解压后找不到 {expected_rel}")
        if dest.exists():
            shutil.rmtree(dest)
        if inner == staging:
            staging.rename(dest)
        else:
            inner.rename(dest)
            shutil.rmtree(staging, ignore_errors=True)
    except ToolchainError:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    except Exception as exc:  # noqa: BLE001
        shutil.rmtree(staging, ignore_errors=True)
        raise ToolchainError(f"解压 {archive.name} 失败：{exc}") from exc


def _install_cmake(job, info: dict, entry: dict) -> None:
    key = _platform_key(info)
    if key == "darwin":
        arch = "universal"
    else:
        arch = _arch_name()
    suffix = CMAKE_ASSET_SUFFIX.get((key, arch))
    if not suffix:
        raise ToolchainError(f"当前平台暂不支持自动下载 CMake（{key}/{arch}）")
    job.add_line("查询最新 CMake 版本…")
    tag, assets = _github_assets("Kitware/CMake", job)
    matches = [a for a in assets if a["name"].startswith("cmake-") and a["name"].endswith(suffix)]
    if not matches:
        raise ToolchainError(f"没有找到适用于 {key}/{arch} 的 CMake 安装包")
    asset = matches[0]
    job.add_line(f"CMake 最新版本：{tag}")
    archive = _downloads_dir() / asset["name"]
    expected_size = asset["size"]
    if archive.is_file() and (not expected_size or archive.stat().st_size == expected_size):
        job.add_line("使用已下载的 CMake 安装包缓存")
    else:
        _download_file(job, asset["url"], archive, asset["name"], expected_size=expected_size)
    dest = current_platform().managed_tools_dir() / "cmake"
    executable = "cmake.exe" if key == "windows" else "cmake"
    expected = Path("bin") / executable
    progress_end = getattr(job, "_progress_range", (0.02, 0.90))[1]
    job.progress = progress_end
    job.add_line(f"解压 CMake 到 {dest}…")
    _extract_archive(job, archive, dest, expected)
    if not (dest / expected).is_file():
        raise ToolchainError("CMake 解压后找不到可执行文件")


def _asset_sha256(asset: dict) -> str:
    digest = str(asset.get("digest") or "").strip()
    if digest.lower().startswith("sha256:"):
        return digest.split(":", 1)[1].strip()
    return ""


def _install_ninja(job, info: dict, entry: dict) -> None:
    key = _platform_key(info)
    if key == "darwin":
        arch = "universal"
    else:
        arch = _arch_name()
    suffix = NINJA_ASSET_SUFFIX.get((key, arch))
    if not suffix:
        raise ToolchainError(f"当前平台暂不支持自动下载 Ninja（{key}/{arch}）")
    job.add_line("查询最新 Ninja 版本…")
    tag, assets = _github_assets("ninja-build/ninja", job)
    matches = [a for a in assets if a["name"] == suffix or a["name"].endswith("/" + suffix)]
    if not matches:
        raise ToolchainError(f"没有找到适用于 {key}/{arch} 的 Ninja 安装包")
    asset = matches[0]
    job.add_line(f"Ninja 版本：{tag}")
    archive = _downloads_dir() / asset["name"]
    expected_size = int(asset.get("size") or 0)
    sha = _asset_sha256(asset)
    cached = archive.is_file() and (not expected_size or archive.stat().st_size == expected_size)
    if cached and sha and _sha256_file(archive).lower() != sha.lower():
        archive.unlink(missing_ok=True)
        cached = False
    if cached:
        job.add_line("使用已下载的 Ninja 安装包缓存")
    else:
        _download_file(job, asset["url"], archive, asset["name"], expected_size=expected_size)
    if not archive.is_file():
        raise ToolchainError("Ninja 安装包下载后不存在，请重试")
    if sha:
        job.add_line("校验 Ninja 安装包 SHA256…")
        if _sha256_file(archive).lower() != sha.lower():
            archive.unlink(missing_ok=True)
            raise ToolchainError("Ninja 安装包校验失败（文件损坏或不完整），请重试")
        job.add_line("SHA256 校验通过")
    dest = current_platform().managed_tools_dir() / "ninja"
    executable = "ninja.exe" if key == "windows" else "ninja"
    job.progress = _progress_range(job)[1]
    job.add_line(f"解压 Ninja 到 {dest}…")
    _extract_archive(job, archive, dest, Path(executable))
    target = dest / executable
    if not target.is_file():
        raise ToolchainError("Ninja 解压后找不到可执行文件")
    if os.name == "posix":
        try:
            target.chmod(target.stat().st_mode | 0o111)
        except OSError:
            pass


def _install_git_windows(job, info: dict, entry: dict) -> None:
    job.add_line("查询最新 Git for Windows（MinGit）版本…")
    tag, assets = _github_assets("git-for-windows/git", job)
    matches = [
        a
        for a in assets
        if a["name"].startswith("MinGit-")
        and a["name"].endswith("-64-bit.zip")
        and "busybox" not in a["name"]
    ]
    if not matches:
        raise ToolchainError("没有找到适用于 Windows x64 的 MinGit 安装包")
    asset = matches[0]
    job.add_line(f"MinGit 版本：{tag}")
    archive = _downloads_dir() / asset["name"]
    if archive.is_file() and (not asset["size"] or archive.stat().st_size == asset["size"]):
        job.add_line("使用已下载的 MinGit 安装包缓存")
    else:
        _download_file(job, asset["url"], archive, asset["name"], expected_size=asset["size"])
    dest = current_platform().managed_tools_dir() / "git"
    progress_end = getattr(job, "_progress_range", (0.02, 0.90))[1]
    job.progress = progress_end
    job.add_line(f"解压 MinGit 到 {dest}…")
    _extract_archive(job, archive, dest, Path("cmd") / "git.exe")
    if not (dest / "cmd" / "git.exe").is_file():
        raise ToolchainError("MinGit 解压后找不到 git.exe")


def _ps_quote(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _run_elevated(job, exe: str, args: list[str], label: str) -> None:
    if os.name != "nt":
        raise ToolchainError(f"只能在 Windows 上安装 {label}")
    job.add_line("将弹出管理员权限确认（UAC），请点击「是」…")
    ps_args = ", ".join(_ps_quote(arg) for arg in args)
    script = (
        f"$p = Start-Process -FilePath {_ps_quote(exe)} -ArgumentList @({ps_args}) "
        "-Verb RunAs -Wait -PassThru -WindowStyle Hidden; exit $p.ExitCode"
    )
    command = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script]
    outcome: dict = {}

    def runner() -> None:
        try:
            outcome["rc"] = run_command(job, command)
        except BaseException as exc:  # noqa: BLE001 - propagate to the job thread
            outcome["error"] = exc

    worker = threading.Thread(target=runner, daemon=True)
    worker.start()
    started = time.monotonic()
    last_report = started
    cancel_noted = False
    while worker.is_alive():
        worker.join(timeout=0.5)
        if not worker.is_alive():
            break
        now = time.monotonic()
        if job.cancel_event.is_set() and not cancel_noted:
            cancel_noted = True
            job.add_line("已请求取消，但系统安装程序正在运行，请等待它结束或手动关闭安装进程。")
        if now - last_report >= 15.0:
            last_report = now
            elapsed = int(now - started)
            job.add_line(
                f"仍在安装 {label}… 已等待 {elapsed // 60} 分 {elapsed % 60} 秒"
                "（安装程序可能正在下载文件，请耐心等待）"
            )
    if "error" in outcome:
        raise outcome["error"]
    rc = outcome.get("rc", 1)
    if rc in (3010, 1641):
        job.add_line("安装程序提示需要重启系统才能完全生效，请重启后再继续。")
        return
    if rc == WINGET_ALREADY_INSTALLED_RC:
        job.add_line("winget 报告该软件包已安装或没有可用更新，继续检测实际状态…")
        return
    if rc != 0:
        tail = "\n".join(job.tail(12)).lower()
        if "canceled" in tail or "cancelled" in tail or "取消" in tail:
            raise ToolchainError(f"已取消管理员授权，未安装 {label}")
        raise ToolchainError(f"{label} 安装失败（退出码 {rc}），请查看日志")


def _progress_range(job) -> tuple[float, float]:
    return getattr(job, "_progress_range", (0.02, 0.90))


def _install_windows_msvc(job, info: dict, entry: dict) -> None:
    start_prog, end_prog = _progress_range(job)
    download_end = start_prog + (end_prog - start_prog) * 0.2
    exe = _downloads_dir() / "vs_BuildTools.exe"
    if not (exe.is_file() and exe.stat().st_size > 100_000):
        job.add_line("下载 Visual Studio Build Tools 引导程序…")
        _download_file(
            job,
            VS_BOOTSTRAPPER_URL,
            exe,
            "vs_BuildTools.exe",
            progress_range=(start_prog, download_end),
        )
    job.progress = -1.0
    job.add_line(
        "开始安装 MSVC C++ 生成工具与 Windows SDK（约 4–8 GB，可能需要 10–20 分钟，"
        "每隔 15 秒会输出一次等待提示）…"
    )
    _run_elevated(
        job,
        str(exe),
        [
            "--quiet",
            "--wait",
            "--norestart",
            "--add",
            "Microsoft.VisualStudio.Workload.VCTools",
            "--includeRecommended",
        ],
        "MSVC Build Tools",
    )
    job.progress = end_prog


def _install_windows_cuda(job, info: dict, entry: dict) -> None:
    winget = _winget_path()
    if not winget:
        raise ToolchainError(entry.get("install_hint") or "未找到 winget，无法自动安装 CUDA Toolkit")
    job.progress = -1.0
    job.add_line(
        "开始安装 NVIDIA CUDA Toolkit（约 3–4 GB，可能需要 10–20 分钟，"
        "winget 下载与安装过程每隔 15 秒会输出等待提示）…"
    )
    _run_elevated(
        job,
        winget,
        [
            "install",
            "--id",
            WINGET_PACKAGES["cuda"],
            "-e",
            "--source",
            "winget",
            "--accept-package-agreements",
            "--accept-source-agreements",
            "--silent",
        ],
        "CUDA Toolkit",
    )
    job.progress = _progress_range(job)[1]


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _vulkan_sdk_release(job) -> tuple[str, str, int, str]:
    """Return (version, url, size, sha256) for the latest Windows x64 Vulkan SDK."""
    try:
        data = downloader.fetch_json_fastest(VULKAN_SDK_FILES_URL, timeout=8.0)
        windows = data.get("windows") or {}
        versions = [str(version) for version in windows if isinstance(windows[version], dict)]

        def version_key(text: str):
            return tuple(int(part) for part in text.split(".") if part.isdigit())

        version = max(versions, key=version_key)
        files = windows[version].get("files") or []
        sdk_file = next(
            (
                item
                for item in files
                if item.get("name") == "SDK" and "x64" in str(item.get("file_name", "")).lower()
            ),
            None,
        )
        if sdk_file is not None:
            file_name = str(sdk_file.get("file_name") or "")
            url = (
                f"https://sdk.lunarg.com/sdk/download/{version}/windows/{file_name}"
                if file_name
                else VULKAN_SDK_LATEST_URL
            )
            return (
                version,
                url,
                int(sdk_file.get("size") or 0),
                str(sdk_file.get("sha") or ""),
            )
    except Exception as exc:  # noqa: BLE001 - fall back to latest endpoint
        job.add_line(f"查询 Vulkan SDK 最新版本失败（{exc}），使用 latest 下载地址…")
    return "latest", VULKAN_SDK_LATEST_URL, 0, ""


def _install_windows_vulkan(job, info: dict, entry: dict) -> None:
    start_prog, end_prog = _progress_range(job)
    download_end = start_prog + (end_prog - start_prog) * 0.65
    job.add_line("查询 LunarG 最新 Vulkan SDK 版本…")
    version, url, size, sha = _vulkan_sdk_release(job)
    if version != "latest":
        job.add_line(f"Vulkan SDK 最新版本：{version}" + (f"（{size / 1048576:.0f} MB）" if size else ""))
    filename = (
        f"vulkansdk-windows-X64-{version}.exe" if version != "latest" else "vulkansdk-windows-X64-latest.exe"
    )
    exe = _downloads_dir() / filename
    cached = exe.is_file() and (not size or exe.stat().st_size == size)
    if cached and sha and _sha256_file(exe).lower() != sha.lower():
        cached = False
        exe.unlink(missing_ok=True)
    if cached:
        job.add_line("使用已下载的 Vulkan SDK 安装包缓存")
    else:
        _download_file(
            job,
            url,
            exe,
            "Vulkan SDK 安装包",
            expected_size=size,
            progress_range=(start_prog, download_end),
        )
    if not exe.is_file():
        raise ToolchainError("Vulkan SDK 安装包下载后不存在，请重试")
    if sha:
        job.add_line("校验 Vulkan SDK 安装包 SHA256…")
        actual = _sha256_file(exe)
        if actual.lower() != sha.lower():
            exe.unlink(missing_ok=True)
            raise ToolchainError("Vulkan SDK 安装包校验失败（文件损坏或不完整），请重试")
        job.add_line("SHA256 校验通过")
    job.progress = -1.0
    job.add_line("开始安装 Vulkan SDK（约 277 MB，可能需要几分钟；每隔 15 秒会输出等待提示）…")
    _run_elevated(
        job,
        str(exe),
        ["install", "--accept-licenses", "--default-answer", "--confirm-command"],
        "Vulkan SDK",
    )
    job.progress = end_prog


def _absolute_argv(argv: list[str]) -> list[str]:
    if not argv:
        return argv
    executable = shutil.which(argv[0]) or argv[0]
    return [executable, *argv[1:]]


def _run_privileged(job, argv: list[str], env_extra: dict | None = None) -> int:
    command = _absolute_argv(argv)
    is_root = os.name == "posix" and hasattr(os, "geteuid") and os.geteuid() == 0
    if is_root:
        return run_command(job, command, env=env_extra)
    env_binary = shutil.which("env") or "env"
    env_prefix = [env_binary, *[f"{key}={value}" for key, value in env_extra.items()]] if env_extra else []
    pkexec = shutil.which("pkexec")
    if pkexec:
        job.add_line("需要管理员权限：请在弹出的授权窗口中输入密码。")
        return run_command(job, [pkexec, *env_prefix, *command])
    sudo = shutil.which("sudo")
    if sudo:
        rc, _out = capture([sudo, "-n", "true"], timeout=5)
        if rc == 0:
            return run_command(job, [sudo, *env_prefix, *command])
    printable = " ".join(shlex.quote(part) for part in argv)
    raise ToolchainError(f"需要管理员权限，但无法弹出授权窗口。请在终端中手动运行：sudo {printable}")


APT_ENV = {"DEBIAN_FRONTEND": "noninteractive"}


def _apt_update(job, force: bool = False) -> int:
    if not force and getattr(job, "_apt_updated", False):
        return 0
    rc = _run_privileged(job, ["apt-get", "update"], APT_ENV)
    if rc == 0:
        job._apt_updated = True
    return rc


def _apt_install(job, packages: list[str], update: bool = True, force_update: bool = False) -> int:
    if update:
        rc = _apt_update(job, force=force_update)
        if rc != 0:
            return rc
    return _run_privileged(
        job,
        ["apt-get", "install", "-y", "--no-install-recommends", *packages],
        APT_ENV,
    )


def _pm_install(job, packages: list[str], update: bool = True) -> int:
    pm = _linux_pm()
    if pm == "apt-get":
        return _apt_install(job, packages, update=update)
    if pm == "pacman":
        return _run_privileged(job, ["pacman", "-S", "--needed", "--noconfirm", *packages])
    if pm == "dnf":
        return _run_privileged(job, ["dnf", "install", "-y", *packages])
    if pm == "zypper":
        return _run_privileged(job, ["zypper", "--non-interactive", "install", *packages])
    raise ToolchainError("未找到受支持的软件包管理器（apt/dnf/pacman/zypper）")


def _linux_packages(component_id: str) -> list[str]:
    pm = _linux_pm()
    if component_id == "git":
        return ["git"]
    if component_id == "compiler":
        if pm == "pacman":
            return ["base-devel"]
        if pm == "dnf":
            return ["gcc", "gcc-c++", "make"]
        if pm == "zypper":
            return ["gcc", "gcc-c++", "make"]
        return ["build-essential"]
    if component_id == "vulkan":
        if pm == "pacman":
            return ["vulkan-headers", "vulkan-icd-loader", "vulkan-tools", "shaderc"]
        if pm == "dnf":
            return ["vulkan-loader-devel", "vulkan-headers", "glslang", "shaderc"]
        return ["libvulkan-dev", "vulkan-tools", "shaderc"]
    return []


def _os_release() -> dict:
    data: dict[str, str] = {}
    try:
        text = Path("/etc/os-release").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return data
    for line in text.splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            data[key.strip()] = value.strip().strip('"').strip("'")
    return data


def _install_linux_cuda(job, info: dict, entry: dict) -> None:
    pm = _linux_pm()
    if pm == "pacman":
        rc = _pm_install(job, ["cuda"])
        if rc != 0:
            raise ToolchainError(f"CUDA 安装失败（退出码 {rc}）")
        return
    if pm == "dnf":
        version = _os_release().get("VERSION_ID", "").split(".")[0]
        if not version:
            raise ToolchainError("无法识别 Fedora 版本，请手动安装 CUDA Toolkit")
        arch = "sbsa" if _arch_name() == "aarch64" else "x86_64"
        repo_url = (
            f"https://developer.download.nvidia.com/compute/cuda/repos/fedora{version}/"
            f"{arch}/cuda-fedora{version}.repo"
        )
        rc = _run_privileged(job, ["dnf", "config-manager", "addrepo", f"--from-repofile={repo_url}"])
        if rc != 0:
            rc = _run_privileged(job, ["dnf", "config-manager", "--add-repo", repo_url])
        if rc == 0:
            rc = _run_privileged(job, ["dnf", "install", "-y", "cuda-toolkit"])
        if rc != 0:
            raise ToolchainError("CUDA Toolkit 安装失败，请访问 https://developer.nvidia.com/cuda-downloads")
        return
    if pm != "apt-get":
        raise ToolchainError(
            "当前 Linux 发行版暂不支持自动安装 CUDA Toolkit，请访问 https://developer.nvidia.com/cuda-downloads"
        )
    os_release = _os_release()
    distro = os_release.get("ID", "")
    version = os_release.get("VERSION_ID", "")
    arch = "sbsa" if _arch_name() == "aarch64" else "x86_64"
    if distro == "ubuntu":
        repo = f"ubuntu{version.replace('.', '')}"
    elif distro == "debian":
        repo = f"debian{version.split('.')[0]}"
    else:
        repo = ""
    repo_ok = False
    if repo:
        keyring_url = (
            f"https://developer.download.nvidia.com/compute/cuda/repos/{repo}/{arch}/"
            "cuda-keyring_1.1-1_all.deb"
        )
        keyring = _downloads_dir() / "cuda-keyring_1.1-1_all.deb"
        try:
            job.add_line("配置 NVIDIA 官方 CUDA 软件源…")
            _download_file(job, keyring_url, keyring, "cuda-keyring")
            rc = _run_privileged(job, ["dpkg", "-i", str(keyring)])
            if rc == 0 and _apt_update(job, force=True) == 0:
                rc = _apt_install(job, ["cuda-toolkit"], update=False)
                repo_ok = rc == 0
        except ToolchainError as exc:
            job.add_line(f"官方 CUDA 软件源配置失败：{exc}")
    if not repo_ok:
        job.add_line("尝试安装发行版提供的 nvidia-cuda-toolkit…")
        rc = _apt_install(job, ["nvidia-cuda-toolkit"])
        if rc != 0:
            raise ToolchainError(
                "CUDA Toolkit 安装失败，请查看日志或访问 https://developer.nvidia.com/cuda-downloads"
            )
    else:
        job.add_line("CUDA Toolkit 安装完成")


def _install_linux_vulkan(job, info: dict, entry: dict) -> None:
    pm = _linux_pm()
    if pm == "apt-get":
        rc = _apt_install(job, _linux_packages("vulkan"))
        if rc != 0:
            job.add_line("shaderc 包不可用，改为尝试 glslc…")
            rc = _apt_install(job, ["libvulkan-dev", "vulkan-tools", "glslc"], update=False)
        if rc != 0:
            raise ToolchainError("Vulkan SDK 组件安装失败，请查看日志")
        return
    if pm in ("pacman", "dnf"):
        rc = _pm_install(job, _linux_packages("vulkan"))
        if rc != 0:
            raise ToolchainError("Vulkan SDK 组件安装失败，请查看日志")
        return
    raise ToolchainError(
        "当前 Linux 发行版暂不支持自动安装 Vulkan SDK，请安装 libvulkan-dev、vulkan-tools、glslc"
    )


def _xcode_ready() -> bool:
    rc, out = _run_tool(["xcode-select", "-p"], 5)
    return rc == 0 and bool(out.strip())


def _install_xcode_clt(job, info: dict, entry: dict) -> None:
    if _xcode_ready():
        return
    job.add_line("启动 Xcode Command Line Tools 安装（未安装时会弹出系统安装窗口）…")
    _rc, out = _run_tool(["xcode-select", "--install"], 30)
    if out.strip():
        job.add_line(out.strip())
    if job.cancel_event.is_set():
        raise Cancelled()
    if _xcode_ready():
        return
    job.add_line("请在系统弹出的窗口中点击「安装」，并等待完成（最长等待 30 分钟）…")
    deadline = time.time() + 1800
    while time.time() < deadline:
        if job.cancel_event.is_set():
            raise Cancelled()
        if _xcode_ready():
            job.add_line("Xcode Command Line Tools 已安装。")
            return
        if job.cancel_event.wait(3.0):
            raise Cancelled()
    raise ToolchainError("等待 Xcode Command Line Tools 安装超时，请安装完成后在环境页重新检测")


# -- orchestration ------------------------------------------------------------


def install_components(job, entries: list[dict], info: dict | None = None) -> None:
    info = info if info is not None else detect.detect()
    key = _platform_key(info)
    total = len(entries)
    job.progress = -1.0
    for index, entry in enumerate(entries, start=1):
        component_id = entry["id"]
        job._progress_range = (
            0.02 + 0.90 * (index - 1) / total,
            0.02 + 0.90 * index / total,
        )
        job.add_line("")
        job.add_line(f"[{index}/{total}] 安装 {entry['label']}…")
        if component_id == "cmake":
            _install_cmake(job, info, entry)
        elif component_id == "ninja":
            _install_ninja(job, info, entry)
        elif component_id == "git":
            if key == "windows":
                _install_git_windows(job, info, entry)
            elif key == "darwin":
                _install_xcode_clt(job, info, entry)
            else:
                rc = _pm_install(job, _linux_packages("git"))
                if rc != 0:
                    raise ToolchainError(f"Git 安装失败（退出码 {rc}）")
        elif component_id == "compiler":
            if key == "windows":
                _install_windows_msvc(job, info, entry)
            elif key == "darwin":
                _install_xcode_clt(job, info, entry)
            else:
                rc = _pm_install(job, _linux_packages("compiler"))
                if rc != 0:
                    raise ToolchainError(f"C/C++ 编译器安装失败（退出码 {rc}）")
        elif component_id == "cuda":
            if key == "windows":
                _install_windows_cuda(job, info, entry)
            elif key == "linux":
                _install_linux_cuda(job, info, entry)
            else:
                raise ToolchainError(entry.get("install_hint") or "当前平台不支持自动安装 CUDA")
        elif component_id == "vulkan":
            if key == "windows":
                _install_windows_vulkan(job, info, entry)
            elif key == "linux":
                _install_linux_vulkan(job, info, entry)
            else:
                raise ToolchainError(entry.get("install_hint") or "当前平台不支持自动安装 Vulkan SDK")
        elif component_id == "rocm":
            if key == "linux" and _linux_pm() == "pacman":
                rc = _pm_install(job, ["rocm-hip-sdk"])
                if rc != 0:
                    raise ToolchainError(f"ROCm 安装失败（退出码 {rc}）")
            else:
                raise ToolchainError(entry.get("install_hint") or "当前平台不支持自动安装 ROCm")
        else:
            raise ToolchainError(f"未知组件：{component_id}")
        job.add_line(f"✓ {entry['label']} 安装步骤完成")


def install_and_verify(job, component_ids: list[str], info: dict | None = None) -> dict:
    """Install the requested components, cleaning broken remnants first, and verify by re-probing."""
    info = info if info is not None else detect.detect(force=True)
    entries = _entries_by_id(info)
    targets: list[dict] = []
    seen: set[str] = set()
    for component_id in component_ids:
        if component_id in seen:
            continue
        seen.add(component_id)
        entry = entries.get(component_id)
        if entry is None:
            continue
        if entry["ok"]:
            job.add_line(f"{entry['label']} 已就绪，跳过。")
            continue
        if not entry["installable"]:
            raise ToolchainError(f"无法自动安装 {entry['label']}：{entry['install_hint']}")
        targets.append(entry)

    if not targets:
        return info

    broken = [target for target in targets if target.get("state") == STATE_BROKEN]
    if broken:
        job.add_line("")
        job.add_line("检测到不完整或不可用的安装，先清理残余文件…")
        cleaned = False
        for target in broken:
            if cleanup_component(target["id"], job, info):
                cleaned = True
        if cleaned:
            info = detect.detect(force=True)
            entries = _entries_by_id(info)
            remaining: list[dict] = []
            for target in targets:
                entry = entries.get(target["id"], target)
                if entry["ok"]:
                    job.add_line(f"✓ {entry['label']} 清理残余后已可用：{entry['detail']}")
                    continue
                if not entry["installable"]:
                    raise ToolchainError(f"无法自动安装 {entry['label']}：{entry['install_hint']}")
                remaining.append(entry)
            targets = remaining
            if not targets:
                job.progress = 1.0
                return info

    install_components(job, targets, info)
    job.add_line("")
    job.add_line("重新检测编译环境并验证可用性…")
    info2 = detect.detect(force=True)
    entries2 = _entries_by_id(info2)
    still_missing: list[dict] = []
    for target in targets:
        verified = entries2.get(target["id"], target)
        if verified["ok"]:
            job.add_line(f"✓ {verified['label']} 已就绪：{verified['detail']}")
        else:
            job.add_line(
                f"✗ {verified['label']} 验证未通过：{verified.get('detail') or verified.get('missing_detail')}"
            )
            still_missing.append(verified)
    if still_missing:
        job.result["verify_failed"] = [
            {
                "id": item["id"],
                "label": item["label"],
                "detail": item.get("missing_detail") or item.get("detail") or "不可用",
                "state": item.get("state", STATE_MISSING),
            }
            for item in still_missing
        ]
        labels = "、".join(
            f"{item['label']}（{item.get('missing_detail') or item['detail']}）" for item in still_missing
        )
        raise ToolchainError(
            f"安装完成但环境仍不可用：{labels}。可清理残余文件后完整重装；若仍失败请重启面板或查看日志。"
        )
    job.progress = 1.0
    return info2
