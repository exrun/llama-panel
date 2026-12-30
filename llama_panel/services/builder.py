"""构建编排：profile → CMake → 编译 → 安装 → 冒烟测试。"""

from __future__ import annotations

import json
import os
import re
import shutil
import time
from pathlib import Path

from ..platform import current as current_platform
from . import compat, config, detect, gitrepo, installs, rocm_support, toolchain
from .tasks import Job, run_command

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


def _cached_generator(build_dir: Path) -> str:
    cache = build_dir / "CMakeCache.txt"
    try:
        for line in cache.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.startswith("CMAKE_GENERATOR:INTERNAL="):
                return line.split("=", 1)[1].strip()
    except OSError:
        return ""
    return ""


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
    )


def runtime_env(profile: dict, info: dict) -> dict:
    """Environment variables a built install needs at runtime (e.g. HSA override for gfx806)."""
    if profile.get("backend") != "hip":
        return {}
    return dict(hip_plan(profile, info).get("runtime_env") or {})


def resolve_vars(profile: dict, info: dict) -> dict:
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
            if generator in available and cuda_version and profile.get("backend") == "cuda":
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
    errors = [item for item in preflight(profile, repo, info) if item["level"] == "error"]
    if errors:
        lines = [item["text"] for item in errors]
        for item in errors:
            if item.get("hint"):
                lines.append(f"  → {item['hint']}")
        job.add_line("\n".join(lines))
        raise BuildError("预检未通过：" + "；".join(item["text"] for item in errors))

    tools = info["tools"]
    cmake = tools["cmake"]["path"]
    build_dir = Path(profile["build_dir"])
    build_dir.mkdir(parents=True, exist_ok=True)
    generator = _effective_generator(profile, info)
    configured_generator = str(profile.get("generator") or "")
    if generator != configured_generator:
        job.add_line(f"配置的生成器 {configured_generator} 在本机不可用，改用 {generator}")
    cached_generator = _cached_generator(build_dir)
    if generator and cached_generator and cached_generator != generator:
        if _clear_generator_cache(build_dir):
            job.add_line(f"生成器已从 {cached_generator} 切换为 {generator}，已清理旧 CMake 缓存")
    variables = resolve_vars(profile, info)

    env = os.environ.copy()
    env.update({str(k): str(v) for k, v in (profile.get("env") or {}).items()})
    _add_msvc_utf8_option(env, info)
    if profile.get("backend") == "hip" and info["rocm"]["path"]:
        env.setdefault("HIP_PATH", info["rocm"]["path"])
        env.setdefault("ROCM_PATH", info["rocm"]["path"])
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
