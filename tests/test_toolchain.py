from __future__ import annotations

import io
import shutil
import tarfile
import zipfile
from pathlib import Path

import pytest

from llama_panel.services import toolchain
from llama_panel.services.tasks import Job


def _tool(path: str, version: str = "1.0") -> dict:
    return {"path": path, "version": version}


def _linux_info(**overrides) -> dict:
    info = {
        "platform": "linux",
        "gpus": [],
        "rocm": {},
        "cuda": {},
        "vulkan": {},
        "tools": {},
        "disk_free_gib": 50,
    }
    info.update(overrides)
    return info


def test_linux_status_detects_missing_and_ready_tools():
    empty = toolchain.status(_linux_info())
    by_id = {entry["id"]: entry for entry in empty}
    assert not by_id["git"]["ok"] and by_id["git"]["required"]
    assert not by_id["cmake"]["ok"] and by_id["cmake"]["required"]
    assert not by_id["compiler"]["ok"] and by_id["compiler"]["required"]
    assert by_id["cmake"]["installable"] is True
    assert by_id["cuda"]["applicable"] is False

    ready = toolchain.status(
        _linux_info(
            tools={
                "git": _tool("/usr/bin/git", "git 2.43"),
                "cmake": _tool("/usr/bin/cmake", "cmake 3.28"),
                "gcc": _tool("/usr/bin/gcc", "gcc 13"),
                "g++": _tool("/usr/bin/g++", "g++ 13"),
                "make": _tool("/usr/bin/make", "make 4.4"),
            }
        )
    )
    by_id = {entry["id"]: entry for entry in ready}
    assert by_id["git"]["ok"]
    assert by_id["cmake"]["ok"]
    assert by_id["compiler"]["ok"]
    assert "g++ 13" in by_id["compiler"]["detail"] or "/usr/bin/gcc" in by_id["compiler"]["detail"]


def test_missing_for_profile_requires_backend_toolchain():
    info = _linux_info(
        gpus=[{"vendor": "nvidia", "name": "RTX", "arch": "86"}],
        tools={
            "git": _tool("/usr/bin/git"),
            "cmake": _tool("/usr/bin/cmake"),
            "gcc": _tool("/usr/bin/gcc"),
            "g++": _tool("/usr/bin/g++"),
            "make": _tool("/usr/bin/make"),
        },
    )
    assert toolchain.missing_for_profile({"backend": "cpu"}, info) == []
    missing = toolchain.missing_for_profile({"backend": "cuda"}, info)
    assert [entry["id"] for entry in missing] == ["cuda"]
    hip_missing = toolchain.missing_for_profile({"backend": "hip"}, info)
    assert [entry["id"] for entry in hip_missing] == ["rocm"]


def test_windows_status_reports_msvc_and_cuda(monkeypatch, tmp_path):
    monkeypatch.setattr(toolchain, "_winget_path", lambda: "C:/winget.exe")
    info = {
        "platform": "windows",
        "gpus": [{"vendor": "nvidia", "name": "RTX", "arch": "86"}],
        "tools": {
            "git": _tool("C:/git.exe"),
            "cmake": _tool("C:/cmake.exe"),
            "msvc": {"path": "C:/VS/cl.exe", "version": "14.44", "install_path": "C:/VS"},
        },
        "cuda": {"installed": False, "arch": "86"},
        "vulkan": {"glslc": "", "headers": False, "loader": True},
        "rocm": {"installed": False},
    }
    entries = {entry["id"]: entry for entry in toolchain.status(info)}
    assert entries["compiler"]["ok"]
    assert "MSVC 14.44" in entries["compiler"]["detail"]
    assert entries["cuda"]["applicable"] and not entries["cuda"]["ok"]
    assert entries["cuda"]["installable"] is True
    assert entries["cuda"]["admin"] is True
    assert entries["vulkan"]["applicable"] and entries["vulkan"]["installable"]
    missing = toolchain.missing_for_profile({"backend": "cuda"}, info)
    assert [entry["id"] for entry in missing] == ["cuda"]


def test_windows_missing_msvc_is_not_ok():
    info = {
        "platform": "windows",
        "gpus": [],
        "tools": {"git": _tool("C:/git.exe"), "cmake": _tool("C:/cmake.exe")},
        "cuda": {},
        "vulkan": {},
        "rocm": {},
    }
    entries = {entry["id"]: entry for entry in toolchain.status(info)}
    assert not entries["compiler"]["ok"]
    assert entries["compiler"]["installable"] is True


def test_windows_vulkan_sdk_is_detected_under_drive_root(monkeypatch):
    monkeypatch.setenv("SystemDrive", "D:")
    platform = __import__("llama_panel.platform.windows", fromlist=["WindowsPlatform"]).WindowsPlatform()
    roots = platform._vulkan_sdk_roots()
    assert roots[0] == Path("D:\\") / "VulkanSDK"


def test_windows_vulkan_sdk_release_parsing(monkeypatch):
    sample = {
        "windows": {
            "1.4.363.1": {"files": [{"name": "SDK", "file_name": "vulkansdk-windows-X64-1.4.363.1.exe"}]},
            "1.4.370.0": {
                "files": [
                    {
                        "name": "SDK",
                        "file_name": "vulkansdk-windows-X64-1.4.370.0.exe",
                        "size": 277555992,
                        "sha": "abc123",
                    }
                ]
            },
        }
    }
    monkeypatch.setattr(toolchain.downloader, "fetch_json_fastest", lambda url, timeout=8.0: sample)
    job = Job("toolchain", "test")
    version, url, size, sha = toolchain._vulkan_sdk_release(job)
    assert version == "1.4.370.0"
    assert url == (
        "https://sdk.lunarg.com/sdk/download/1.4.370.0/windows/vulkansdk-windows-X64-1.4.370.0.exe"
    )
    assert size == 277555992
    assert sha == "abc123"

    def offline(url, timeout=8.0):
        raise toolchain.downloader.DownloadError("offline")

    monkeypatch.setattr(toolchain.downloader, "fetch_json_fastest", offline)
    version, url, size, sha = toolchain._vulkan_sdk_release(job)
    assert (version, url, size, sha) == ("latest", toolchain.VULKAN_SDK_LATEST_URL, 0, "")
    assert any("使用 latest 下载地址" in line for line in job.log)


def test_install_windows_vulkan_downloads_verifies_and_runs_installer(monkeypatch):
    payload = b"fake vulkan installer " * 100
    digest = toolchain.hashlib.sha256(payload).hexdigest()

    def fake_download(job, url, dest, label, expected_size=0, progress_range=None):
        assert expected_size == len(payload)
        assert progress_range is not None
        dest.write_bytes(payload)

    calls = []
    monkeypatch.setattr(
        toolchain,
        "_vulkan_sdk_release",
        lambda job: ("1.4.370.0", "https://x/vulkan.exe", len(payload), digest),
    )
    monkeypatch.setattr(toolchain, "_download_file", fake_download)
    monkeypatch.setattr(
        toolchain,
        "_run_elevated",
        lambda job, exe, args, label: calls.append((exe, args, label)),
    )
    job = Job("toolchain", "test")
    job._progress_range = (0.1, 0.9)
    toolchain._install_windows_vulkan(job, {"platform": "windows"}, {"id": "vulkan"})
    assert calls
    exe, args, label = calls[0]
    assert label == "Vulkan SDK"
    assert args == ["install", "--accept-licenses", "--default-answer", "--confirm-command"]
    assert exe.endswith("vulkansdk-windows-X64-1.4.370.0.exe")
    assert job.progress == pytest.approx(0.9)
    assert any("SHA256 校验通过" in line for line in job.log)

    # Corrupted installer is rejected by SHA256 verification.
    bad_job = Job("toolchain", "test")
    monkeypatch.setattr(
        toolchain,
        "_vulkan_sdk_release",
        lambda job: ("1.4.370.1", "https://x/vulkan.exe", len(payload), "0" * 64),
    )
    monkeypatch.setattr(toolchain, "_download_file", fake_download)
    with pytest.raises(toolchain.ToolchainError):
        toolchain._install_windows_vulkan(bad_job, {"platform": "windows"}, {"id": "vulkan"})


def test_run_elevated_accepts_winget_already_installed_code(monkeypatch):
    monkeypatch.setattr(toolchain.os, "name", "nt")
    monkeypatch.setattr(toolchain, "run_command", lambda job, cmd: 0x8A15002B)
    job = Job("toolchain", "test")
    toolchain._run_elevated(job, "winget.exe", ["install", "--id", "X"], "CUDA Toolkit")
    assert any("已安装或没有可用更新" in line for line in job.log)


def test_darwin_status_requires_xcode_clt():
    info = {
        "platform": "darwin",
        "gpus": [{"vendor": "apple", "name": "Apple M3", "unified": True}],
        "tools": {
            "git": _tool("/usr/bin/git"),
            "cmake": _tool("/opt/homebrew/bin/cmake"),
            "xcode": {"path": ""},
        },
        "cuda": {},
        "vulkan": {},
        "rocm": {},
    }
    entries = {entry["id"]: entry for entry in toolchain.status(info)}
    assert not entries["compiler"]["ok"]
    assert entries["compiler"]["installable"] is True
    assert entries["compiler"]["label"] == "Xcode Command Line Tools"
    assert entries["vulkan"]["applicable"] is False


def test_install_support_uses_package_manager(monkeypatch):
    monkeypatch.setattr(toolchain, "_linux_pm", lambda: "apt-get")
    apt = {entry["id"]: entry for entry in toolchain.status(_linux_info())}
    assert apt["compiler"]["installable"] is True
    assert apt["vulkan"]["installable"] is True
    assert apt["cuda"]["installable"] is True
    assert apt["rocm"]["installable"] is False
    assert apt["rocm"]["install_hint"]

    monkeypatch.setattr(toolchain, "_linux_pm", lambda: "pacman")
    pacman = {entry["id"]: entry for entry in toolchain.status(_linux_info())}
    assert pacman["rocm"]["installable"] is True


def test_linux_package_selection(monkeypatch):
    monkeypatch.setattr(toolchain, "_linux_pm", lambda: "apt-get")
    assert toolchain._linux_packages("compiler") == ["build-essential"]
    assert "shaderc" in toolchain._linux_packages("vulkan")
    monkeypatch.setattr(toolchain, "_linux_pm", lambda: "pacman")
    assert toolchain._linux_packages("compiler") == ["base-devel"]
    assert "shaderc" in toolchain._linux_packages("vulkan")
    monkeypatch.setattr(toolchain, "_linux_pm", lambda: "dnf")
    assert toolchain._linux_packages("compiler") == ["gcc", "gcc-c++", "make"]


def test_extract_archive_handles_top_level_directory(tmp_path):
    archive = tmp_path / "cmake.tar.gz"
    with tarfile.open(archive, "w:gz") as bundle:
        data = b"#!/bin/sh\n"
        info = tarfile.TarInfo("cmake-4.5.2-linux-x86_64/bin/cmake")
        info.size = len(data)
        bundle.addfile(info, io.BytesIO(data))
    dest = tmp_path / "dest"
    job = Job("toolchain", "test")
    toolchain._extract_archive(job, archive, dest, Path("bin/cmake"))
    assert (dest / "bin" / "cmake").read_bytes() == b"#!/bin/sh\n"


def test_extract_archive_handles_root_level_zip(tmp_path):
    archive = tmp_path / "mingit.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("cmd/git.exe", "x")
        bundle.writestr("mingw64/bin/git.exe", "x")
    dest = tmp_path / "mingit"
    job = Job("toolchain", "test")
    toolchain._extract_archive(job, archive, dest, Path("cmd/git.exe"))
    assert (dest / "cmd" / "git.exe").read_text(encoding="utf-8") == "x"


def test_install_cmake_portable(monkeypatch, tmp_path):
    machine = toolchain._platform.machine().lower()
    arch = "aarch64" if machine in ("aarch64", "arm64") else "x86_64"
    asset_name = f"cmake-4.5.2-linux-{arch}.tar.gz"
    archive = tmp_path / asset_name
    with tarfile.open(archive, "w:gz") as bundle:
        data = b"#!/bin/sh\n"
        info = tarfile.TarInfo(f"cmake-4.5.2-linux-{arch}/bin/cmake")
        info.size = len(data)
        bundle.addfile(info, io.BytesIO(data))
    size = archive.stat().st_size

    monkeypatch.setattr(
        toolchain,
        "_github_assets",
        lambda repo, job=None: (
            "v4.5.2",
            [
                {
                    "name": asset_name,
                    "url": "https://example.invalid/cmake.tar.gz",
                    "size": size,
                }
            ],
        ),
    )

    def fake_download(job, url, dest, label, **kwargs):
        shutil.copyfile(archive, dest)

    monkeypatch.setattr(toolchain, "_download_file", fake_download)
    job = Job("toolchain", "test")
    entry = {"id": "cmake"}
    toolchain._install_cmake(job, {"platform": "linux"}, entry)
    from llama_panel.platform import current

    dest = current().managed_tools_dir() / "cmake"
    assert (dest / "bin" / "cmake").read_bytes() == b"#!/bin/sh\n"
    assert any("解压 CMake" in line for line in job.log)


def test_install_and_verify_success_and_failure(monkeypatch):
    missing_info = _linux_info(
        tools={
            "git": _tool("/usr/bin/git"),
            "gcc": _tool("/usr/bin/gcc"),
            "g++": _tool("/usr/bin/g++"),
            "make": _tool("/usr/bin/make"),
        }
    )
    ready_info = _linux_info(
        tools={
            "git": _tool("/usr/bin/git"),
            "cmake": _tool("/usr/bin/cmake"),
            "gcc": _tool("/usr/bin/gcc"),
            "g++": _tool("/usr/bin/g++"),
            "make": _tool("/usr/bin/make"),
        }
    )
    calls = []

    def fake_install(job, entries, info=None):
        calls.append([entry["id"] for entry in entries])
        job.add_line("installed cmake")

    monkeypatch.setattr(toolchain, "install_components", fake_install)
    monkeypatch.setattr(toolchain.detect, "detect", lambda force=False: ready_info)
    job = Job("toolchain", "test")
    result = toolchain.install_and_verify(job, ["cmake"], missing_info)
    assert calls == [["cmake"]]
    assert result is ready_info
    assert any("已就绪" in line for line in job.log)

    monkeypatch.setattr(toolchain.detect, "detect", lambda force=False: missing_info)
    job2 = Job("toolchain", "test")
    with pytest.raises(toolchain.ToolchainError) as excinfo:
        toolchain.install_and_verify(job2, ["cmake"], missing_info)
    assert "CMake" in str(excinfo.value)


def test_install_and_verify_rejects_manual_only(monkeypatch):
    info = _linux_info(
        gpus=[{"vendor": "amd", "name": "RX", "arch": "gfx1100"}],
        tools={
            "git": _tool("/usr/bin/git"),
            "cmake": _tool("/usr/bin/cmake"),
            "gcc": _tool("/usr/bin/gcc"),
            "g++": _tool("/usr/bin/g++"),
            "make": _tool("/usr/bin/make"),
        },
    )
    monkeypatch.setattr(toolchain, "_linux_pm", lambda: "apt-get")
    job = Job("toolchain", "test")
    with pytest.raises(toolchain.ToolchainError) as excinfo:
        toolchain.install_and_verify(job, ["rocm"], info)
    assert "ROCm" in str(excinfo.value)


def test_github_assets_falls_back_to_bundled_release(monkeypatch):
    def offline(url, timeout=8.0):
        raise toolchain.ToolchainError("offline")

    monkeypatch.setattr(toolchain, "_http_json", offline)
    job = Job("toolchain", "test")
    tag, assets = toolchain._github_assets("Kitware/CMake", job)
    assert tag == "v4.5.2"
    assert any(asset["name"].endswith("windows-x86_64.zip") for asset in assets)
    assert any("内置回退版本" in line for line in job.log)


def test_ps_quote_escapes_single_quotes():
    assert toolchain._ps_quote("C:/Program Files/x") == "'C:/Program Files/x'"
    assert toolchain._ps_quote("it's") == "'it''s'"
