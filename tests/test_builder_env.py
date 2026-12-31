from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from llama_panel.services import builder

_FAKE_TOKEN = "".join(["tok", "en_", "dummy_", "9f3a"])
_FAKE_SECRET_VALUE = "".join(["top", "_value_", "7b1c"])
_FAKE_CRED = "".join(["ali", "ce", ":", "pw", "987"])


def _windows_info(tmp_path: Path) -> dict:
    cmake = tmp_path / "tools" / "cmake" / "bin" / "cmake.exe"
    ninja = tmp_path / "tools" / "ninja" / "ninja.exe"
    for exe in (cmake, ninja):
        exe.parent.mkdir(parents=True, exist_ok=True)
        exe.write_text("", encoding="utf-8")
    rocm_root = tmp_path / "ROCm" / "5.7"
    clang = rocm_root / "bin" / "clang++.exe"
    clang.parent.mkdir(parents=True, exist_ok=True)
    clang.write_text("", encoding="utf-8")
    return {
        "platform": "windows",
        "cpu": {"threads": 8},
        "disk_free_gib": 50,
        "gpus": [],
        "tools": {
            "cmake": {"path": str(cmake), "version": "cmake version 3.31.0", "ok": True},
            "ninja": {"path": str(ninja), "version": "1.12.1", "ok": True},
            "git": {
                "path": str(tmp_path / "tools" / "git" / "cmd" / "git.exe"),
                "version": "git version 2.43",
                "ok": True,
            },
            "gcc": {"path": "", "version": "gcc 13", "ok": False},
            "cl": {"path": "", "version": "", "ok": False},
            "msvc": {
                "path": "",
                "version": "",
                "generator": "Visual Studio 17 2022",
                "generators": ["Visual Studio 17 2022"],
            },
        },
        "rocm": {
            "installed": True,
            "version": "5.7.0",
            "path": str(rocm_root),
            "clang": str(clang),
            "clang_c": str(rocm_root / "bin" / "clang.exe"),
            "clang_major": 17,
            "compat_stl": "",
        },
        "cuda": {"installed": False, "version": "", "path": "", "nvcc": "", "arch": ""},
        "vulkan": {"available": False, "glslc": ""},
    }


def _windows_legacy_info(tmp_path: Path) -> dict:
    rocm_dir = tmp_path / "ROCm" / "5.7"
    real_config = rocm_dir / "lib" / "cmake" / "hip" / "hip-config.cmake"
    real_config.parent.mkdir(parents=True, exist_ok=True)
    real_config.write_text("# fake hip config\n", encoding="utf-8")
    info = _windows_info(tmp_path)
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
        "compat_stl": "C:/Tools/MSSTL-14.40",
        "supports_gfx803": True,
        "error": "",
    }
    info["tools"]["cmake"]["version"] = "cmake version 4.5.2"
    return info


def _write_hip_requirement(repo: Path, version: str = "6.3") -> None:
    path = repo / "ggml" / "src" / "ggml-hip" / "CMakeLists.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "find_package(hip REQUIRED)\n"
        f"if (${{hip_VERSION}} VERSION_LESS {version})\n"
        f'    message(FATAL_ERROR "At least ROCM/HIP V{version} is required")\n'
        "endif()\n",
        encoding="utf-8",
    )


# -- build_env -------------------------------------------------------------------
def test_build_env_windows_preserves_system_env_and_orders_path(tmp_path, monkeypatch):
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path / "PF86"))
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "PF"))
    monkeypatch.delenv("WindowsSdkDir", raising=False)
    monkeypatch.delenv("WindowsKitsDir", raising=False)
    info = _windows_info(tmp_path)
    windows_apps = tmp_path / "AppData" / "Local" / "Microsoft" / "WindowsApps"
    system32 = tmp_path / "Windows" / "System32"
    windows_apps.mkdir(parents=True)
    system32.mkdir(parents=True)
    sdk_bin = tmp_path / "PF86" / "Windows Kits" / "10" / "bin" / "10.0.26100.0" / "x64"
    sdk_bin.mkdir(parents=True)
    (sdk_bin / "mt.exe").write_text("", encoding="utf-8")
    custom_tools = tmp_path / "custom-bin"
    custom_tools.mkdir()
    user_bin = tmp_path / "user-bin"
    user_bin.mkdir()

    base_env = {
        "SystemRoot": r"C:\Windows",
        "ComSpec": r"C:\Windows\System32\cmd.exe",
        "TEMP": str(tmp_path / "temp"),
        "TMP": str(tmp_path / "tmp"),
        "USERPROFILE": str(tmp_path / "profile"),
        "APPDATA": str(tmp_path / "appdata"),
        "LOCALAPPDATA": str(tmp_path / "localappdata"),
        "ProgramFiles": str(tmp_path / "PF"),
        "ProgramFiles(x86)": str(tmp_path / "PF86"),
        "PATH": os.pathsep.join([str(windows_apps), str(system32), str(custom_tools), str(system32)]),
        "HTTPS_PROXY": "http://proxy:8080",
        "INCLUDE": r"C:\VS\include",
        "LIB": r"C:\VS\lib",
        "CL": "/DEXISTING",
        "MY_SECRET_TOKEN": "do-not-keep",
        "UNRELATED_VAR": "drop-me",
    }
    profile = {
        "backend": "cpu",
        "arch": "",
        "env": {
            "PATH": str(user_bin),
            "CL": "/HACK",
            "INCLUDE": r"C:\evil",
            "LLAMA_TEST_FLAG": "1",
        },
    }
    env = builder.build_env(profile, info, base_env=base_env)

    for key in (
        "SystemRoot",
        "ComSpec",
        "TEMP",
        "TMP",
        "USERPROFILE",
        "APPDATA",
        "LOCALAPPDATA",
        "ProgramFiles",
        "ProgramFiles(x86)",
        "HTTPS_PROXY",
    ):
        assert env.get(key) == base_env[key], key
    assert env["INCLUDE"] == r"C:\VS\include"
    assert env["LIB"] == r"C:\VS\lib"
    assert env["CL"] == "/DEXISTING /utf-8"
    assert env["VSLANG"] == "1033"
    assert env["LLAMA_TEST_FLAG"] == "1"
    assert "MY_SECRET_TOKEN" not in env
    assert "UNRELATED_VAR" not in env

    parts = env["PATH"].split(os.pathsep)
    cmake_bin = str(tmp_path / "tools" / "cmake" / "bin")
    ninja_bin = str(tmp_path / "tools" / "ninja")
    rocm_bin = str(tmp_path / "ROCm" / "5.7" / "bin")
    assert parts[0] == cmake_bin
    assert ninja_bin in parts
    assert rocm_bin in parts
    assert str(sdk_bin) in parts
    assert parts.index(str(user_bin)) < parts.index(str(system32))
    assert parts.index(str(cmake_bin)) < parts.index(str(system32))
    assert parts.index(str(system32)) < parts.index(str(windows_apps))
    assert parts[-1] == str(windows_apps)
    assert parts.count(str(windows_apps)) == 1
    assert parts.count(str(system32)) == 1

    warnings = "\n".join(builder.env_protection_warnings(profile))
    assert "CL" in warnings and "INCLUDE" in warnings and "PATH" in warnings
    assert "LLAMA_TEST_FLAG" not in warnings


def test_build_env_respects_existing_vslang(tmp_path, monkeypatch):
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path / "PF86"))
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "PF"))
    monkeypatch.setattr(builder, "_windows_sdk_bin_dirs", lambda: [])
    info = _windows_info(tmp_path)
    env = builder.build_env(
        {"backend": "cpu", "env": {}},
        info,
        base_env={"SystemRoot": r"C:\Windows", "PATH": "", "VSLANG": "2052"},
    )
    assert env["VSLANG"] == "2052"
    env = builder.build_env(
        {"backend": "cpu", "env": {"VSLANG": "1041"}},
        info,
        base_env={"SystemRoot": r"C:\Windows", "PATH": ""},
    )
    assert env["VSLANG"] == "1041"


def test_build_env_windows_pins_cuda_path_and_versioned_env(tmp_path, monkeypatch):
    monkeypatch.setattr(builder, "_windows_sdk_bin_dirs", lambda: [])
    info = _windows_info(tmp_path)
    root = r"C:\Program Files\NVIDIA GPU Computing Toolkit\CUDA\v13.5"
    info["cuda"] = {
        "installed": True,
        "version": "13.5",
        "path": root,
        "nvcc": root + r"\bin\nvcc.exe",
        "arch": "86",
    }
    env = builder.build_env(
        {"backend": "cuda", "env": {}},
        info,
        base_env={
            "SystemRoot": r"C:\Windows",
            "PATH": "",
            "CUDA_PATH": r"C:\Program Files\NVIDIA GPU Computing Toolkit\CUDA\v12.8",
            "CUDA_PATH_V12_8": r"C:\Program Files\NVIDIA GPU Computing Toolkit\CUDA\v12.8",
        },
    )
    # MSBuild's CUDA 13.5.props reads CUDA_PATH_V13_5 (not CUDA_PATH/CUDAToolkit_ROOT);
    # a stale versioned variable from another toolkit must not survive.
    assert env["CUDA_PATH"] == root
    assert env["CUDA_PATH_V13_5"] == root
    assert "CUDA_PATH_V12_8" not in env
    snapshot = builder.env_snapshot(env)
    assert snapshot["CUDA_PATH_V13_5"] == root

    # Without detected CUDA info, an explicit versioned variable in the base env is preserved.
    info_without_cuda = _windows_info(tmp_path)
    kept = builder.build_env(
        {"backend": "cpu", "env": {}},
        info_without_cuda,
        base_env={"SystemRoot": r"C:\Windows", "PATH": "", "CUDA_PATH_V12_8": r"C:\CUDA\v12.8"},
    )
    assert kept["CUDA_PATH_V12_8"] == r"C:\CUDA\v12.8"


def test_build_env_windows_pins_vulkan_sdk_and_keeps_sdk_vars(tmp_path, monkeypatch):
    monkeypatch.setattr(builder, "_windows_sdk_bin_dirs", lambda: [])
    info = _windows_info(tmp_path)
    sdk = r"C:\VulkanSDK\1.4.370.0"
    info["vulkan"] = {
        "available": True,
        "sdk": sdk,
        "glslc": sdk + r"\Bin\glslc.exe",
        "headers": True,
        "loader": True,
    }
    env = builder.build_env(
        {"backend": "vulkan", "env": {}},
        info,
        base_env={
            "SystemRoot": r"C:\Windows",
            "PATH": "",
            "VULKAN_SDK": r"C:\VulkanSDK\1.3.0.0",
            "WindowsSdkDir_10": r"C:\Program Files (x86)\Windows Kits\10",
            "WindowsKitsDir": r"C:\Program Files (x86)\Windows Kits\10",
        },
    )
    assert env["VULKAN_SDK"] == sdk
    assert env["VK_SDK_PATH"] == sdk
    assert env["WindowsSdkDir_10"] == r"C:\Program Files (x86)\Windows Kits\10"
    assert env["WindowsKitsDir"] == r"C:\Program Files (x86)\Windows Kits\10"


def test_build_env_posix_keeps_base_env_without_windows_vars(tmp_path):
    info = {
        "platform": "linux",
        "tools": {
            "cmake": {"path": "/opt/tools/cmake/bin/cmake", "version": "cmake version 3.31.0"},
            "ninja": {"path": "/opt/tools/ninja/ninja", "version": "1.12.1"},
        },
        "rocm": {},
        "cuda": {},
    }
    base_env = {
        "HOME": "/home/me",
        "PATH": os.pathsep.join(["/usr/local/bin", "/usr/bin", "/bin"]),
        "SSL_CERT_FILE": "/etc/ssl/cert.pem",
        "LANG": "C.UTF-8",
    }
    env = builder.build_env({"backend": "cpu", "env": {}}, info, base_env=base_env)
    assert env["HOME"] == "/home/me"
    assert env["SSL_CERT_FILE"] == "/etc/ssl/cert.pem"
    assert env["LANG"] == "C.UTF-8"
    assert "VSLANG" not in env
    assert "CL" not in env
    parts = env["PATH"].split(os.pathsep)
    assert parts[0] == str(Path("/opt/tools/cmake/bin"))
    assert str(Path("/opt/tools/ninja")) in parts
    assert "/usr/bin" in parts


# -- profile.cmake_vars protection ------------------------------------------------
def test_resolve_vars_protects_managed_keys_and_keeps_extensions():
    info = {"platform": "linux", "rocm": {"path": "", "clang": ""}, "cuda": {"arch": ""}}
    profile = {
        "backend": "cpu",
        "arch": "",
        "native": True,
        "cmake_vars": {
            "GGML_NATIVE": "OFF",
            "GGML_CUDA": "ON",
            "CMAKE_CXX_FLAGS": "-O3",
            "MY_FLAG": "ON",
        },
    }
    variables = builder.resolve_vars(profile, info)
    assert variables["GGML_NATIVE"] == "ON"
    assert "GGML_CUDA" not in variables
    assert variables["MY_FLAG"] == "ON"
    # Not managed for a plain CPU profile: user extensions remain allowed.
    assert variables["CMAKE_CXX_FLAGS"] == "-O3"
    warnings = "\n".join(builder.cmake_var_warnings(profile, info))
    assert "GGML_NATIVE" in warnings and "GGML_CUDA" in warnings
    assert "MY_FLAG" not in warnings
    assert "CMAKE_CXX_FLAGS" not in warnings


def test_resolve_vars_protects_legacy_gfx803_managed_vars(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    launcher = tmp_path / "llama-panel-hip-launcher.exe"
    launcher.write_text("bundled launcher", encoding="utf-8")
    monkeypatch.setattr(builder.config, "cache_dir", lambda: cache)
    monkeypatch.setattr(builder, "_bundled_hip_launcher", lambda: str(launcher))
    repo = tmp_path / "llama.cpp"
    _write_hip_requirement(repo)
    info = _windows_legacy_info(tmp_path)
    protected_override = {
        "CMAKE_CXX_FLAGS": "-DEVIL",
        "CMAKE_CXX_FLAGS_RELEASE": "-O0",
        "CMAKE_C_FLAGS_RELEASE": "-O0",
        "CMAKE_C_FLAGS": "-DEVIL_C",
        "CMAKE_C_COMPILER": "C:/evil/clang.exe",
        "CMAKE_CXX_COMPILER": "C:/evil/clang++.exe",
        "CMAKE_CXX_COMPILER_LAUNCHER": "C:/evil/launcher.exe",
        "CMAKE_HIP_COMPILER": "C:/evil/hipclang.exe",
        "hip_DIR": "C:/evil/hip",
        "CMAKE_POLICY_VERSION_MINIMUM": "9.9",
        "GGML_AVX": "ON",
        "GGML_AVX2": "ON",
        "GGML_FMA": "ON",
        "GGML_F16C": "ON",
        "GGML_BMI2": "ON",
        "GGML_OPENMP": "ON",
        "GGML_LLAMAFILE": "ON",
        "GGML_CUDA_FA": "ON",
        "GGML_CCACHE": "ON",
    }
    profile = {
        "backend": "hip",
        "arch": "gfx803",
        "native": True,
        "cmake_vars": {**protected_override, "MY_CUSTOM_FLAG": "ON"},
    }
    variables = builder.resolve_vars(profile, info, str(repo))

    assert variables["CMAKE_CXX_COMPILER"] == info["rocm"]["clang"]
    assert variables["CMAKE_C_COMPILER"] == info["rocm"]["clang_c"]
    assert variables["CMAKE_HIP_COMPILER"] == info["rocm"]["clang"]
    assert variables["CMAKE_CXX_COMPILER_LAUNCHER"] == str(launcher)
    assert variables["hip_DIR"] == str(cache / "hip-legacy" / "cmake" / "hip")
    assert variables["CMAKE_POLICY_VERSION_MINIMUM"] == "3.5"
    assert "-nostdinc++" in variables["CMAKE_CXX_FLAGS"]
    assert "C:/Tools/MSSTL-14.40" in variables["CMAKE_CXX_FLAGS"]
    assert variables["CMAKE_CXX_FLAGS_RELEASE"].startswith("-O2 ")
    assert "--dependent-lib=msvcrt" in variables["CMAKE_CXX_FLAGS_RELEASE"]
    assert "WUFFS_CONFIG__AVOID_CPU_ARCH" in variables["CMAKE_C_FLAGS"]
    for key in (
        "GGML_AVX",
        "GGML_AVX2",
        "GGML_FMA",
        "GGML_F16C",
        "GGML_BMI2",
        "GGML_OPENMP",
        "GGML_LLAMAFILE",
        "GGML_CUDA_FA",
        "GGML_CCACHE",
    ):
        assert variables[key] == "OFF", key
    assert variables["MY_CUSTOM_FLAG"] == "ON"

    warnings = "\n".join(builder.cmake_var_warnings(profile, info))
    for key in protected_override:
        assert key in warnings, key
    assert "MY_CUSTOM_FLAG" not in warnings


# -- fingerprint + cleanup --------------------------------------------------------
def test_build_fingerprint_changes_with_generator_compiler_vars_and_redacts(tmp_path):
    info = _windows_info(tmp_path)
    profile = {"id": "pf1", "backend": "cpu", "arch": "", "native": True}
    vars1 = {"CMAKE_BUILD_TYPE": "Release", "CMAKE_CXX_COMPILER": "C:/a/cl.exe", "MY_FLAG": "ON"}
    fp1 = builder.build_fingerprint(profile, info, "Ninja", vars1, "repo")
    assert (
        fp1["fingerprint"]
        == builder.build_fingerprint(profile, info, "Ninja", dict(vars1), "repo")["fingerprint"]
    )
    fp_gen = builder.build_fingerprint(profile, info, "Visual Studio 17 2022", vars1, "repo")
    assert fp_gen["fingerprint"] != fp1["fingerprint"]
    vars2 = dict(vars1)
    vars2["CMAKE_CXX_COMPILER"] = "C:/b/cl.exe"
    assert (
        builder.build_fingerprint(profile, info, "Ninja", vars2, "repo")["fingerprint"] != fp1["fingerprint"]
    )
    vars3 = dict(vars1)
    vars3["MY_FLAG"] = "OFF"
    assert (
        builder.build_fingerprint(profile, info, "Ninja", vars3, "repo")["fingerprint"] != fp1["fingerprint"]
    )
    changes = "\n".join(builder._fingerprint_changes(fp1, fp_gen))
    assert "generator" in changes

    fp_secret = builder.build_fingerprint(
        profile, info, "Ninja", {"MY_API_TOKEN": "super-secret-token"}, "repo"
    )
    dumped = json.dumps(fp_secret)
    assert "super-secret-token" not in dumped
    assert fp_secret["variables"]["MY_API_TOKEN"].startswith("sha256:")


def test_clear_build_artifacts_removes_known_outputs_only(tmp_path):
    build = tmp_path / "build-panel-cpu"
    (build / "CMakeFiles").mkdir(parents=True)
    (build / "CMakeFiles" / "x.txt").write_text("x", encoding="utf-8")
    (build / "bin" / "Release").mkdir(parents=True)
    (build / "bin" / "Release" / "llama-server.exe").write_text("x", encoding="utf-8")
    (build / "lib").mkdir()
    (build / "lib" / "x.lib").write_text("x", encoding="utf-8")
    (build / "x64").mkdir()
    (build / ".ninja_deps").write_text("x", encoding="utf-8")
    (build / ".ninja_log").write_text("x", encoding="utf-8")
    (build / "build.ninja").write_text("x", encoding="utf-8")
    (build / "rules.ninja").write_text("x", encoding="utf-8")
    (build / "CMakeCache.txt").write_text("CMAKE_GENERATOR:INTERNAL=Ninja\n", encoding="utf-8")
    (build / "llama.cpp.sln").write_text("x", encoding="utf-8")
    (build / "llama.vcxproj").write_text("x", encoding="utf-8")
    (build / "llama.vcxproj.filters").write_text("x", encoding="utf-8")
    (build / "ggml.dir").mkdir()
    (build / "compile_commands.json").write_text("x", encoding="utf-8")
    (build / builder.BUILD_FINGERPRINT_FILE).write_text("{}", encoding="utf-8")
    keep = build / "notes.txt"
    keep.write_text("keep", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("keep", encoding="utf-8")

    errors = builder.clear_build_artifacts(build)
    assert errors == []
    assert keep.is_file()
    assert outside.is_file()
    for name in (
        "CMakeFiles",
        "bin",
        "lib",
        "x64",
        ".ninja_deps",
        ".ninja_log",
        "build.ninja",
        "rules.ninja",
        "CMakeCache.txt",
        "llama.cpp.sln",
        "llama.vcxproj",
        "llama.vcxproj.filters",
        "ggml.dir",
        "compile_commands.json",
        builder.BUILD_FINGERPRINT_FILE,
    ):
        assert not (build / name).exists(), name


def test_clear_build_artifacts_refuses_source_tree(tmp_path):
    repo = tmp_path / "repo"
    (repo / "bin").mkdir(parents=True)
    (repo / "bin" / "llama-server").write_text("x", encoding="utf-8")
    (repo / "CMakeLists.txt").write_text("project(x)\n", encoding="utf-8")
    errors = builder.clear_build_artifacts(repo)
    assert errors and "源码" in errors[0]
    assert (repo / "bin" / "llama-server").is_file()


def test_clear_build_artifacts_reports_removal_failure(tmp_path, monkeypatch):
    build = tmp_path / "build"
    (build / "CMakeFiles").mkdir(parents=True)
    (build / "CMakeCache.txt").write_text("x", encoding="utf-8")
    real_rmtree = builder.shutil.rmtree

    def fake_rmtree(path, *args, **kwargs):
        if Path(path).name == "CMakeFiles":
            raise PermissionError("locked")
        return real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(builder.shutil, "rmtree", fake_rmtree)
    errors = builder.clear_build_artifacts(build)
    assert errors and any("CMakeFiles" in error for error in errors)
    assert (build / "CMakeFiles").exists()
    assert builder._clear_generator_cache(build) is False


# -- artifact selection + atomic install ------------------------------------------
def test_copy_install_filters_and_replaces_existing(tmp_path):
    build = tmp_path / "build"
    bin_dir = build / "bin"
    bin_dir.mkdir(parents=True)
    for name in (
        "llama-server.exe",
        "ggml.dll",
        "test-unit.exe",
        "foo.a",
        "foo.o",
        "foo.d",
        "foo.lib",
        "foo.pdb",
        "foo.exp",
    ):
        (bin_dir / name).write_text(name, encoding="utf-8")
    (bin_dir / "sub").mkdir()
    (bin_dir / "sub" / "readme.txt").write_text("x", encoding="utf-8")

    dest = tmp_path / "installs" / "cpu-old"
    dest.mkdir(parents=True)
    (dest / "old.txt").write_text("old", encoding="utf-8")

    count = builder._copy_install(build, dest)
    assert count == 2
    assert sorted(p.name for p in dest.iterdir()) == ["ggml.dll", "llama-server.exe"]
    leftovers = [p.name for p in dest.parent.iterdir() if p.name.startswith(".cpu-old.")]
    assert leftovers == []


def test_copy_install_failure_during_copy_preserves_old_install(tmp_path, monkeypatch):
    build = tmp_path / "build"
    bin_dir = build / "bin"
    bin_dir.mkdir(parents=True)
    (bin_dir / "llama-server.exe").write_text("new", encoding="utf-8")
    (bin_dir / "ggml.dll").write_text("new", encoding="utf-8")

    dest = tmp_path / "installs" / "old-install"
    dest.mkdir(parents=True)
    (dest / "old.txt").write_text("old", encoding="utf-8")

    def failing_copy2(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(builder.shutil, "copy2", failing_copy2)
    with pytest.raises(builder.BuildError):
        builder._copy_install(build, dest)
    assert (dest / "old.txt").read_text(encoding="utf-8") == "old"
    assert not (dest / "llama-server.exe").exists()
    leftovers = [p.name for p in dest.parent.iterdir() if p.name.startswith(".old-install.")]
    assert leftovers == []


def test_copy_install_failure_during_swap_restores_old_install(tmp_path, monkeypatch):
    build = tmp_path / "build"
    bin_dir = build / "bin"
    bin_dir.mkdir(parents=True)
    (bin_dir / "llama-server.exe").write_text("new", encoding="utf-8")

    dest = tmp_path / "installs" / "old-install"
    dest.mkdir(parents=True)
    (dest / "old.txt").write_text("old", encoding="utf-8")

    real_replace = builder.os.replace
    calls = {"count": 0}

    def failing_replace(src, dst):
        calls["count"] += 1
        if calls["count"] == 2:
            raise PermissionError("file in use")
        return real_replace(src, dst)

    monkeypatch.setattr(builder.os, "replace", failing_replace)
    with pytest.raises(builder.BuildError) as excinfo:
        builder._copy_install(build, dest)
    assert "占用" in str(excinfo.value) or "权限" in str(excinfo.value)
    assert (dest / "old.txt").read_text(encoding="utf-8") == "old"
    assert not (dest / "llama-server.exe").exists()
    leftovers = [p.name for p in dest.parent.iterdir() if p.name.startswith(".old-install.")]
    assert leftovers == []


def test_copy_install_requires_real_binary_in_source(tmp_path):
    build = tmp_path / "build"
    bin_dir = build / "bin"
    bin_dir.mkdir(parents=True)
    (bin_dir / "ggml.dll").write_text("dll", encoding="utf-8")
    dest = tmp_path / "installs" / "target"
    dest.mkdir(parents=True)
    (dest / "old.txt").write_text("old", encoding="utf-8")
    with pytest.raises(builder.BuildError):
        builder._copy_install(build, dest)
    assert (dest / "old.txt").is_file()


# -- build snapshot ---------------------------------------------------------------
def test_build_snapshot_records_tools_and_redacts_secrets(tmp_path):
    info = _windows_info(tmp_path)
    env = {
        "VSLANG": "1033",
        "CL": "/utf-8",
        "HTTPS_PROXY": "http://" + _FAKE_CRED + "@proxy:8080",
        "MY_API_TOKEN": _FAKE_TOKEN,
        "PATH": os.pathsep.join(
            [
                "/tools/cmake/bin",
                "/usr/bin",
                "/Users/me/AppData/Local/Microsoft/WindowsApps",
            ]
        ),
    }
    variables = {
        "CMAKE_BUILD_TYPE": "Release",
        "MY_SECRET": _FAKE_SECRET_VALUE,
        "CUSTOM_VAR": "1",
    }
    profile = {
        "id": "pf1",
        "name": "CPU",
        "backend": "cpu",
        "arch": "",
        "native": False,
        "jobs": 4,
    }
    snapshot = builder.build_snapshot(
        profile,
        info,
        "Ninja",
        variables,
        env,
        commit="abc123def",
        build_id="bld_1",
        repo_path="C:/repo",
    )
    dumped = json.dumps(snapshot, ensure_ascii=False)
    assert _FAKE_SECRET_VALUE not in dumped
    assert _FAKE_CRED not in dumped
    assert _FAKE_TOKEN not in dumped
    assert snapshot["variables"]["MY_SECRET"] == "***"
    assert snapshot["variables"]["CUSTOM_VAR"] == "1"
    assert snapshot["env"]["HTTPS_PROXY"] == "http://***@proxy:8080"
    assert "MY_API_TOKEN" not in snapshot["env"]
    assert snapshot["env"]["PATH_entries"] == 3
    assert snapshot["env"]["store_aliases_at_end"] is True
    assert snapshot["generator"] == "Ninja"
    assert snapshot["build_id"] == "bld_1"
    assert snapshot["commit"] == "abc123def"
    assert snapshot["profile"]["id"] == "pf1"
    assert snapshot["tools"]["cmake"]["path"].endswith("cmake.exe")
    lines = "\n".join(builder._format_snapshot_lines(snapshot))
    assert "Ninja" in lines and _FAKE_TOKEN not in lines and _FAKE_SECRET_VALUE not in lines


# -- build() integration ----------------------------------------------------------
def _setup_build(monkeypatch, tmp_path, *, profile_overrides=None, mutate_commit=False):
    info = _windows_info(tmp_path)
    repo_dir = tmp_path / "llama.cpp"
    repo_dir.mkdir(exist_ok=True)
    repo = {"id": "rp1", "path": str(repo_dir)}
    profile = {
        "id": "pf_test",
        "name": "CPU Test",
        "repo_id": "rp1",
        "backend": "cpu",
        "arch": "",
        "build_dir": str(tmp_path / "build-panel-cpu"),
        "generator": "Visual Studio 17 2022",
        "jobs": 2,
        "native": False,
        "cmake_vars": {"MY_FLAG": "ON"},
        "env": {
            "LLAMA_TEST_FLAG": "1",
            "CL": "/evil",
            "MY_API_TOKEN": _FAKE_TOKEN,
        },
        "last_build": None,
    }
    if profile_overrides:
        profile.update(profile_overrides)
    installs_root = tmp_path / "installs"
    installs_root.mkdir(exist_ok=True)

    state = {"commit": "abcdef1234567890", "events": []}
    monkeypatch.setattr(builder, "preflight", lambda p, r, i: [{"level": "info", "text": "预检通过"}])
    monkeypatch.setattr(builder.config, "installs_dir", lambda: installs_root)
    monkeypatch.setattr(builder, "_windows_sdk_bin_dirs", lambda: [])
    for name in ("VSLANG", "CL"):
        monkeypatch.delenv(name, raising=False)

    def fake_git(path, args, timeout=20):
        state["events"].append(f"git:{args[0] if args else ''}")
        if args and args[0] == "rev-parse":
            return 0, state["commit"] + "\n"
        return 0, "Test commit\n"

    monkeypatch.setattr(builder.gitrepo, "run", fake_git)

    calls: list[dict] = []

    def fake_run_command(job, cmd, cwd=None, env=None, on_line=None):
        entry = {"cmd": list(cmd), "env": dict(env or {})}
        calls.append(entry)
        if "--build" in cmd:
            state["events"].append("build")
            return 0
        state["events"].append("configure")
        build_dir = Path(cmd[cmd.index("-B") + 1])
        bin_dir = build_dir / "bin"
        bin_dir.mkdir(parents=True, exist_ok=True)
        (bin_dir / "llama-server.exe").write_text("bin", encoding="utf-8")
        (bin_dir / "ggml.dll").write_text("dll", encoding="utf-8")
        if mutate_commit:
            state["commit"] = "bbbbbbbbbbbbbbbb"
        return 0

    monkeypatch.setattr(builder, "run_command", fake_run_command)

    def fake_probe(dest, runtime_env=None, expected_backend=None, **_kwargs):
        state["events"].append("probe")
        return {
            "ok": True,
            "bindir": str(dest),
            "version_line": "version: test",
            "devices": [],
            "backend": expected_backend or "cpu",
            "detected_backend": expected_backend or "cpu",
        }

    monkeypatch.setattr(builder.installs, "probe", fake_probe)
    cfg = builder.config.Config(tmp_path / "config.json")
    job = builder.Job("build", "test build", log_path=False)
    return {
        "info": info,
        "repo": repo,
        "profile": profile,
        "cfg": cfg,
        "job": job,
        "calls": calls,
        "state": state,
        "installs_root": installs_root,
        "dest": installs_root / f"cpu-test-{state['commit'][:7]}",
    }


def test_build_writes_fingerprint_snapshot_and_manifest(tmp_path, monkeypatch):
    ctx = _setup_build(monkeypatch, tmp_path, mutate_commit=True)
    profile = ctx["profile"]
    build_dir = Path(profile["build_dir"])
    # Stale build tree without fingerprint -> must be cleaned before configuring.
    (build_dir / "CMakeFiles").mkdir(parents=True)
    (build_dir / "CMakeFiles" / "stale.txt").write_text("x", encoding="utf-8")
    (build_dir / "CMakeCache.txt").write_text("CMAKE_GENERATOR:INTERNAL=Ninja\n", encoding="utf-8")
    (build_dir / "bin" / "Release").mkdir(parents=True)
    (build_dir / "bin" / "Release" / "llama-server.exe").write_text("old", encoding="utf-8")
    (build_dir / "bin" / "stale.dll").write_text("old", encoding="utf-8")

    builder.build(ctx["job"], ctx["cfg"], profile, ctx["repo"], ctx["info"])

    # Commit was read before configure (state changed during fake configure).
    assert ctx["state"]["events"][:2] == ["git:rev-parse", "git:log"]
    assert ctx["state"]["events"].index("git:log") < ctx["state"]["events"].index("configure")

    log_text = "\n".join(ctx["job"].log)
    assert "清理旧构建缓存" in log_text
    assert _FAKE_TOKEN not in log_text
    assert "MY_API_TOKEN" not in log_text
    assert "生成器：Visual Studio 17 2022" in log_text

    configure_cmd = ctx["calls"][0]["cmd"]
    configure_env = ctx["calls"][0]["env"]
    assert configure_cmd[:4] == [
        ctx["info"]["tools"]["cmake"]["path"],
        "-S",
        ctx["repo"]["path"],
        "-B",
    ]
    assert "-G" in configure_cmd and "Visual Studio 17 2022" in configure_cmd
    assert "-DMY_FLAG=ON" in configure_cmd
    assert configure_env["VSLANG"] == "1033"
    assert configure_env["LLAMA_TEST_FLAG"] == "1"
    assert configure_env["CL"] == "/utf-8"
    assert configure_env["PATH"].split(os.pathsep)[0] == str(tmp_path / "tools" / "cmake" / "bin")

    fingerprint = json.loads((build_dir / builder.BUILD_FINGERPRINT_FILE).read_text(encoding="utf-8"))
    assert fingerprint["generator"] == "Visual Studio 17 2022"
    assert fingerprint["variables"]["MY_FLAG"] == "ON"
    assert not (build_dir / "bin" / "Release").exists()
    assert not (build_dir / "bin" / "stale.dll").exists()
    assert not (build_dir / "CMakeFiles" / "stale.txt").exists()

    # Old commit (captured before configure) was used to label the artifact.
    dest = ctx["installs_root"] / "cpu-test-abcdef1"
    assert dest.is_dir()
    meta = json.loads((dest / "install.json").read_text(encoding="utf-8"))
    assert meta["commit"] == "abcdef1234567890"
    assert meta["build_id"].startswith("bld_")
    assert meta["generator"] == "Visual Studio 17 2022"
    assert meta["launcher"] == {"kind": "", "path": "", "script": ""}
    snapshot = meta["build_snapshot"]
    assert snapshot["build_id"] == meta["build_id"]
    assert snapshot["commit"] == "abcdef1234567890"
    assert snapshot["generator"] == "Visual Studio 17 2022"
    assert snapshot["profile"]["id"] == "pf_test"
    assert snapshot["tools"]["cmake"]["path"] == ctx["info"]["tools"]["cmake"]["path"]
    assert snapshot["env"]["VSLANG"] == "1033"
    manifest_text = json.dumps(meta, ensure_ascii=False)
    assert _FAKE_TOKEN not in manifest_text
    assert "MY_API_TOKEN" not in manifest_text
    assert (dest / "llama-server.exe").is_file()
    assert (dest / "ggml.dll").is_file()
    assert ctx["job"].result.get("install_id")


def test_build_skips_cleanup_when_fingerprint_matches_and_cleans_on_change(tmp_path, monkeypatch):
    ctx = _setup_build(monkeypatch, tmp_path)
    profile = ctx["profile"]
    build_dir = Path(profile["build_dir"])
    builder.build(ctx["job"], ctx["cfg"], profile, ctx["repo"], ctx["info"])

    # Add incremental markers; an unchanged second build must not wipe them.
    (build_dir / "CMakeFiles").mkdir(parents=True, exist_ok=True)
    (build_dir / "CMakeFiles" / "keep.txt").write_text("keep", encoding="utf-8")
    (build_dir / "bin" / "keep-incremental.dll").write_text("keep", encoding="utf-8")
    job2 = builder.Job("build", "second build", log_path=False)
    builder.build(job2, ctx["cfg"], profile, ctx["repo"], ctx["info"])
    log2 = "\n".join(job2.log)
    assert "清理旧构建缓存" not in log2
    assert (build_dir / "CMakeFiles" / "keep.txt").is_file()
    assert (build_dir / "bin" / "keep-incremental.dll").is_file()

    # Variables change -> fingerprint differs -> full cleanup before rebuild.
    profile["cmake_vars"] = {"MY_FLAG": "OFF"}
    job3 = builder.Job("build", "third build", log_path=False)
    builder.build(job3, ctx["cfg"], profile, ctx["repo"], ctx["info"])
    log3 = "\n".join(job3.log)
    assert "构建配置/工具链指纹已变化" in log3
    assert "MY_FLAG" in log3
    assert not (build_dir / "CMakeFiles" / "keep.txt").exists()
    assert not (build_dir / "bin" / "keep-incremental.dll").exists()

    # Cache inconsistent with the current generator (same fingerprint) also triggers cleanup.
    (build_dir / "CMakeCache.txt").write_text("CMAKE_GENERATOR:INTERNAL=Ninja\n", encoding="utf-8")
    (build_dir / "bin" / "keep-incremental2.dll").write_text("keep", encoding="utf-8")
    job4 = builder.Job("build", "fourth build", log_path=False)
    builder.build(job4, ctx["cfg"], profile, ctx["repo"], ctx["info"])
    log4 = "\n".join(job4.log)
    assert "清理旧构建缓存" in log4 and "Ninja" in log4
    assert not (build_dir / "bin" / "keep-incremental2.dll").exists()


def test_build_fails_clearly_when_cache_cleanup_fails(tmp_path, monkeypatch):
    ctx = _setup_build(monkeypatch, tmp_path)
    build_dir = Path(ctx["profile"]["build_dir"])
    (build_dir / "CMakeFiles").mkdir(parents=True)
    (build_dir / "CMakeCache.txt").write_text("CMAKE_GENERATOR:INTERNAL=Ninja\n", encoding="utf-8")
    monkeypatch.setattr(builder, "clear_build_artifacts", lambda path: ["locked by test"])
    with pytest.raises(builder.BuildError, match="清理旧构建缓存失败"):
        builder.build(ctx["job"], ctx["cfg"], ctx["profile"], ctx["repo"], ctx["info"])
    log_text = "\n".join(ctx["job"].log)
    assert "清理失败" in log_text and "locked by test" in log_text
    assert ctx["calls"] == []


def test_build_cleans_up_dest_when_manifest_write_fails(tmp_path, monkeypatch):
    ctx = _setup_build(monkeypatch, tmp_path)

    def fail_manifest(path, data):
        raise OSError("disk full")

    monkeypatch.setattr(builder.installs, "write_manifest", fail_manifest)
    with pytest.raises(builder.BuildError, match="manifest"):
        builder.build(ctx["job"], ctx["cfg"], ctx["profile"], ctx["repo"], ctx["info"])
    dest = ctx["installs_root"] / "cpu-test-abcdef1"
    assert not dest.exists()
    assert "disk full" in "\n".join(ctx["job"].log)
