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


def test_default_generator_uses_detected_visual_studio_version():
    info = {
        "platform": "windows",
        "tools": {
            "ninja": {"path": "", "version": ""},
            "cl": {"path": "", "version": ""},
            "msvc": {
                "path": "C:/cl.exe",
                "generator": "Visual Studio 18 2026",
                "generators": ["Visual Studio 18 2026"],
            },
        },
    }
    assert builder._default_generator(info) == "Visual Studio 18 2026"


def test_effective_generator_falls_back_when_configured_generator_is_unavailable():
    info = {
        "platform": "windows",
        "tools": {
            "msvc": {
                "generator": "Visual Studio 18 2026",
                "generators": ["Visual Studio 18 2026", "Visual Studio 17 2022"],
            }
        },
    }
    assert (
        builder._effective_generator({"generator": "Visual Studio 17 2022"}, info) == "Visual Studio 17 2022"
    )
    assert (
        builder._effective_generator({"generator": "Visual Studio 16 2019"}, info) == "Visual Studio 18 2026"
    )
    assert builder._effective_generator({"generator": "Ninja"}, info) == "Ninja"
    assert (
        builder._effective_generator({"generator": "Visual Studio 16 2019"}, {"platform": "linux"})
        == "Visual Studio 16 2019"
    )


def test_build_env_adds_msvc_utf8_flag_on_windows_only():
    env = {}
    builder._add_msvc_utf8_option(env, {"platform": "windows"})
    assert env["CL"] == "/utf-8"
    env = {"CL": "/DNDEBUG"}
    builder._add_msvc_utf8_option(env, {"platform": "windows"})
    assert env["CL"] == "/DNDEBUG /utf-8"
    env = {"CL": "/utf-8 /DNDEBUG"}
    builder._add_msvc_utf8_option(env, {"platform": "windows"})
    assert env["CL"] == "/utf-8 /DNDEBUG"
    env = {"CL": "/source-charset:utf-8"}
    builder._add_msvc_utf8_option(env, {"platform": "windows"})
    assert env["CL"] == "/source-charset:utf-8"
    env = {}
    builder._add_msvc_utf8_option(env, {"platform": "linux"})
    assert "CL" not in env


def test_clear_stale_cmake_cache_when_generator_changes(tmp_path):
    build = tmp_path / "build"
    (build / "CMakeFiles").mkdir(parents=True)
    (build / "CMakeFiles" / "stale.txt").write_text("x", encoding="utf-8")
    (build / "CMakeCache.txt").write_text(
        "CMAKE_GENERATOR:INTERNAL=Visual Studio 17 2022\nCMAKE_BUILD_TYPE:STRING=Release\n",
        encoding="utf-8",
    )
    assert builder._cached_generator(build) == "Visual Studio 17 2022"
    assert builder._clear_generator_cache(build) is True
    assert not (build / "CMakeCache.txt").exists()
    assert not (build / "CMakeFiles").exists()
    assert builder._cached_generator(build) == ""
    assert builder._clear_generator_cache(build) is False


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


def test_artifact_dir_rejects_empty_or_non_binary_bin(tmp_path):
    build = tmp_path / "build"
    (build / "bin").mkdir(parents=True)
    with pytest.raises(builder.BuildError):
        builder._artifact_dir(build)
    (build / "bin" / "ggml.dll").write_text("x", encoding="utf-8")
    with pytest.raises(builder.BuildError):
        builder._artifact_dir(build)


def test_artifact_dir_skips_invalid_config_dir(tmp_path):
    build = tmp_path / "build"
    release = build / "bin" / "Release"
    release.mkdir(parents=True)
    (release / "ggml.dll").write_text("x", encoding="utf-8")
    (build / "bin" / "llama-cli.exe").write_text("x", encoding="utf-8")
    assert builder._artifact_dir(build) == build / "bin"
    assert builder._artifact_dir(build, generator="Ninja") == build / "bin"


def test_artifact_dir_prefers_flat_bin_for_single_config_and_release_for_multi(tmp_path):
    build = tmp_path / "build"
    release = build / "bin" / "Release"
    release.mkdir(parents=True)
    (release / "llama-server.exe").write_text("x", encoding="utf-8")
    (build / "bin" / "llama-server.exe").write_text("x", encoding="utf-8")
    assert builder._artifact_dir(build, generator="Ninja") == build / "bin"
    assert builder._artifact_dir(build, generator="Visual Studio 17 2022") == release


def test_copy_install_uses_expected_generator_layout(tmp_path):
    build = tmp_path / "build"
    release = build / "bin" / "Release"
    release.mkdir(parents=True)
    (release / "llama-server.exe").write_text("old", encoding="utf-8")
    (build / "bin" / "llama-server.exe").write_text("new", encoding="utf-8")
    dest = tmp_path / "install"
    count = builder._copy_install(build, dest, generator="Ninja")
    assert count == 1
    assert (dest / "llama-server.exe").read_text(encoding="utf-8") == "new"
