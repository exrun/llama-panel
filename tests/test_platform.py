from __future__ import annotations

import os
import sys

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
        assert cmd[0] == "vswhere.exe"
        return 0, str(install)

    monkeypatch.setattr("llama_panel.platform.windows.run", fake_run)
    info = WindowsPlatform()._probe_msvc("vswhere.exe")
    assert info["path"] == str(cl)
    assert info["version"] == "14.44.35207"
    assert info["install_path"] == str(install)


def test_windows_probe_msvc_maps_visual_studio_versions_to_generators(monkeypatch, tmp_path):
    install = tmp_path / "VS"
    cl = install / "VC" / "Tools" / "MSVC" / "14.51.36231" / "bin" / "Hostx64" / "x64" / "cl.exe"
    cl.parent.mkdir(parents=True)
    cl.write_text("", encoding="utf-8")

    def fake_run(cmd, timeout=10, env=None):
        assert cmd[0] == "vswhere.exe"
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


def test_linux_rocm_probe_parses_hipconfig(monkeypatch, tmp_path):
    clang = tmp_path / "lib" / "llvm" / "bin" / "clang++"
    clang.parent.mkdir(parents=True)
    clang.write_text("", encoding="utf-8")
    (tmp_path / ".info").mkdir()
    (tmp_path / ".info" / "version").write_text("6.3.4-76\n", encoding="utf-8")

    def fake_run(cmd, timeout=10, env=None):
        if cmd[0] == "hipcc":
            return 0, "HIP version: 6.3.42134"
        if cmd[0] == "hipconfig" and cmd[1] == "-R":
            return 0, str(tmp_path)
        if cmd[0] == "hipconfig" and cmd[1] == "-l":
            return 0, str(tmp_path / "lib")
        return 1, ""

    monkeypatch.setattr(base, "run", fake_run)
    monkeypatch.setattr("llama_panel.platform.linux.run", fake_run)
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/hipcc" if name == "hipcc" else None)
    info = LinuxPlatform().rocm()
    assert info["installed"] is True
    assert info["version"] == "6.3.4"
    assert info["path"] == str(tmp_path)
    assert info["clang"] == str(clang)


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
