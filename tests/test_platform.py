from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from llama_panel.platform import base
from llama_panel.platform.darwin import DarwinPlatform
from llama_panel.platform.linux import LinuxPlatform
from llama_panel.platform.windows import WindowsPlatform


@pytest.fixture
def clean_dir_env(monkeypatch):
    for name in ("CONFIG", "DATA", "STATE", "CACHE"):
        monkeypatch.delenv(f"LLAMA_PANEL_{name}_DIR", raising=False)
    for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"):
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def _set_home(monkeypatch, path):
    # Path.home() reads HOME on POSIX and USERPROFILE on Windows.
    monkeypatch.setenv("HOME", str(path))
    monkeypatch.setenv("USERPROFILE", str(path))


def test_linux_xdg_paths(clean_dir_env, tmp_path):
    _set_home(clean_dir_env, tmp_path)
    platform = LinuxPlatform()
    assert platform.config_dir() == tmp_path / ".config" / "llama-panel"
    assert platform.data_dir() == tmp_path / ".local" / "share" / "llama-panel"
    assert platform.state_dir() == tmp_path / ".local" / "state" / "llama-panel"
    assert platform.cache_dir() == tmp_path / ".cache" / "llama-panel"
    clean_dir_env.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    assert platform.config_dir() == tmp_path / "xdg" / "llama-panel"


def test_linux_dir_override_wins(clean_dir_env, tmp_path):
    clean_dir_env.setenv("LLAMA_PANEL_CONFIG_DIR", str(tmp_path / "custom"))
    assert LinuxPlatform().config_dir() == tmp_path / "custom"


def test_darwin_paths(clean_dir_env, tmp_path):
    _set_home(clean_dir_env, tmp_path)
    platform = DarwinPlatform()
    assert platform.config_dir() == tmp_path / "Library" / "Application Support" / "llama-panel"
    assert platform.cache_dir() == tmp_path / "Library" / "Caches" / "llama-panel"
    assert platform.lib_env_var() == "DYLD_LIBRARY_PATH"
    assert platform.exe_suffix() == ""


def test_windows_paths(clean_dir_env, tmp_path):
    clean_dir_env.setenv("APPDATA", str(tmp_path / "roaming"))
    clean_dir_env.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    platform = WindowsPlatform()
    assert platform.config_dir() == tmp_path / "roaming" / "llama-panel"
    assert platform.data_dir() == tmp_path / "local" / "llama-panel"
    assert platform.state_dir() == tmp_path / "local" / "llama-panel" / "state"
    assert platform.exe_suffix() == ".exe"
    assert platform.lib_env_var() == "PATH"


def test_prepend_lib_path_uses_platform_var(tmp_path):
    env = {}
    LinuxPlatform().prepend_lib_path(env, tmp_path / "bin")
    assert env["LD_LIBRARY_PATH"] == str(tmp_path / "bin")
    WindowsPlatform().prepend_lib_path(env, tmp_path / "bin")
    assert env["PATH"] == str(tmp_path / "bin")
    LinuxPlatform().prepend_lib_path(env, tmp_path / "other")
    assert env["LD_LIBRARY_PATH"] == f"{tmp_path / 'other'}{os.pathsep}{tmp_path / 'bin'}"


def test_windows_refresh_path_includes_managed_tools_and_registry_dirs(clean_dir_env, tmp_path, monkeypatch):
    _set_home(monkeypatch, tmp_path)
    clean_dir_env.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    managed_bin = tmp_path / "local" / "llama-panel" / "tools" / "cmake" / "bin"
    managed_bin.mkdir(parents=True)
    extra_dir = tmp_path / "extra-bin"
    extra_dir.mkdir()
    clean_dir_env.setenv("PATH", str(extra_dir))
    platform = WindowsPlatform()
    platform._refresh_environment_path()
    parts = os.environ["PATH"].split(os.pathsep)
    assert str(managed_bin) in parts
    assert str(extra_dir) in parts


def test_windows_path_refresh_ignores_untrusted_mount_points(clean_dir_env, tmp_path, monkeypatch):
    _set_home(monkeypatch, tmp_path)
    clean_dir_env.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    # Isolate detection from tools installed on the host (CUDA Toolkit, registry PATH, etc.).
    clean_dir_env.setenv("ProgramFiles", str(tmp_path / "pf"))
    clean_dir_env.setenv("ProgramFiles(x86)", str(tmp_path / "pf86"))
    for name in list(os.environ):
        if name in ("CUDA_PATH", "CUDA_HOME") or name.startswith("CUDA_PATH_V"):
            monkeypatch.delenv(name, raising=False)
    untrusted = str(tmp_path / "nvm" / ".nodejs")
    clean_dir_env.setenv("PATH", os.pathsep.join([untrusted, str(tmp_path)]))
    real_isdir = os.path.isdir

    def fake_isdir(path):
        if "nvm" in str(path):
            raise OSError(22, "WinError 448: untrusted mount point", str(path))
        return real_isdir(path)

    monkeypatch.setattr(base.os.path, "isdir", fake_isdir)
    platform = WindowsPlatform()
    monkeypatch.setattr(platform, "_registry_path_entries", lambda: [])
    assert base.is_dir_safe(untrusted) is False
    assert base.is_file_safe(untrusted) is False
    platform._prepend_env_path([untrusted])
    platform._refresh_environment_path()
    parts = os.environ["PATH"].split(os.pathsep)
    assert untrusted in parts  # existing PATH entries are preserved, not stat'ed
    monkeypatch.setattr(platform, "nvidia_gpus", lambda: [])
    assert platform.cuda()["installed"] is False
    tools = platform.tools()
    assert "msvc" in tools and "vswhere" in tools


def test_windows_probe_msvc_finds_cl(monkeypatch, tmp_path):
    install = tmp_path / "VS"
    cl = install / "VC" / "Tools" / "MSVC" / "14.44.35207" / "bin" / "Hostx64" / "x64" / "cl.exe"
    cl.parent.mkdir(parents=True)
    cl.write_text("", encoding="utf-8")

    def fake_run(cmd, timeout=10, env=None):
        if cmd[0] == "vswhere.exe":
            return 0, str(install)
        return 1, "not executable"

    monkeypatch.setattr("llama_panel.platform.windows.run", fake_run)
    info = WindowsPlatform()._probe_msvc("vswhere.exe")
    assert info["path"] == str(cl)
    assert info["version"] == "14.44.35207"
    assert info["install_path"] == str(install)
    # A cl.exe that cannot run (or has no headers) must not be reported as usable.
    assert info["ok"] is False
    assert "cl.exe" in info["error"]


def test_windows_probe_msvc_verifies_cl_and_headers(monkeypatch, tmp_path):
    install = tmp_path / "VS"
    toolset = install / "VC" / "Tools" / "MSVC" / "14.51.36231"
    cl = toolset / "bin" / "Hostx64" / "x64" / "cl.exe"
    cl.parent.mkdir(parents=True)
    cl.write_text("", encoding="utf-8")
    (toolset / "include").mkdir(parents=True)
    (toolset / "include" / "vcruntime.h").write_text("", encoding="utf-8")

    def fake_run(cmd, timeout=10, env=None):
        if cmd[0] != "vswhere.exe":
            return 0, "Microsoft (R) C/C++ Optimizing Compiler Version 19.51.36252 for x64\n"
        if "installationVersion" in cmd:
            return 0, "18.8.12021.73\n"
        return 0, str(install)

    monkeypatch.setattr("llama_panel.platform.windows.run", fake_run)
    info = WindowsPlatform()._probe_msvc("vswhere.exe")
    assert info["ok"] is True
    assert info["version"] == "19.51.36252"
    assert info["generator"] == "Visual Studio 18 2026"

    (toolset / "include" / "vcruntime.h").unlink()
    broken = WindowsPlatform()._probe_msvc("vswhere.exe")
    assert broken["ok"] is False
    assert "vcruntime.h" in broken["error"]


def test_windows_probe_msvc_maps_visual_studio_versions_to_generators(monkeypatch, tmp_path):
    install = tmp_path / "VS"
    cl = install / "VC" / "Tools" / "MSVC" / "14.51.36231" / "bin" / "Hostx64" / "x64" / "cl.exe"
    cl.parent.mkdir(parents=True)
    cl.write_text("", encoding="utf-8")

    def fake_run(cmd, timeout=10, env=None):
        if cmd[0] != "vswhere.exe":
            return 1, ""
        if "installationVersion" in cmd:
            return 0, "18.8.12021.73\n17.14.37411.7\n"
        return 0, str(install)

    monkeypatch.setattr("llama_panel.platform.windows.run", fake_run)
    info = WindowsPlatform()._probe_msvc("vswhere.exe")
    assert info["generator"] == "Visual Studio 18 2026"
    assert info["generators"] == ["Visual Studio 18 2026", "Visual Studio 17 2022"]


def test_windows_cuda_sets_versioned_path_for_msbuild(monkeypatch, tmp_path):
    root = tmp_path / "v13.5"
    nvcc = root / "bin" / "nvcc.exe"
    nvcc.parent.mkdir(parents=True)
    nvcc.write_text("", encoding="utf-8")
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "pf"))
    monkeypatch.setenv("CUDA_PATH", str(root))
    for name in list(os.environ):
        if name.startswith("CUDA_PATH_V"):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(
        "llama_panel.platform.windows.shutil.which", lambda name: str(nvcc) if name == "nvcc" else None
    )
    monkeypatch.setattr("llama_panel.platform.windows.run", lambda *a, **k: (0, "release 13.5, V13.5.79"))
    platform = WindowsPlatform()
    monkeypatch.setattr(platform, "nvidia_gpus", lambda: [])
    monkeypatch.setattr(platform, "_refresh_environment_path", lambda: None)
    info = platform.cuda()
    assert info["installed"] is True
    assert info["version"] == "13.5"
    assert os.environ["CUDA_PATH_V13_5"] == str(root)


def test_visual_studio_generators_ignores_unknown_versions():
    from llama_panel.platform.windows import visual_studio_generators

    assert visual_studio_generators(["17.14.2", "18.8.1", "14.0", "", "garbage"]) == [
        "Visual Studio 18 2026",
        "Visual Studio 17 2022",
    ]
    assert visual_studio_generators([]) == []


def test_darwin_without_xcode_ignores_usr_bin_shims(monkeypatch, tmp_path, clean_dir_env):
    _set_home(monkeypatch, tmp_path)
    monkeypatch.setattr("llama_panel.platform.darwin.run", lambda *a, **k: (1, ""))

    def fake_which(name):
        return "/usr/bin/git" if name == "git" else None

    monkeypatch.setattr("shutil.which", fake_which)
    platform = DarwinPlatform()
    tools = platform.tools()
    assert tools["xcode"]["path"] == ""
    assert tools["git"]["path"] == ""


def test_linux_rocm_probe_discovers_rocm_path_and_parses_hipconfig(monkeypatch, tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("hipcc", "hipconfig"):
        (bin_dir / name).write_text("", encoding="utf-8")
    clang = tmp_path / "lib" / "llvm" / "bin" / "clang++"
    clang.parent.mkdir(parents=True)
    clang.write_text("", encoding="utf-8")
    (tmp_path / ".info").mkdir()
    (tmp_path / ".info" / "version").write_text("6.3.4-76\n", encoding="utf-8")

    def fake_run(cmd, timeout=10, env=None):
        name = Path(cmd[0]).name
        if name == "hipcc":
            return 0, "HIP version: 6.3.42134"
        if name == "hipconfig" and cmd[1] == "-R":
            return 0, str(tmp_path)
        if name == "hipconfig" and cmd[1] == "-l":
            return 0, str(tmp_path / "lib")
        return 1, ""

    monkeypatch.setattr(base, "run", fake_run)
    monkeypatch.setattr(base.shutil, "which", lambda name: None)
    monkeypatch.setenv("ROCM_PATH", str(tmp_path))
    for name in ("HIP_PATH", "HIP_DIR", "HIP_CLANG_PATH"):
        monkeypatch.delenv(name, raising=False)
    info = LinuxPlatform().rocm()
    assert info["installed"] is True
    assert info["detected"] is True
    assert info["version"] == "6.3.4"
    assert info["path"] == str(tmp_path)
    assert info["hipcc"] == str(bin_dir / "hipcc")
    assert info["clang"] == str(clang)
    assert info["error"] == ""


def _make_windows_hip_sdk(
    tmp_path: Path, version: str = "5.7", files=("hipcc.exe", "hipconfig.exe", "clang++.exe")
):
    pf = tmp_path / "Program Files"
    sdk = pf / "AMD" / "ROCm" / version
    bin_dir = sdk / "bin"
    bin_dir.mkdir(parents=True)
    for name in files:
        (bin_dir / name).write_text("", encoding="utf-8")
    return pf, sdk, bin_dir


def test_windows_rocm_detects_hip_sdk_57_under_program_files(monkeypatch, tmp_path):
    pf, sdk, bin_dir = _make_windows_hip_sdk(tmp_path)
    monkeypatch.setenv("ProgramFiles", str(pf))
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path / "pf86"))
    for name in ("HIP_PATH", "HIP_DIR", "ROCM_PATH", "HIP_CLANG_PATH"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(base.shutil, "which", lambda name: None)

    def fake_run(cmd, timeout=10, env=None):
        name = Path(cmd[0]).name.lower()
        if name.startswith("hipcc"):
            return 0, "AMD clang version 17.0.0\nHIP version: 5.7.22880-1234\n"
        if name.startswith("hipconfig") and cmd[1] == "-R":
            return 0, str(sdk)
        if name.startswith("hipconfig") and cmd[1] == "-l":
            return 0, str(sdk / "lib")
        return 1, ""

    monkeypatch.setattr(base, "run", fake_run)
    info = WindowsPlatform().rocm()
    assert info["installed"] is True
    assert info["detected"] is True
    assert info["path"] == str(sdk)
    assert info["hipcc"] == str(bin_dir / "hipcc.exe")
    assert info["clang"] == str(bin_dir / "clang++.exe")
    assert info["version"] == "5.7.22880-1234"
    assert info["error"] == ""
    assert os.environ["HIP_PATH"] == str(sdk)


def _isolate_rocm_env(monkeypatch, tmp_path, pf):
    monkeypatch.setenv("ProgramFiles", str(pf))
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path / "pf86"))
    monkeypatch.setenv("SystemDrive", str(tmp_path / "sysdrive"))
    monkeypatch.delenv("LLAMA_PANEL_MSSTL_DIR", raising=False)
    for name in ("HIP_PATH", "HIP_DIR", "ROCM_PATH", "HIP_CLANG_PATH"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(base.shutil, "which", lambda name: None)


def _fake_windows_rocm_run(sdk):
    def fake_run(cmd, timeout=10, env=None):
        name = Path(cmd[0]).name.lower()
        if name.startswith("hipcc"):
            return 0, "AMD clang version 17.0.0\nHIP version: 5.7.22880-1234\n"
        if name.startswith("hipconfig") and cmd[1] == "-R":
            return 0, str(sdk)
        if name.startswith("hipconfig") and cmd[1] == "-l":
            return 0, str(sdk / "lib")
        return 1, ""

    return fake_run


def test_windows_rocm_parses_clang_version_and_finds_clang_c(monkeypatch, tmp_path):
    pf, sdk, bin_dir = _make_windows_hip_sdk(
        tmp_path,
        files=("hipcc.exe", "hipconfig.exe", "clang++.exe", "clang.exe"),
    )
    _isolate_rocm_env(monkeypatch, tmp_path, pf)
    monkeypatch.setattr(base, "run", _fake_windows_rocm_run(sdk))
    info = WindowsPlatform().rocm()
    assert info["installed"] is True
    assert info["clang_version"] == "17.0.0"
    assert info["clang_major"] == 17
    assert info["clang_c"] == str(bin_dir / "clang.exe")
    assert info["compat_stl"] == ""


def test_windows_rocm_detects_gfx803_rocblas_kernels(monkeypatch, tmp_path):
    pf, sdk, _bin_dir = _make_windows_hip_sdk(tmp_path)
    _isolate_rocm_env(monkeypatch, tmp_path, pf)
    monkeypatch.setattr(base, "run", _fake_windows_rocm_run(sdk))
    assert WindowsPlatform().rocm()["supports_gfx803"] is False
    library = sdk / "bin" / "rocblas" / "library"
    library.mkdir(parents=True)
    (library / "Kernels.so-000-gfx803.hsaco").write_text("", encoding="utf-8")
    assert WindowsPlatform().rocm()["supports_gfx803"] is True


def test_windows_rocm_compat_stl_accepts_compatible_env_dir(monkeypatch, tmp_path):
    pf, sdk, _bin_dir = _make_windows_hip_sdk(tmp_path)
    _isolate_rocm_env(monkeypatch, tmp_path, pf)
    mstl = tmp_path / "MSSTL-14.40"
    mstl.mkdir()
    (mstl / "yvals_core.h").write_text(
        "Unexpected compiler version, expected Clang 17.0.0 or newer.\n", encoding="utf-8"
    )
    monkeypatch.setenv("LLAMA_PANEL_MSSTL_DIR", str(mstl))
    monkeypatch.setattr(base, "run", _fake_windows_rocm_run(sdk))
    info = WindowsPlatform().rocm()
    assert info["clang_major"] == 17
    assert info["compat_stl"] == str(mstl)


def test_windows_rocm_compat_stl_rejects_newer_clang_requirement(monkeypatch, tmp_path):
    pf, sdk, _bin_dir = _make_windows_hip_sdk(tmp_path)
    _isolate_rocm_env(monkeypatch, tmp_path, pf)
    mstl = tmp_path / "MSSTL-15.0"
    mstl.mkdir()
    (mstl / "yvals_core.h").write_text(
        "Unexpected compiler version, expected Clang 20.0.0 or newer.\n", encoding="utf-8"
    )
    monkeypatch.setenv("LLAMA_PANEL_MSSTL_DIR", str(mstl))
    monkeypatch.setattr(base, "run", _fake_windows_rocm_run(sdk))
    info = WindowsPlatform().rocm()
    assert info["clang_major"] == 17
    assert info["compat_stl"] == ""


def test_windows_rocm_incomplete_sdk_without_clang_is_broken(monkeypatch, tmp_path):
    pf, sdk, bin_dir = _make_windows_hip_sdk(tmp_path, files=("hipcc.exe", "hipconfig.exe"))
    monkeypatch.setenv("ProgramFiles", str(pf))
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path / "pf86"))
    for name in ("HIP_PATH", "HIP_DIR", "ROCM_PATH", "HIP_CLANG_PATH"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(base.shutil, "which", lambda name: None)

    def fake_run(cmd, timeout=10, env=None):
        name = Path(cmd[0]).name.lower()
        if name.startswith("hipcc"):
            return 0, "HIP version: 5.7.22880\n"
        if name.startswith("hipconfig") and cmd[1] == "-R":
            return 0, str(sdk)
        if name.startswith("hipconfig") and cmd[1] == "-l":
            return 0, str(sdk / "lib")
        return 1, ""

    monkeypatch.setattr(base, "run", fake_run)
    info = WindowsPlatform().rocm()
    assert info["installed"] is False
    assert info["detected"] is True
    assert info["hipcc"] == str(bin_dir / "hipcc.exe")
    assert "clang++" in info["error"]


def test_windows_rocm_broken_hipcc_is_detected_but_not_installed(monkeypatch, tmp_path):
    pf, sdk, _bin_dir = _make_windows_hip_sdk(tmp_path)
    monkeypatch.setenv("ProgramFiles", str(pf))
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path / "pf86"))
    for name in ("HIP_PATH", "HIP_DIR", "ROCM_PATH", "HIP_CLANG_PATH"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(base.shutil, "which", lambda name: None)

    def fake_run(cmd, timeout=10, env=None):
        name = Path(cmd[0]).name.lower()
        if name.startswith("hipcc"):
            return 1, "hipcc fatal: cannot find clang"
        if name.startswith("hipconfig") and cmd[1] == "-R":
            return 0, str(sdk)
        return 1, ""

    monkeypatch.setattr(base, "run", fake_run)
    info = WindowsPlatform().rocm()
    assert info["installed"] is False
    assert info["detected"] is True
    assert "hipcc fatal" in info["error"]


def test_windows_rocm_without_install_is_not_detected(monkeypatch, tmp_path):
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "pf"))
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path / "pf86"))
    for name in ("HIP_PATH", "HIP_DIR", "ROCM_PATH", "HIP_CLANG_PATH"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(base.shutil, "which", lambda name: None)
    monkeypatch.setattr(base, "run", lambda *a, **k: (127, "command not found"))
    info = WindowsPlatform().rocm()
    assert info["installed"] is False
    assert info["detected"] is False
    assert info["error"] == ""


def test_windows_refresh_path_includes_rocm_bins(clean_dir_env, tmp_path, monkeypatch):
    _set_home(monkeypatch, tmp_path)
    clean_dir_env.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    pf, _sdk, rocm_bin = _make_windows_hip_sdk(tmp_path)
    clean_dir_env.setenv("ProgramFiles", str(pf))
    clean_dir_env.setenv("ProgramFiles(x86)", str(tmp_path / "pf86"))
    clean_dir_env.setenv("PATH", str(tmp_path))
    platform = WindowsPlatform()
    monkeypatch.setattr(platform, "_registry_path_entries", lambda: [])
    platform._refresh_environment_path()
    parts = os.environ["PATH"].split(os.pathsep)
    assert str(rocm_bin) in parts


def test_linux_amd_gfx_groups_agents(monkeypatch):
    rocminfo = """
Agent 1
  Name:           12th Gen Intel(R) Core(TM) i7-12700
  Marketing Name: 12th Gen Intel(R) Core(TM) i7-12700
  Device Type:    CPU
*******
Agent 2
  Name:           gfx906
  Marketing Name: AMD Radeon (TM) Pro VII
  Device Type:    GPU
*******
"""
    monkeypatch.setattr("llama_panel.platform.linux.run", lambda *a, **k: (0, rocminfo))
    gpus = LinuxPlatform()._amd_gfx()
    assert [(g["name"], g["arch"]) for g in gpus] == [("AMD Radeon (TM) Pro VII", "gfx906")]


def test_git_env_disables_prompts():
    env = LinuxPlatform().git_env()
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["LC_ALL"] == "C"


def test_unknown_platform_falls_back_to_xdg(clean_dir_env, tmp_path):
    _set_home(clean_dir_env, tmp_path)
    platform = base.Platform()
    assert platform.config_dir() == tmp_path / ".config" / "llama-panel"


def test_current_matches_running_os():
    from llama_panel.platform import current

    key = current().key
    if sys.platform.startswith("linux"):
        assert key == "linux"
    elif sys.platform == "darwin":
        assert key == "darwin"
    elif sys.platform == "win32":
        assert key == "windows"


def test_tools_probe_records_unusable_binary_as_not_ok(monkeypatch):
    def fake_which(name):
        if name == "git":
            return "/usr/bin/git"
        if name == "cmake":
            return "/usr/bin/cmake"
        return None

    def fake_run(cmd, timeout=10, env=None):
        if cmd[0] == "/usr/bin/git":
            return 1, "fatal: cannot execute"
        if cmd[0] == "/usr/bin/cmake":
            return 0, "cmake version 4.5.2"
        return 127, ""

    monkeypatch.setattr(base.shutil, "which", fake_which)
    monkeypatch.setattr(base, "run", fake_run)
    tools = base.Platform().tools()
    assert tools["git"]["path"] == "/usr/bin/git"
    assert tools["git"]["ok"] is False
    assert "cannot execute" in tools["git"]["error"]
    # cmake --version works but the Modules directory is missing -> incomplete install
    assert tools["cmake"]["ok"] is False
    assert "Modules" in tools["cmake"]["error"]


def test_tools_probe_accepts_cmake_with_modules(monkeypatch, tmp_path):
    exe_dir = tmp_path / "cmake" / "bin"
    exe_dir.mkdir(parents=True)
    exe = exe_dir / ("cmake.exe" if os.name == "nt" else "cmake")
    exe.write_text("", encoding="utf-8")
    modules = tmp_path / "cmake" / "share" / "cmake-4.5" / "Modules"
    modules.mkdir(parents=True)
    (modules / "CMakeDetermineSystem.cmake").write_text("", encoding="utf-8")
    monkeypatch.setattr(base.shutil, "which", lambda name: str(exe) if name == "cmake" else None)
    monkeypatch.setattr(base, "run", lambda cmd, timeout=10, env=None: (0, "cmake version 4.5.2"))
    tools = base.Platform().tools()
    assert tools["cmake"]["ok"] is True
    assert tools["cmake"]["version"] == "cmake version 4.5.2"
    assert tools["git"]["path"] == ""
    assert tools["git"]["ok"] is False


def test_windows_cuda_broken_nvcc_is_not_installed(monkeypatch, tmp_path):
    root = tmp_path / "v13.5"
    nvcc = root / "bin" / "nvcc.exe"
    nvcc.parent.mkdir(parents=True)
    nvcc.write_text("", encoding="utf-8")
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "pf"))
    monkeypatch.setenv("CUDA_PATH", str(root))
    for name in list(os.environ):
        if name.startswith("CUDA_PATH_V"):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(
        "llama_panel.platform.windows.shutil.which", lambda name: str(nvcc) if name == "nvcc" else None
    )
    monkeypatch.setattr("llama_panel.platform.windows.run", lambda *a, **k: (1, "nvcc fatal: broken install"))
    platform = WindowsPlatform()
    monkeypatch.setattr(platform, "nvidia_gpus", lambda: [])
    monkeypatch.setattr(platform, "_refresh_environment_path", lambda: None)
    info = platform.cuda()
    assert info["installed"] is False
    assert info["detected"] is True
    assert "nvcc fatal" in info["error"]


def test_windows_vulkan_broken_glslc_is_detected_but_unavailable(monkeypatch, tmp_path):
    sdk = tmp_path / "vulkansdk"
    (sdk / "Include" / "vulkan").mkdir(parents=True)
    (sdk / "Include" / "vulkan" / "vulkan.h").write_text("", encoding="utf-8")
    (sdk / "Bin").mkdir()
    (sdk / "Bin" / "glslc.exe").write_text("", encoding="utf-8")
    sysroot = tmp_path / "win"
    (sysroot / "System32").mkdir(parents=True)
    (sysroot / "System32" / "vulkan-1.dll").write_text("", encoding="utf-8")
    monkeypatch.setenv("VULKAN_SDK", str(sdk))
    monkeypatch.setenv("SystemRoot", str(sysroot))
    monkeypatch.setattr("llama_panel.platform.windows.run", lambda *a, **k: (1, "glslc crashed"))
    platform = WindowsPlatform()
    monkeypatch.setattr(platform, "_refresh_environment_path", lambda: None)
    info = platform.vulkan()
    assert info["available"] is False
    assert info["glslc_ok"] is False
    assert info["detected"] is True
    assert "glslc crashed" in info["glslc_error"]


def test_linux_cuda_broken_nvcc_is_not_installed(monkeypatch, tmp_path):
    nvcc = tmp_path / "bin" / "nvcc"
    nvcc.parent.mkdir(parents=True)
    nvcc.write_text("", encoding="utf-8")
    monkeypatch.setattr(base.shutil, "which", lambda name: str(nvcc) if name == "nvcc" else None)
    monkeypatch.setattr(base, "run", lambda *a, **k: (1, "nvcc: error while loading shared libraries"))
    info = base.Platform().cuda()
    assert info["installed"] is False
    assert info["detected"] is True
    assert "error while loading" in info["error"]


def test_windows_gpus_uses_hip_tool_for_amd_arch(monkeypatch):
    platform = WindowsPlatform()
    monkeypatch.setattr(platform, "nvidia_gpus", lambda: [])
    monkeypatch.setattr(
        platform,
        "_video_controllers",
        lambda: [
            {"vendor": "amd", "name": "AMD Radeon RX 7900 XTX", "arch": "", "vram_gib": 0, "source": "cim"}
        ],
    )
    monkeypatch.setattr(
        platform,
        "_rocm_bin_tool",
        lambda name: "C:/ROCm/5.7/bin/amdgpu-arch.exe" if name == "amdgpu-arch" else "",
    )
    monkeypatch.setattr("llama_panel.platform.windows.run", lambda *a, **k: (0, "gfx1100\ngfx1030\n"))
    gpus = platform.gpus()
    assert gpus[0]["arch"] == "gfx1100"


@pytest.mark.skipif(os.name != "nt", reason="Windows .bat HIP SDK wrappers")
def test_windows_rocm_detects_hip_sdk_57_with_bat_wrappers_without_rocm_path(monkeypatch, tmp_path):
    """Reproduce a stock Windows HIP SDK 5.7 install (no shim, no ROCM_PATH user variable).

    hipcc and hipconfig are .bat wrappers and hipconfig -R prints the POSIX fallback
    /opt/rocm when ROCM_PATH is unset. Detection must still find the SDK and export the
    environment for child processes.
    """
    pf = tmp_path / "Program Files"
    sdk = pf / "AMD" / "ROCm" / "5.7"
    bin_dir = sdk / "bin"
    bin_dir.mkdir(parents=True)
    (bin_dir / "hipcc.BAT").write_text(
        "@echo off\r\necho AMD clang version 17.0.0\r\necho HIP version: 5.7.32000-193a0b56e\r\nexit /b 0\r\n",
        encoding="ascii",
    )
    (bin_dir / "hipconfig.bat").write_text(
        "@echo off\r\n"
        'if "%1"=="-R" (echo /opt/rocm& exit /b 0)\r\n'
        'if "%1"=="-l" (echo /opt/rocm/lib& exit /b 0)\r\n'
        "exit /b 1\r\n",
        encoding="ascii",
    )
    (bin_dir / "clang++.exe").write_text("", encoding="utf-8")
    monkeypatch.setenv("ProgramFiles", str(pf))
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path / "pf86"))
    for name in ("HIP_PATH", "HIP_DIR", "ROCM_PATH", "HIP_CLANG_PATH"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PATH", str(tmp_path / "empty-path"))

    platform = WindowsPlatform()
    monkeypatch.setattr(platform, "_registry_path_entries", lambda: [])
    info = platform.rocm()
    assert info["installed"] is True
    assert info["detected"] is True
    assert info["path"] == str(sdk)
    assert info["hipcc"].lower().endswith("hipcc.bat")
    assert info["hipconfig"].lower().endswith("hipconfig.bat")
    assert info["clang"].lower().endswith("clang++.exe")
    assert info["version"] == "5.7.32000-193a0b56e"
    assert info["error"] == ""
    assert os.environ["ROCM_PATH"] == str(sdk)
    assert os.environ["HIP_PATH"] == str(sdk)


def test_windows_rocm_overrides_stale_env_paths(monkeypatch, tmp_path):
    pf, sdk, _bin_dir = _make_windows_hip_sdk(tmp_path)
    monkeypatch.setenv("ProgramFiles", str(pf))
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path / "pf86"))
    monkeypatch.setenv("ROCM_PATH", str(tmp_path / "old-rocm-that-was-removed"))
    monkeypatch.setenv("HIP_PATH", str(tmp_path / "old-hip-dir"))
    monkeypatch.delenv("HIP_DIR", raising=False)
    monkeypatch.setattr(base.shutil, "which", lambda name: None)

    def fake_run(cmd, timeout=10, env=None):
        name = Path(cmd[0]).name.lower()
        if name.startswith("hipcc"):
            return 0, "HIP version: 6.2.41133\n"
        if name.startswith("hipconfig") and cmd[1] == "-R":
            return 0, "/opt/rocm\n"
        return 1, ""

    monkeypatch.setattr(base, "run", fake_run)
    platform = WindowsPlatform()
    monkeypatch.setattr(platform, "_refresh_environment_path", lambda: None)
    info = platform.rocm()
    assert info["installed"] is True
    assert info["path"] == str(sdk)
    assert os.environ["ROCM_PATH"] == str(sdk)
    assert os.environ["HIP_PATH"] == str(sdk)


def test_windows_probe_msvc_accepts_nonzero_exit_with_usage_text(monkeypatch, tmp_path):
    """Real cl.exe prints usage to stdout, banner to stderr and may exit non-zero without inputs."""
    install = tmp_path / "VS"
    toolset = install / "VC" / "Tools" / "MSVC" / "14.44.35207"
    cl = toolset / "bin" / "Hostx64" / "x64" / "cl.exe"
    cl.parent.mkdir(parents=True)
    cl.write_text("", encoding="utf-8")
    (toolset / "include").mkdir(parents=True)
    (toolset / "include" / "vcruntime.h").write_text("", encoding="utf-8")

    # base.run concatenates stdout + stderr and decodes UTF-8, so the GBK usage line arrives
    # garbled while the ASCII banner survives; cl returned exit code 2 (no source files).
    cl_output = (
        "\ufffd\ufffd\ufffd\ufffd: cl [ \ufffd\ufffd... ] \ufffd\ufffd\ufffd\ufffd...\r\n"
        "Microsoft (R) C/C++ Optimizing Compiler Version 19.44.35207 for x64\r\n"
    )

    def fake_run(cmd, timeout=10, env=None):
        if cmd[0] != "vswhere.exe":
            return 2, cl_output
        if "installationVersion" in cmd:
            return 0, "17.14.37411.7\n"
        return 0, str(install)

    monkeypatch.setattr("llama_panel.platform.windows.run", fake_run)
    info = WindowsPlatform()._probe_msvc("vswhere.exe")
    assert info["ok"] is True
    assert info["error"] == ""
    assert info["version"] == "19.44.35207"
    assert info["generator"] == "Visual Studio 17 2022"
    assert info["path"] == str(cl)


def test_windows_probe_msvc_retries_with_help_flag_and_parses_localized_banner(monkeypatch, tmp_path):
    install = tmp_path / "VS"
    toolset = install / "VC" / "Tools" / "MSVC" / "14.44.35207"
    cl = toolset / "bin" / "Hostx64" / "x64" / "cl.exe"
    cl.parent.mkdir(parents=True)
    cl.write_text("", encoding="utf-8")
    (toolset / "include").mkdir(parents=True)
    (toolset / "include" / "vcruntime.h").write_text("", encoding="utf-8")
    calls = []

    def fake_run(cmd, timeout=10, env=None):
        if cmd[0] == "vswhere.exe":
            if "installationVersion" in cmd:
                return 0, "17.14.37411.7\n"
            return 0, str(install)
        calls.append(list(cmd))
        if "/?" in cmd:
            return 1, "Microsoft (R) C/C++ 优化编译器 19.44.35207 for x64\n"
        return 0, ""

    monkeypatch.setattr("llama_panel.platform.windows.run", fake_run)
    info = WindowsPlatform()._probe_msvc("vswhere.exe")
    assert info["ok"] is True
    assert info["version"] == "19.44.35207"
    assert len(calls) == 2 and calls[1][-1] == "/?"


def test_windows_probe_msvc_broken_cl_has_clear_error(monkeypatch, tmp_path):
    install = tmp_path / "VS"
    toolset = install / "VC" / "Tools" / "MSVC" / "14.44.35207"
    cl = toolset / "bin" / "Hostx64" / "x64" / "cl.exe"
    cl.parent.mkdir(parents=True)
    cl.write_text("", encoding="utf-8")
    (toolset / "include").mkdir(parents=True)
    (toolset / "include" / "vcruntime.h").write_text("", encoding="utf-8")
    calls = []

    def fake_run(cmd, timeout=10, env=None):
        if cmd[0] == "vswhere.exe":
            return 0, str(install)
        calls.append(list(cmd))
        return 127, "command not found: cl.exe (WinError 193)"

    monkeypatch.setattr("llama_panel.platform.windows.run", fake_run)
    info = WindowsPlatform()._probe_msvc("vswhere.exe")
    assert info["ok"] is False
    assert "无法启动" in info["error"]
    # A binary that cannot start at all is not retried with /?.
    assert len(calls) == 1


def test_msvc_version_from_output_variants():
    from llama_panel.platform.windows import msvc_version_from_output

    assert (
        msvc_version_from_output("Microsoft (R) C/C++ Optimizing Compiler Version 19.51.36252 for x64")
        == "19.51.36252"
    )
    assert (
        msvc_version_from_output(
            "\ufffd\ufffd: cl [ ... ]\r\nMicrosoft (R) C/C++ Optimizing Compiler Version 19.44.35207\r\n"
        )
        == "19.44.35207"
    )
    assert msvc_version_from_output("Microsoft (R) C/C++ 优化编译器 19.44.35207 for x64") == "19.44.35207"
    assert msvc_version_from_output("fatal error: cannot find cl.exe") == ""
