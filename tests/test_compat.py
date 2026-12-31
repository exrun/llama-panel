from __future__ import annotations

import os
from pathlib import Path

import pytest

from llama_panel.services import builder, compat, rocm_support, toolchain


# -- HIP / llama.cpp source requirement ------------------------------------------
def _write_hip_cmake(repo, version: str) -> None:
    path = repo / "ggml" / "src" / "ggml-hip" / "CMakeLists.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "find_package(hip REQUIRED)\n"
        f"if (${{hip_VERSION}} VERSION_LESS {version})\n"
        f'    message(FATAL_ERROR "At least ROCM/HIP V{version} is required")\n'
        "endif()\n",
        encoding="utf-8",
    )


def test_hip_source_requirement_reads_cmake_gate(tmp_path):
    repo = tmp_path / "llama.cpp"
    assert compat.hip_source_requirement(repo) == ""
    _write_hip_cmake(repo, "6.3")
    assert compat.hip_source_requirement(repo) == "6.3"
    _write_hip_cmake(repo, "5.5")
    assert compat.hip_source_requirement(repo) == "5.5"


def test_hip_compat_reports_outdated_rocm_with_pinned_revision(tmp_path):
    repo = tmp_path / "llama.cpp"
    _write_hip_cmake(repo, "6.3")
    info = {"rocm": {"installed": True, "version": "5.7.32000"}}
    result = compat.hip_compat(info, repo)
    assert result["ok"] is False
    assert result["required"] == "6.3"
    assert result["tag"] == "b6150"
    assert "6.3" in result["reason"] and "5.7.32000" in result["reason"]
    assert "b6150" in result["advice"] and "Vulkan" in result["advice"]

    # ROCm 6.2 can still build b12413 (the last revision requiring HIP 6.1).
    info["rocm"]["version"] = "6.2.4"
    assert compat.hip_compat(info, repo)["tag"] == "b12413"

    # ROCm 6.3 satisfies the current requirement.
    info["rocm"]["version"] = "6.3.0"
    assert compat.hip_compat(info, repo)["ok"] is True


def test_hip_compatible_tag_by_rocm_version():
    assert compat.hip_compatible_tag("5.7") == "b6150"
    assert compat.hip_compatible_tag("6.0") == "b6150"
    assert compat.hip_compatible_tag("6.1") == "b12413"
    assert compat.hip_compatible_tag("6.2.4") == "b12413"
    assert compat.hip_compatible_tag("4.5") == ""
    assert compat.hip_compatible_tag("") == ""


def test_hip_compat_unknown_when_source_or_rocm_missing(tmp_path):
    repo = tmp_path / "llama.cpp"
    assert compat.hip_compat({"rocm": {"version": "5.7"}}, repo)["ok"] is None
    _write_hip_cmake(repo, "6.3")
    assert compat.hip_compat({"rocm": {}}, repo)["ok"] is None


# -- CUDA <-> Visual Studio / MSVC -----------------------------------------------
def test_cuda_msvc_compat_matrix():
    # CUDA 13.1 supports VS 2022 but not VS 2026 (needs 13.2+).
    bad = compat.cuda_msvc_compat("13.1", 18)
    assert bad["ok"] is False
    assert bad["required"] == "13.2"
    assert "No CUDA toolset found" in bad["reason"]
    assert "13.2" in bad["advice"] and "Visual Studio 17 2022" in bad["advice"]

    assert compat.cuda_msvc_compat("13.2", 18)["ok"] is True
    assert compat.cuda_msvc_compat("13.5", 18)["ok"] is True
    assert compat.cuda_msvc_compat("12.8", 18)["ok"] is False
    assert compat.cuda_msvc_compat("13.1", 17)["ok"] is True
    assert compat.cuda_msvc_compat("12.4", 17)["ok"] is True
    assert compat.cuda_msvc_compat("", 18)["ok"] is None
    assert compat.cuda_msvc_compat("13.1", None)["ok"] is None


def test_visual_studio_major():
    assert compat.visual_studio_major("Visual Studio 18 2026") == 18
    assert compat.visual_studio_major("Visual Studio 17 2022") == 17
    assert compat.visual_studio_major("Ninja") is None


def _msvc_info(generators, cuda_version="13.1", install_path=""):
    return {
        "platform": "windows",
        "cuda": {"installed": True, "version": cuda_version},
        "tools": {
            "msvc": {
                "generator": generators[0] if generators else "",
                "generators": list(generators),
                "install_path": install_path,
            }
        },
    }


def test_cuda_advice_recommends_vs2022_when_vs2026_is_incompatible():
    info = _msvc_info(["Visual Studio 18 2026", "Visual Studio 17 2022"], "13.1")
    advice = compat.cuda_advice(info)
    assert advice["level"] == "ok" and advice["compatible"] is True
    assert advice["generator"] == "Visual Studio 17 2022"
    assert "Visual Studio 17 2022" in advice["advice"]


def test_cuda_advice_flags_only_incompatible_generator():
    info = _msvc_info(["Visual Studio 18 2026"], "13.1")
    advice = compat.cuda_advice(info)
    assert advice["level"] == "warn" and advice["compatible"] is False
    assert "13.2" in advice["advice"]

    # Plain compatible combinations stay quiet.
    info = _msvc_info(["Visual Studio 18 2026"], "13.5")
    quiet = compat.cuda_advice(info)
    assert quiet["level"] == "ok" and quiet["advice"] == ""


def test_pick_generator_for_cuda_switches_only_when_needed():
    info = _msvc_info(["Visual Studio 18 2026", "Visual Studio 17 2022"], "13.1")
    assert compat.pick_generator_for_cuda("Visual Studio 18 2026", info) == "Visual Studio 17 2022"
    assert compat.pick_generator_for_cuda("Visual Studio 17 2022", info) == "Visual Studio 17 2022"

    # CUDA 13.5 supports VS 2026 -> keep it.
    info = _msvc_info(["Visual Studio 18 2026", "Visual Studio 17 2022"], "13.5")
    assert compat.pick_generator_for_cuda("Visual Studio 18 2026", info) == "Visual Studio 18 2026"

    # No compatible generator installed -> keep the configured one (preflight reports the error).
    info = _msvc_info(["Visual Studio 18 2026"], "13.1")
    assert compat.pick_generator_for_cuda("Visual Studio 18 2026", info) == "Visual Studio 18 2026"
    # Non-VS generators are untouched.
    assert compat.pick_generator_for_cuda("Ninja", info) == "Ninja"


def test_cuda_vs_integration_checks_build_customizations(tmp_path):
    install = tmp_path / "BuildTools"
    custom = install / "MSBuild" / "Microsoft" / "VC" / "v180" / "BuildCustomizations"
    custom.mkdir(parents=True)
    (custom / "CUDA 13.5.props").write_text("x", encoding="utf-8")
    (custom / "CUDA 13.5.Version.props").write_text("x", encoding="utf-8")
    info = _msvc_info(["Visual Studio 18 2026"], "13.5", str(install))

    ok = compat.cuda_vs_integration(info, "Visual Studio 18 2026", "13.5")
    assert ok["checked"] is True and ok["ok"] is True
    assert ok["available"] == ["13.5"]

    missing = compat.cuda_vs_integration(info, "Visual Studio 18 2026", "13.1")
    assert missing["checked"] is True and missing["ok"] is False
    assert "13.5" in missing["advice"]

    # Unknown VS path (e.g. unit-test info without install_path) -> not checked, not an error.
    unknown = compat.cuda_vs_integration(
        _msvc_info(["Visual Studio 17 2022"], "12.8"), "Visual Studio 17 2022", "12.8"
    )
    assert unknown["checked"] is False and unknown["ok"] is None


def test_cuda_vs_integration_uses_generator_specific_install_path(tmp_path):
    vs18 = tmp_path / "VS18"
    vs17 = tmp_path / "VS17"
    custom18 = vs18 / "MSBuild" / "Microsoft" / "VC" / "v180" / "BuildCustomizations"
    custom17 = vs17 / "MSBuild" / "Microsoft" / "VC" / "v170" / "BuildCustomizations"
    custom18.mkdir(parents=True)
    custom17.mkdir(parents=True)
    (custom18 / "CUDA 13.5.props").write_text("x", encoding="utf-8")
    (custom17 / "CUDA 13.1.props").write_text("x", encoding="utf-8")
    info = _msvc_info(["Visual Studio 18 2026", "Visual Studio 17 2022"], "13.1", str(vs18))
    info["tools"]["msvc"]["generator_paths"] = {
        "Visual Studio 18 2026": str(vs18),
        "Visual Studio 17 2022": str(vs17),
    }
    assert compat.cuda_vs_integration(info, "Visual Studio 17 2022", "13.1")["ok"] is True
    missing = compat.cuda_vs_integration(info, "Visual Studio 18 2026", "13.1")
    assert missing["checked"] is True and missing["ok"] is False


def test_preflight_cuda_auto_switch_checks_older_vs_integration(tmp_path):
    vs18 = tmp_path / "VS18"
    vs17 = tmp_path / "VS17"
    custom18 = vs18 / "MSBuild" / "Microsoft" / "VC" / "v180" / "BuildCustomizations"
    custom17 = vs17 / "MSBuild" / "Microsoft" / "VC" / "v170" / "BuildCustomizations"
    custom18.mkdir(parents=True)
    custom17.mkdir(parents=True)
    (custom18 / "CUDA 13.5.props").write_text("x", encoding="utf-8")
    (custom17 / "CUDA 13.1.props").write_text("x", encoding="utf-8")
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    profile = {
        "backend": "cuda",
        "arch": "86",
        "generator": "Visual Studio 18 2026",
        "build_dir": str(tmp_path / "build"),
    }
    info = _windows_base_info(["Visual Studio 18 2026", "Visual Studio 17 2022"], cuda_version="13.1")
    info["tools"]["msvc"]["install_path"] = str(vs18)
    info["tools"]["msvc"]["generator_paths"] = {
        "Visual Studio 18 2026": str(vs18),
        "Visual Studio 17 2022": str(vs17),
    }
    items = builder.preflight(profile, {"path": str(repo_dir)}, info)
    assert not [item for item in items if item["level"] == "error"]


def test_cuda_arch_problem():
    assert compat.cuda_arch_problem("86", "13.1") == ""
    assert compat.cuda_arch_problem("86-real", "13.1") == ""
    assert compat.cuda_arch_problem("120a", "13.1") == ""
    assert compat.cuda_arch_problem("native", "13.1") == ""
    assert "86" in compat.cuda_arch_problem("sm_86", "13.1")
    assert compat.cuda_arch_problem("61", "12.8") == ""
    dropped = compat.cuda_arch_problem("61", "13.1")
    assert "CUDA 13.1" in dropped and "12.x" in dropped


# -- rocm_support gfx target planning --------------------------------------------
def test_override_version_format():
    assert rocm_support.override_version("gfx1030") == "10.3.0"
    assert rocm_support.override_version("gfx1100") == "11.0.0"
    assert rocm_support.override_version("gfx1151") == "11.5.1"
    assert rocm_support.override_version("gfx1201") == "12.0.1"
    assert rocm_support.override_version("gfx906") == "9.0.6"
    assert rocm_support.override_version("gfx806") == "8.0.6"
    assert rocm_support.override_version("gfx90a") == ""


def test_build_target_uses_same_family_fallback_for_unknown_gfx():
    win = rocm_support.build_target("gfx806", "5.7.0", "windows")
    assert win["level"] == "fallback" and win["fallback"] is True
    assert win["target"] == "gfx803" and win["targets"] == ["gfx803"]
    assert win["runtime_env"] == {}  # HSA override not supported on Windows
    assert "gfx803" in win["note"] and "HSA_OVERRIDE_GFX_VERSION" in win["note"]

    linux = rocm_support.build_target("gfx806", "5.7.0", "linux")
    assert linux["target"] == "gfx803"
    assert linux["runtime_env"] == {"HSA_OVERRIDE_GFX_VERSION": "8.0.3"}
    assert "Vulkan" in linux["note"]

    other = rocm_support.build_target("gfx1103", "6.4", "linux")
    assert other["target"] == "gfx1100"
    assert other["runtime_env"] == {"HSA_OVERRIDE_GFX_VERSION": "11.0.0"}


def test_build_target_known_arch_uses_itself():
    plan = rocm_support.build_target("gfx1100", "5.7.0", "windows")
    assert plan["level"] == "ok" and plan["target"] == "gfx1100"
    assert plan["runtime_env"] == {} and plan["fallback"] is False

    # Known arch but ROCm too old for it stays blocked (e.g. RDNA4 on ROCm 5.7).
    blocked = rocm_support.build_target("gfx1201", "5.7.0", "linux")
    assert blocked["level"] == "blocked" and blocked["compatible"] is False
    assert "6.4" in blocked["note"]


def test_rocm_advice_unknown_gfx_suggests_compat_target():
    info = {
        "platform": "windows",
        "gpus": [{"vendor": "amd", "name": "AMD Radeon 8060S", "arch": "gfx806"}],
        "rocm": {"installed": True, "version": "5.7.0"},
    }
    advice = rocm_support.rocm_advice(info)
    assert advice["arch"] == "gfx806"
    assert advice["level"] == "warn"
    assert advice["compatible"] is not False
    assert advice["build_target"] == "gfx803"
    assert "gfx803" in advice["advice"]


def test_status_rocm_unknown_gfx_stays_ready_with_fallback_advice():
    info = {
        "platform": "windows",
        "gpus": [{"vendor": "amd", "name": "AMD Radeon 8060S", "arch": "gfx806"}],
        "rocm": {
            "installed": True,
            "detected": True,
            "version": "5.7.0",
            "path": "C:/Program Files/AMD/ROCm/5.7",
            "hipcc": "C:/ROCm/5.7/bin/hipcc.exe",
            "clang": "C:/ROCm/5.7/bin/clang++.exe",
            "error": "",
        },
        "cuda": {},
        "vulkan": {},
        "tools": {
            "git": {"path": "C:/git.exe", "version": "git version 2.43", "ok": True},
            "cmake": {"path": "C:/cmake.exe", "version": "cmake version 4.5.2", "ok": True},
            "msvc": {"path": "C:/cl.exe", "version": "19.51", "ok": True},
        },
    }
    entry = {e["id"]: e for e in toolchain.status(info)}["rocm"]
    assert entry["ok"] is True and entry["state"] == "ready"
    assert entry["recommendation"]
    assert "gfx803" in entry["recommendation"]


def test_status_cuda_surfaces_msvc_mismatch_recommendation():
    info = {
        "platform": "windows",
        "gpus": [{"vendor": "nvidia", "name": "GeForce RTX 3060", "arch": "86"}],
        "rocm": {},
        "vulkan": {},
        "cuda": {
            "installed": True,
            "detected": True,
            "version": "13.1",
            "arch": "86",
            "nvcc": "C:/CUDA/v13.1/bin/nvcc.exe",
            "path": "C:/CUDA/v13.1",
            "error": "",
        },
        "tools": {
            "git": {"path": "C:/git.exe", "version": "git version 2.43", "ok": True},
            "cmake": {"path": "C:/cmake.exe", "version": "cmake version 4.5.2", "ok": True},
            "msvc": {
                "path": "C:/cl.exe",
                "version": "19.51",
                "ok": True,
                "install_path": "",
                "generator": "Visual Studio 18 2026",
                "generators": ["Visual Studio 18 2026"],
            },
        },
    }
    entry = {e["id"]: e for e in toolchain.status(info)}["cuda"]
    assert entry["ok"] is False and entry["state"] == "incompatible"
    assert entry["incompatible"] is True and entry["broken"] is False
    assert "13.2" in entry["recommendation"]
    assert "13.2" in entry["check"]
    assert entry["fix_action"]


# -- builder wiring ---------------------------------------------------------------
def _windows_base_info(msvc_generators, cuda_version="13.1", rocm_version=""):
    return {
        "platform": "windows",
        "cpu": {"threads": 8},
        "disk_free_gib": 50,
        "gpus": [],
        "vulkan": {"available": False},
        "rocm": {
            "installed": bool(rocm_version),
            "detected": bool(rocm_version),
            "version": rocm_version,
            "path": "C:/AMD/ROCm/5.7" if rocm_version else "",
            "clang": "C:/AMD/ROCm/5.7/bin/clang++.exe" if rocm_version else "",
            "hipcc": "C:/AMD/ROCm/5.7/bin/hipcc.bat" if rocm_version else "",
            "error": "",
        },
        "cuda": {
            "installed": bool(cuda_version),
            "detected": bool(cuda_version),
            "version": cuda_version,
            "arch": "86",
            "nvcc": "C:/CUDA/nvcc.exe" if cuda_version else "",
            "path": "C:/CUDA/v13.1" if cuda_version else "",
            "error": "",
        },
        "tools": {
            "git": {"path": "C:/git.exe", "version": "git version 2.43", "ok": True},
            "cmake": {"path": "C:/cmake.exe", "version": "cmake version 4.5.2", "ok": True},
            "msvc": {
                "path": "C:/cl.exe",
                "version": "19.51",
                "ok": True,
                "install_path": "",
                "generator": msvc_generators[0],
                "generators": list(msvc_generators),
            },
            "cl": {"path": "", "version": "", "ok": False},
            "ninja": {"path": "C:/ninja.exe", "version": "1.12", "ok": True},
            "vswhere": {"path": "C:/vswhere.exe", "version": ""},
        },
    }


def test_resolve_vars_hip_uses_family_fallback_target():
    info = {
        "platform": "windows",
        "rocm": {"version": "5.7.0", "path": "C:/ROCm/5.7", "clang": "C:/clang++.exe"},
    }
    variables = builder.resolve_vars({"backend": "hip", "arch": "gfx806", "native": True}, info)
    assert variables["GPU_TARGETS"] == "gfx803"
    assert variables["GGML_HIP_MMQ_MFMA"] == "OFF"

    variables = builder.resolve_vars({"backend": "hip", "arch": "gfx1100", "native": True}, info)
    assert variables["GPU_TARGETS"] == "gfx1100"


def test_resolve_vars_cuda_pins_toolkit_root():
    info = {
        "platform": "windows",
        "rocm": {"path": "", "clang": ""},
        "cuda": {"arch": "86", "path": "C:/CUDA/v13.1"},
    }
    variables = builder.resolve_vars({"backend": "cuda", "arch": "86", "native": True}, info)
    assert variables["CMAKE_CUDA_ARCHITECTURES"] == "86"
    assert variables["CUDAToolkit_ROOT"] == "C:/CUDA/v13.1"


def test_default_cuda_profile_prefers_cuda_compatible_generator():
    info = _windows_base_info(["Visual Studio 18 2026", "Visual Studio 17 2022"], cuda_version="13.1")
    info["gpus"] = [{"vendor": "nvidia", "name": "GeForce RTX 3060", "arch": "86"}]
    profiles = builder.default_profiles({"id": "rp1", "path": "C:/llama.cpp"}, info)
    cuda = next(profile for profile in profiles if profile["backend"] == "cuda")
    assert cuda["arch"] == "86"
    assert cuda["generator"] == "Visual Studio 17 2022"
    cpu = next(profile for profile in profiles if profile["backend"] == "cpu")
    assert cpu["generator"] == "Visual Studio 18 2026"


def test_runtime_env_for_hip_fallback_only_on_linux():
    profile = {"backend": "hip", "arch": "gfx806"}
    linux = {"platform": "linux", "rocm": {"version": "5.7.0"}}
    windows = {"platform": "windows", "rocm": {"version": "5.7.0"}}
    assert builder.runtime_env(profile, linux) == {"HSA_OVERRIDE_GFX_VERSION": "8.0.3"}
    assert builder.runtime_env(profile, windows) == {}
    assert builder.runtime_env({"backend": "cuda", "arch": "86"}, windows) == {}


def test_preflight_errors_on_cuda_vs2026_with_cuda_13_1(tmp_path):
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    profile = {
        "backend": "cuda",
        "arch": "86",
        "generator": "Visual Studio 18 2026",
        "build_dir": str(tmp_path / "build"),
    }
    info = _windows_base_info(["Visual Studio 18 2026"], cuda_version="13.1")
    items = builder.preflight(profile, {"path": str(repo_dir)}, info)
    errors = [item for item in items if item["level"] == "error"]
    assert any("CUDA 13.1 不支持" in item["text"] and "13.2" in item["hint"] for item in errors)


def test_preflight_switches_to_compatible_generator_when_available(tmp_path):
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    profile = {
        "backend": "cuda",
        "arch": "86",
        "generator": "Visual Studio 18 2026",
        "build_dir": str(tmp_path / "build"),
    }
    info = _windows_base_info(["Visual Studio 18 2026", "Visual Studio 17 2022"], cuda_version="13.1")
    items = builder.preflight(profile, {"path": str(repo_dir)}, info)
    assert not [item for item in items if item["level"] == "error"]
    warn = next(item for item in items if item["level"] == "warn")
    assert "Visual Studio 17 2022" in warn["text"] and "不兼容" in warn["text"]
    assert builder._effective_generator(profile, info) == "Visual Studio 17 2022"


def test_preflight_errors_on_old_rocm_for_new_llamacpp(tmp_path):
    repo = tmp_path / "llama.cpp"
    _write_hip_cmake(repo, "6.3")
    build = tmp_path / "build"
    profile = {
        "backend": "hip",
        "arch": "gfx1100",
        "generator": "Visual Studio 17 2022",
        "build_dir": str(build),
    }
    info = _windows_base_info(["Visual Studio 17 2022"], cuda_version="", rocm_version="5.7.0")
    items = builder.preflight(profile, {"path": str(repo)}, info)
    error = next(item for item in items if item["level"] == "error")
    assert "6.3" in error["text"] and "5.7" in error["text"]
    assert "b6150" in error["hint"]


def test_preflight_warns_on_gfx806_fallback(tmp_path):
    repo = tmp_path / "llama.cpp"
    repo.mkdir()
    profile = {
        "backend": "hip",
        "arch": "gfx806",
        "generator": "Visual Studio 17 2022",
        "build_dir": str(tmp_path / "build"),
    }
    info = _windows_base_info(["Visual Studio 17 2022"], cuda_version="", rocm_version="5.7.0")
    items = builder.preflight(profile, {"path": str(repo)}, info)
    assert not [item for item in items if item["level"] == "error"]
    warn = next(item for item in items if "gfx803" in item["text"])
    assert "实验性" in warn["text"]
    assert "HSA_OVERRIDE_GFX_VERSION" in warn["hint"]


def test_preflight_rejects_dropped_cuda_arch_and_bad_format(tmp_path):
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    profile = {
        "backend": "cuda",
        "arch": "sm_86",
        "generator": "Visual Studio 17 2022",
        "build_dir": str(tmp_path / "build"),
    }
    info = _windows_base_info(["Visual Studio 17 2022"], cuda_version="13.1")
    items = builder.preflight(profile, {"path": str(repo_dir)}, info)
    assert any(item["level"] == "error" and "sm_86" in item["text"] for item in items)

    profile["arch"] = "61"
    info = _windows_base_info(["Visual Studio 17 2022"], cuda_version="13.1")
    items = builder.preflight(profile, {"path": str(repo_dir)}, info)
    assert any(item["level"] == "error" and "CUDA 13.1" in item["text"] for item in items)


def test_installs_env_for_applies_runtime_env():
    from llama_panel.services import installs

    env = installs.env_for({"path": "C:/x", "runtime_env": {"HSA_OVERRIDE_GFX_VERSION": "8.0.3"}})
    assert env.get("HSA_OVERRIDE_GFX_VERSION") == "8.0.3"


# -- ROCm 5.7 gfx803 legacy compatibility build -----------------------------------
def _legacy_gfx803_info(tmp_path, compat_stl="C:/Tools/MSSTL-14.40"):
    rocm_dir = tmp_path / "ROCm" / "5.7"
    real_config = rocm_dir / "lib" / "cmake" / "hip" / "hip-config.cmake"
    real_config.parent.mkdir(parents=True, exist_ok=True)
    real_config.write_text("# fake hip config\n", encoding="utf-8")
    info = _windows_base_info(["Visual Studio 18 2026"], cuda_version="", rocm_version="5.7.32000-193a0b56e")
    info["gpus"] = [{"vendor": "amd", "name": "AMD Radeon RX 590 Series", "arch": "gfx803"}]
    info["rocm"] = {
        "installed": True,
        "detected": True,
        "version": "5.7.32000-193a0b56e",
        "path": str(rocm_dir),
        "hipcc": str(rocm_dir / "bin" / "hipcc.bat"),
        "clang": str(rocm_dir / "bin" / "clang++.exe"),
        "clang_c": str(rocm_dir / "bin" / "clang.exe"),
        "clang_major": 17,
        "supports_gfx803": True,
        "compat_stl": compat_stl,
        "error": "",
    }
    return info


def test_hip_compat_legacy_gfx803_accepts_rocm_57_without_switching(tmp_path):
    repo = tmp_path / "llama.cpp"
    _write_hip_cmake(repo, "6.3")
    info = _legacy_gfx803_info(tmp_path)
    result = compat.hip_compat(info, repo)
    assert result["ok"] is True and result["legacy"] is True
    assert result["required"] == "6.3"
    assert "兼容" in result["advice"] and "无需升级" in result["advice"]
    assert compat.hip_compatible_tag("5.7") == "b6150"


def test_preflight_and_generator_legacy_gfx803(tmp_path, monkeypatch):
    monkeypatch.setattr(
        builder, "_bundled_hip_launcher", lambda: str(tmp_path / "llama-panel-hip-launcher.exe")
    )
    repo = tmp_path / "llama.cpp"
    _write_hip_cmake(repo, "6.3")
    profile = {
        "backend": "hip",
        "arch": "gfx803",
        "generator": "Visual Studio 18 2026",
        "build_dir": str(tmp_path / "build"),
        "native": True,
    }
    info = _legacy_gfx803_info(tmp_path)
    assert builder._effective_generator(profile, info) == "Ninja"
    assert builder.hip_plan(profile, info)["legacy"] is True
    items = builder.preflight(profile, {"path": str(repo)}, info)
    assert not [item for item in items if item["level"] == "error"]
    assert any(item["level"] == "info" and "ROCm 5.7 gfx803 兼容构建" in item["text"] for item in items)

    profile_h = builder.make_profile({"id": "r", "path": str(repo)}, "hip", "gfx803", info)
    assert profile_h["generator"] == "Ninja"


def test_resolve_vars_legacy_gfx803_windows_compat_setup(tmp_path, monkeypatch):
    cache = tmp_path / "cache dir"
    launcher = tmp_path / "llama-panel-hip-launcher.exe"
    launcher.write_text("bundled launcher", encoding="utf-8")
    monkeypatch.setattr(builder.config, "cache_dir", lambda: cache)
    monkeypatch.setattr(builder, "_bundled_hip_launcher", lambda: str(launcher))

    repo = tmp_path / "llama.cpp"
    _write_hip_cmake(repo, "6.3")
    info = _legacy_gfx803_info(tmp_path)
    profile = {"backend": "hip", "arch": "gfx803", "native": True}
    variables = builder.resolve_vars(profile, info, str(repo))

    assert variables["GPU_TARGETS"] == "gfx803"
    assert variables["GGML_HIP_MMQ_MFMA"] == "OFF"
    assert variables["GGML_CUDA_FA"] == "OFF"
    assert variables["GGML_NATIVE"] == "OFF"
    assert variables["GGML_AVX2"] == "OFF" and variables["GGML_FMA"] == "OFF"
    assert variables["GGML_OPENMP"] == "OFF" and variables["GGML_LLAMAFILE"] == "OFF"
    assert variables["CMAKE_CXX_COMPILER"] == info["rocm"]["clang"]
    assert variables["CMAKE_C_COMPILER"] == info["rocm"]["clang_c"]
    flags = variables["CMAKE_CXX_FLAGS"]
    assert "-nostdinc++" in flags and "C:/Tools/MSSTL-14.40" in flags
    assert "-mfma" not in flags.split()
    assert "--dependent-lib=msvcrt" in variables["CMAKE_CXX_FLAGS_RELEASE"]
    assert variables["CMAKE_CXX_FLAGS_RELEASE"].startswith("-O2 ")
    assert "WUFFS_CONFIG__AVOID_CPU_ARCH" in variables["CMAKE_C_FLAGS"]
    # ROCm 5.7's hip-config.cmake asks for CMake 3.3, which CMake 4.x rejects by default.
    assert variables["CMAKE_POLICY_VERSION_MINIMUM"] == "3.5"

    legacy_dir = cache / "hip-legacy"
    assert f'-I"{(legacy_dir / "include").as_posix()}"' in flags
    assert '-isystem "C:/Tools/MSSTL-14.40"' in flags
    assert (legacy_dir / "include" / "hip" / "hip_fp8.h").is_file()
    assert (legacy_dir / "include" / "hip" / "hip_bf16.h").is_file()
    assert Path(variables["hip_DIR"]) == legacy_dir / "cmake" / "hip"
    version_file = (legacy_dir / "cmake" / "hip" / "hip-config-version.cmake").read_text(encoding="utf-8")
    assert '"6.3.0"' in version_file
    config_file = (legacy_dir / "cmake" / "hip" / "hip-config.cmake").read_text(encoding="utf-8")
    assert "hip-config.cmake" in config_file

    assert variables["GGML_CCACHE"] == "OFF"
    assert variables["CMAKE_CXX_COMPILER_LAUNCHER"] == str(launcher)
    assert variables["CMAKE_CXX_COMPILER_LAUNCHER"].endswith(".exe")
    assert not list(legacy_dir.glob("*.cmd"))
    assert not (legacy_dir / "hip_legacy_compile.py").exists()


def test_resolve_vars_legacy_gfx803_source_fallback_uses_python_script_list(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    fake_python = str(tmp_path / "Python Real" / "python.exe")
    monkeypatch.setattr(builder.config, "cache_dir", lambda: cache)
    monkeypatch.setattr(builder, "_bundled_hip_launcher", lambda: "")
    monkeypatch.setattr(builder, "_launcher_python", lambda: fake_python)

    repo = tmp_path / "llama.cpp"
    _write_hip_cmake(repo, "6.3")
    info = _legacy_gfx803_info(tmp_path)
    variables = builder.resolve_vars({"backend": "hip", "arch": "gfx803", "native": True}, info, str(repo))
    script = builder.DATA_DIR / "hip_legacy_compile.py"
    assert script.is_file()
    assert variables["CMAKE_CXX_COMPILER_LAUNCHER"] == f"{fake_python};{script}"
    legacy_dir = cache / "hip-legacy"
    assert not list(legacy_dir.glob("*.cmd"))
    assert not (legacy_dir / "hip_legacy_compile.py").exists()
    assert f'-I"{(legacy_dir / "include").as_posix()}"' in variables["CMAKE_CXX_FLAGS"]


def test_resolve_vars_legacy_gfx803_falls_back_to_stl_shim_flags(tmp_path, monkeypatch):
    monkeypatch.setattr(builder.config, "cache_dir", lambda: tmp_path / "cache")
    monkeypatch.setattr(
        builder, "_bundled_hip_launcher", lambda: str(tmp_path / "llama-panel-hip-launcher.exe")
    )
    repo = tmp_path / "llama.cpp"
    _write_hip_cmake(repo, "6.3")
    info = _legacy_gfx803_info(tmp_path, compat_stl="")
    variables = builder.resolve_vars({"backend": "hip", "arch": "gfx803", "native": True}, info, str(repo))
    flags = variables["CMAKE_CXX_FLAGS"]
    assert "-nostdinc++" not in flags
    assert "-D_ALLOW_COMPILER_AND_STL_VERSION_MISMATCH=1" in flags
    assert "-D__is_trivially_equality_comparable(...)=false" in flags
    assert "-fno-cuda-host-device-constexpr" in flags
    assert "-mfma" in flags.split()


def test_bundled_hip_launcher_resolves_next_to_frozen_executable(tmp_path, monkeypatch):
    name = "llama-panel-hip-launcher.exe" if os.name == "nt" else "llama-panel-hip-launcher"
    panel = tmp_path / ("llama-panel.exe" if os.name == "nt" else "llama-panel")
    panel.write_text("", encoding="utf-8")
    helper = tmp_path / name
    helper.write_text("", encoding="utf-8")
    monkeypatch.setattr(builder.sys, "executable", str(panel))
    monkeypatch.setattr(builder.sys, "frozen", False, raising=False)
    assert builder._bundled_hip_launcher() == ""
    monkeypatch.setattr(builder.sys, "frozen", True, raising=False)
    assert Path(builder._bundled_hip_launcher()) == helper.resolve()


def test_hip_legacy_assets_raises_when_no_launcher_available(tmp_path, monkeypatch):
    monkeypatch.setattr(builder.config, "cache_dir", lambda: tmp_path / "cache")
    monkeypatch.setattr(builder, "_bundled_hip_launcher", lambda: "")
    monkeypatch.setattr(builder, "_launcher_python", lambda: "")
    info = _legacy_gfx803_info(tmp_path)
    with pytest.raises(builder.BuildError, match="launcher"):
        builder._hip_legacy_assets(info)


def test_preflight_legacy_gfx803_errors_without_launcher(tmp_path, monkeypatch):
    monkeypatch.setattr(builder, "_bundled_hip_launcher", lambda: "")
    monkeypatch.setattr(builder, "_launcher_python", lambda: "")
    repo = tmp_path / "llama.cpp"
    _write_hip_cmake(repo, "6.3")
    info = _legacy_gfx803_info(tmp_path)
    profile = {
        "backend": "hip",
        "arch": "gfx803",
        "generator": "Visual Studio 18 2026",
        "build_dir": str(tmp_path / "build"),
    }
    items = builder.preflight(profile, {"path": str(repo)}, info)
    errors = [item for item in items if item["level"] == "error"]
    assert any("launcher" in item["text"] for item in errors)


def test_hip_legacy_launcher_metadata_formats_bundled_and_python(tmp_path):
    bundled = builder._hip_legacy_launcher_metadata("C:/app/llama-panel-hip-launcher.exe")
    assert bundled == {"kind": "bundled", "path": "C:/app/llama-panel-hip-launcher.exe", "script": ""}
    python_list = builder._hip_legacy_launcher_metadata(
        "C:/Python Real/python.exe;C:/repo/llama_panel/data/hip_legacy_compile.py"
    )
    assert python_list == {
        "kind": "python",
        "path": "C:/Python Real/python.exe",
        "script": "C:/repo/llama_panel/data/hip_legacy_compile.py",
    }


def test_launcher_python_skips_windowsapps_store_stub(tmp_path, monkeypatch):
    name = "python.exe" if os.name == "nt" else "python"
    stub_dir = tmp_path / "WindowsApps"
    real_dir = tmp_path / "PythonReal"
    stub_dir.mkdir()
    real_dir.mkdir()
    stub = stub_dir / name
    real = real_dir / name
    stub.write_text("stub", encoding="utf-8")
    real.write_text("real", encoding="utf-8")
    fake_exe = tmp_path / ("llama-panel.exe" if os.name == "nt" else "llama-panel")
    monkeypatch.setattr(builder.sys, "executable", str(fake_exe))
    monkeypatch.setenv("PATH", os.pathsep.join([str(stub_dir), str(real_dir)]))
    monkeypatch.setattr(builder, "_py_launcher_candidates", lambda: [])
    monkeypatch.setattr(builder, "_registry_python_candidates", lambda: [])
    monkeypatch.setattr(builder, "_common_python_candidates", lambda: [])
    tried: list[Path] = []

    def fake_works(path: str) -> bool:
        tried.append(Path(path))
        return Path(path) == real

    monkeypatch.setattr(builder, "_python_works", fake_works)
    assert builder._launcher_python() == str(real)
    assert real in tried
    assert stub not in tried


def test_launcher_python_returns_empty_when_only_store_stub(tmp_path, monkeypatch):
    name = "python.exe" if os.name == "nt" else "python"
    stub_dir = tmp_path / "WindowsApps"
    stub_dir.mkdir()
    stub = stub_dir / name
    stub.write_text("stub", encoding="utf-8")
    monkeypatch.setattr(builder.sys, "executable", str(tmp_path / "llama-panel.exe"))
    monkeypatch.setenv("PATH", str(stub_dir))
    monkeypatch.setattr(builder, "_py_launcher_candidates", lambda: [])
    monkeypatch.setattr(builder, "_registry_python_candidates", lambda: [])
    monkeypatch.setattr(builder, "_common_python_candidates", lambda: [])
    tried: list[str] = []

    def fake_works(path: str) -> bool:
        tried.append(path)
        return False

    monkeypatch.setattr(builder, "_python_works", fake_works)
    assert builder._launcher_python() == ""
    assert str(stub) not in tried


def test_python_candidates_finds_common_windows_install_dir(tmp_path, monkeypatch):
    if os.name != "nt":
        pytest.skip("Windows-only install discovery")
    local = tmp_path / "LocalAppData"
    python_dir = local / "Programs" / "Python" / "Python312"
    python_dir.mkdir(parents=True)
    exe = python_dir / "python.exe"
    exe.write_text("real", encoding="utf-8")
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "PF"))
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path / "PF86"))
    monkeypatch.setenv("PATH", "")
    monkeypatch.setattr(builder.sys, "executable", str(tmp_path / "llama-panel.exe"))
    monkeypatch.setattr(builder, "_py_launcher_candidates", lambda: [])
    monkeypatch.setattr(builder, "_registry_python_candidates", lambda: [])
    candidates = builder._python_candidates()
    assert str(exe) in candidates


def test_py_launcher_candidates_parses_py_minus_zero_p_and_skips_windowsapps(tmp_path, monkeypatch):
    if os.name != "nt":
        pytest.skip("Windows-only py launcher discovery")
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    py_exe = fake_bin / "py.exe"
    py_exe.write_text("", encoding="utf-8")
    stub_bin = tmp_path / "WindowsApps"
    stub_bin.mkdir()
    (stub_bin / "py.exe").write_text("", encoding="utf-8")
    monkeypatch.setenv("PATH", os.pathsep.join([str(stub_bin), str(fake_bin)]))
    monkeypatch.setenv("WINDIR", str(tmp_path / "NoWindows"))
    monkeypatch.setattr(
        builder,
        "capture",
        lambda cmd, timeout=5: (
            0,
            " -V:3.12 *        C:\\Users\\me\\Python312\\python.exe\n"
            " -V:3.11          C:\\Python311\\python.exe\n",
        ),
    )
    assert builder._py_launcher_candidates() == [
        "C:\\Users\\me\\Python312\\python.exe",
        "C:\\Python311\\python.exe",
    ]


def test_python_works_accepts_real_interpreter():
    import sys

    if Path(sys.executable).name.lower().startswith("python"):
        assert builder._python_works(sys.executable)


def test_prepend_windows_sdk_bin_adds_mt_tool_dir(tmp_path, monkeypatch):
    sdk_bin = tmp_path / "PF86" / "Windows Kits" / "10" / "bin" / "10.0.26100.0" / "x64"
    sdk_bin.mkdir(parents=True)
    (sdk_bin / "mt.exe").write_text("", encoding="utf-8")
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path / "PF86"))
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "PF"))
    env = {"PATH": r"C:\Windows"}
    builder._prepend_windows_sdk_bin(env, {"platform": "windows"})
    assert str(sdk_bin) in env["PATH"].split(os.pathsep)
    assert env["WindowsSdkVerBinPath"] == str(sdk_bin)


def test_preflight_hip_windows_requires_ninja(tmp_path):
    repo = tmp_path / "llama.cpp"
    repo.mkdir()
    profile = {
        "backend": "hip",
        "arch": "gfx1100",
        "generator": "Visual Studio 17 2022",
        "build_dir": str(tmp_path / "build"),
    }
    info = _windows_base_info(["Visual Studio 17 2022"], cuda_version="", rocm_version="5.7.0")
    info["tools"]["ninja"] = {"path": "", "version": "", "ok": False}
    items = builder.preflight(profile, {"path": str(repo)}, info)
    assert any(item["level"] == "error" and "Ninja" in item["text"] for item in items)
