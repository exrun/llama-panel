from __future__ import annotations

import pytest

from llama_panel.services import builder


def test_artifact_dir_flat_layout(tmp_path):
    build = tmp_path / "build"
    (build / "bin").mkdir(parents=True)
    (build / "bin" / "llama-server").write_text("x", encoding="utf-8")
    assert builder._artifact_dir(build) == build / "bin"


def test_artifact_dir_multiconfig_layout(tmp_path):
    build = tmp_path / "build"
    release = build / "bin" / "Release"
    release.mkdir(parents=True)
    (release / "llama-server.exe").write_text("x", encoding="utf-8")
    (release / "ggml.dll").write_text("x", encoding="utf-8")
    assert builder._artifact_dir(build) == release


def test_artifact_dir_missing_bin(tmp_path):
    with pytest.raises(builder.BuildError):
        builder._artifact_dir(tmp_path)


def test_is_multi_config():
    assert builder.is_multi_config("Visual Studio 17 2022")
    assert builder.is_multi_config("Xcode")
    assert builder.is_multi_config("Ninja Multi-Config")
    assert not builder.is_multi_config("Ninja")
    assert not builder.is_multi_config("Unix Makefiles")


def test_default_generator_prefers_visual_studio_on_windows():
    info = {
        "platform": "windows",
        "tools": {
            "ninja": {"path": "C:/ninja.exe", "version": ""},
            "vswhere": {"path": "C:/vswhere.exe", "version": ""},
            "cl": {"path": "", "version": ""},
        },
    }
    assert builder._default_generator(info) == "Visual Studio 17 2022"
    info["tools"]["vswhere"]["path"] = ""
    assert builder._default_generator(info) == "Visual Studio 17 2022"
    info["tools"]["cl"]["path"] = "C:/cl.exe"
    assert builder._default_generator(info) == "Ninja"


def test_resolve_vars_cuda_arch():
    info = {"rocm": {"path": "", "clang": ""}, "cuda": {"arch": "89"}}
    variables = builder.resolve_vars({"backend": "cuda", "arch": "", "native": True}, info)
    assert variables["GGML_CUDA"] == "ON"
    assert variables["CMAKE_CUDA_ARCHITECTURES"] == "89"


def test_resolve_vars_cuda_without_detected_arch():
    info = {"rocm": {"path": "", "clang": ""}, "cuda": {"arch": ""}}
    variables = builder.resolve_vars({"backend": "cuda", "arch": "", "native": True}, info)
    assert variables["GGML_CUDA"] == "ON"
    assert "CMAKE_CUDA_ARCHITECTURES" not in variables


def test_backend_supported_by_os():
    assert builder.backend_supported("metal", {"platform": "darwin"})
    assert not builder.backend_supported("metal", {"platform": "linux"})
    assert builder.backend_supported("vulkan", {"platform": "windows"})


def test_default_profiles_offer_cuda_for_nvidia_gpu_without_nvcc():
    info = {
        "platform": "windows",
        "cpu": {"threads": 8},
        "gpus": [{"vendor": "nvidia", "name": "RTX 4060", "arch": "89"}],
        "rocm": {"installed": False},
        "cuda": {"installed": False, "arch": "89"},
        "vulkan": {"available": False},
        "tools": {"vswhere": {"path": "C:/vswhere.exe"}},
    }
    repo = {"id": "rp1", "path": "C:/llama.cpp"}
    profiles = builder.default_profiles(repo, info)
    backends = [profile["backend"] for profile in profiles]
    assert "cuda" in backends
    assert "cpu" in backends
    cuda = next(profile for profile in profiles if profile["backend"] == "cuda")
    assert cuda["arch"] == "89"


def test_default_profiles_offer_vulkan_for_non_nvidia_gpu():
    info = {
        "platform": "linux",
        "cpu": {"threads": 8},
        "gpus": [{"vendor": "amd", "name": "RX 7800", "arch": ""}],
        "rocm": {"installed": False},
        "cuda": {"installed": False, "arch": ""},
        "vulkan": {"available": False},
        "tools": {},
    }
    repo = {"id": "rp1", "path": "/home/user/llama.cpp"}
    backends = [profile["backend"] for profile in builder.default_profiles(repo, info)]
    assert "vulkan" in backends
    assert "cuda" not in backends
    assert "cpu" in backends


def test_preflight_reports_missing_msvc_on_windows(tmp_path):
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    profile = {
        "backend": "cpu",
        "generator": "Visual Studio 17 2022",
        "build_dir": str(tmp_path / "build"),
    }
    info = {
        "platform": "windows",
        "tools": {
            "cmake": {"path": "cmake.exe", "version": ""},
            "git": {"path": "git.exe", "version": ""},
            "vswhere": {"path": "", "version": ""},
            "msvc": {"path": "", "version": "", "install_path": ""},
            "ninja": {"path": "", "version": ""},
            "cl": {"path": "", "version": ""},
        },
        "disk_free_gib": 50,
        "rocm": {"installed": False},
        "cuda": {"installed": False},
        "vulkan": {"available": False},
    }
    items = builder.preflight(profile, {"path": str(repo_dir)}, info)
    assert any(item["level"] == "error" and "MSVC" in item["text"] for item in items)
