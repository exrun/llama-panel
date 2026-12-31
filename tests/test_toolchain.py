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


def _windows_info(**overrides) -> dict:
    info = {
        "platform": "windows",
        "gpus": [],
        "rocm": {},
        "cuda": {},
        "vulkan": {},
        "tools": {
            "git": {"path": "C:/git.exe", "version": "git version 2.43", "ok": True, "error": ""},
            "cmake": {"path": "C:/cmake.exe", "version": "cmake version 4.5.2", "ok": True, "error": ""},
            "msvc": {"path": "C:/cl.exe", "version": "19.51", "ok": True, "error": ""},
        },
        "disk_free_gib": 50,
    }
    info.update(overrides)
    return info


def test_ninja_status_ready_missing_broken_and_installable():
    entries = {entry["id"]: entry for entry in toolchain.status(_windows_info())}
    ninja = entries["ninja"]
    assert ninja["label"] == "Ninja"
    assert ninja["required"] is False
    assert ninja["applicable"] is True
    assert ninja["ok"] is False and ninja["state"] == "missing"
    assert ninja["installable"] is True and ninja["admin"] is False

    ready_info = _windows_info(
        tools={
            **_windows_info()["tools"],
            "ninja": {"path": "C:/tools/ninja.exe", "version": "1.12.1", "ok": True, "error": ""},
        }
    )
    ready = {entry["id"]: entry for entry in toolchain.status(ready_info)}["ninja"]
    assert ready["ok"] is True and ready["state"] == "ready"
    assert "1.12.1" in ready["detail"]
    assert "ninja --version" in ready["check"]

    broken_info = _windows_info(
        tools={
            **_windows_info()["tools"],
            "ninja": {"path": "C:/tools/ninja.exe", "version": "", "ok": False, "error": "退出码 9009"},
        }
    )
    broken = {entry["id"]: entry for entry in toolchain.status(broken_info)}["ninja"]
    assert broken["ok"] is False and broken["state"] == "broken"
    assert broken["installable"] is True
    assert "9009" in broken["detail"]
    assert any("9009" in problem for problem in broken["problems"])

    linux_absent = {entry["id"]: entry for entry in toolchain.status(_linux_info())}["ninja"]
    assert linux_absent["applicable"] is False
    assert linux_absent["state"] == "unavailable"

    linux_ready_info = _linux_info(
        tools={"ninja": {"path": "/usr/bin/ninja", "version": "1.11.1", "ok": True, "error": ""}}
    )
    linux_ready = {entry["id"]: entry for entry in toolchain.status(linux_ready_info)}["ninja"]
    assert linux_ready["applicable"] is True
    assert linux_ready["ok"] is True and linux_ready["state"] == "ready"


def test_missing_for_profile_windows_hip_requires_ninja():
    rocm_ready = {
        "installed": True,
        "detected": True,
        "version": "6.3.0",
        "path": "C:/AMD/ROCm/6.3",
        "hipcc": "C:/AMD/ROCm/6.3/bin/hipcc.exe",
        "clang": "C:/AMD/ROCm/6.3/bin/clang++.exe",
        "error": "",
    }
    info = _windows_info(rocm=rocm_ready)
    assert [entry["id"] for entry in toolchain.missing_for_profile({"backend": "hip"}, info)] == ["ninja"]
    # Ninja is only required for Windows HIP; CPU profiles stay clean.
    assert toolchain.missing_for_profile({"backend": "cpu"}, info) == []

    # Once Ninja is available no external cl.exe on PATH is needed for the toolchain check.
    info["tools"]["ninja"] = {"path": "C:/tools/ninja.exe", "version": "1.12.1", "ok": True, "error": ""}
    assert toolchain.missing_for_profile({"backend": "hip"}, info) == []

    info_no_rocm = _windows_info(rocm={})
    assert [entry["id"] for entry in toolchain.missing_for_profile({"backend": "hip"}, info_no_rocm)] == [
        "rocm",
        "ninja",
    ]


def test_install_ninja_portable_zip_verifies_digest_and_rejects_bad_archives(monkeypatch, tmp_path):
    from llama_panel.platform import current as current_platform

    monkeypatch.setattr(toolchain, "_arch_name", lambda: "x86_64")

    archive = tmp_path / "ninja-win.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("ninja.exe", "fake ninja binary")
    payload = archive.read_bytes()
    digest = toolchain.hashlib.sha256(payload).hexdigest()
    asset = {
        "name": "ninja-win.zip",
        "url": "https://example.invalid/ninja-win.zip",
        "size": len(payload),
        "digest": f"sha256:{digest}",
    }
    monkeypatch.setattr(
        toolchain,
        "_github_assets",
        lambda repo, job=None: ("v1.13.2", [dict(asset)]),
    )

    def fake_download(job, url, dest, label, expected_size=0, progress_range=None):
        dest.write_bytes(payload)

    monkeypatch.setattr(toolchain, "_download_file", fake_download)
    job = Job("toolchain", "test")
    toolchain._install_ninja(job, {"platform": "windows"}, {"id": "ninja"})
    dest = current_platform().managed_tools_dir() / "ninja" / "ninja.exe"
    assert dest.is_file()
    assert any("SHA256 校验通过" in line for line in job.log)
    assert any("解压 Ninja" in line for line in job.log)

    # Digest mismatch is rejected.
    bad_asset = dict(asset, digest="sha256:" + "0" * 64)
    monkeypatch.setattr(
        toolchain,
        "_github_assets",
        lambda repo, job=None: ("v1.13.2", [bad_asset]),
    )
    job_bad = Job("toolchain", "test")
    with pytest.raises(toolchain.ToolchainError):
        toolchain._install_ninja(job_bad, {"platform": "windows"}, {"id": "ninja"})

    # A zip whose contents are corrupt/invalid is reported as an extraction error.
    invalid = b"not a zip"
    invalid_asset = {
        "name": "ninja-win.zip",
        "url": "https://example.invalid/ninja-win.zip",
        "size": len(invalid),
        "digest": "sha256:" + toolchain.hashlib.sha256(invalid).hexdigest(),
    }
    monkeypatch.setattr(
        toolchain,
        "_github_assets",
        lambda repo, job=None: ("v1.13.2", [invalid_asset]),
    )
    monkeypatch.setattr(
        toolchain,
        "_download_file",
        lambda job, url, dest, label, expected_size=0, progress_range=None: dest.write_bytes(invalid),
    )
    job_invalid = Job("toolchain", "test")
    with pytest.raises(toolchain.ToolchainError) as excinfo:
        toolchain._install_ninja(job_invalid, {"platform": "windows"}, {"id": "ninja"})
    assert "解压" in str(excinfo.value)


def test_install_components_dispatches_ninja(monkeypatch):
    called = []
    monkeypatch.setattr(toolchain, "_install_ninja", lambda job, info, entry: called.append(entry["id"]))
    job = Job("toolchain", "test")
    toolchain.install_components(job, [{"id": "ninja", "label": "Ninja"}], _linux_info())
    assert called == ["ninja"]


def test_ninja_managed_paths_and_cleanup(monkeypatch):
    from llama_panel.platform import current as current_platform

    platform = current_platform()
    managed = platform.managed_tools_dir() / "ninja"
    managed.mkdir(parents=True, exist_ok=True)
    (managed / "ninja.exe").write_text("x", encoding="utf-8")
    downloads = platform.cache_dir() / "downloads"
    downloads.mkdir(parents=True, exist_ok=True)
    cached = downloads / "ninja-win.zip"
    cached.write_text("x", encoding="utf-8")

    assert toolchain.managed_component_paths("ninja") == [managed, managed.parent / ".ninja.extract"]
    removed = toolchain.cleanup_component("ninja", Job("toolchain", "test"), _linux_info())
    assert not managed.exists()
    assert not cached.exists()
    assert any("ninja-win.zip" in item for item in removed)


def test_cuda_incompatible_state_is_not_ready():
    info = _windows_info(
        gpus=[{"vendor": "nvidia", "name": "GeForce RTX 3060", "arch": "86"}],
        cuda={
            "installed": True,
            "detected": True,
            "version": "13.1",
            "arch": "86",
            "nvcc": "C:/CUDA/v13.1/bin/nvcc.exe",
            "path": "C:/CUDA/v13.1",
            "error": "",
        },
    )
    info["tools"]["msvc"] = {
        "path": "C:/cl.exe",
        "version": "19.51",
        "ok": True,
        "install_path": "",
        "generator": "Visual Studio 18 2026",
        "generators": ["Visual Studio 18 2026"],
    }
    cuda = {entry["id"]: entry for entry in toolchain.status(info)}["cuda"]
    assert cuda["state"] == "incompatible"
    assert cuda["incompatible"] is True and cuda["broken"] is False
    assert cuda["ok"] is False
    assert "兼容性检测未通过" in cuda["check"]
    assert "13.2" in cuda["check"] and "13.2" in cuda["recommendation"]
    assert "13.2" in cuda["fix_action"]
    assert "不兼容" in cuda["detail"]
    assert cuda["path"] and cuda["version"]
    assert [entry["id"] for entry in toolchain.missing_for_profile({"backend": "cuda"}, info)] == ["cuda"]

    # With a compatible fallback generator installed CUDA remains ready and suggests it.
    info["tools"]["msvc"]["generators"] = ["Visual Studio 18 2026", "Visual Studio 17 2022"]
    compatible = {entry["id"]: entry for entry in toolchain.status(info)}["cuda"]
    assert compatible["ok"] is True and compatible["state"] == "ready"
    assert compatible["incompatible"] is False
    assert "17 2022" in compatible["recommendation"]


def test_rocm_incompatible_state_keeps_recommendation():
    info = _windows_info(
        gpus=[{"vendor": "amd", "name": "AMD Radeon RX 9070 XT", "arch": "gfx1201"}],
        rocm={
            "installed": True,
            "detected": True,
            "version": "5.7.0",
            "path": "C:/AMD/ROCm/5.7",
            "hipcc": "C:/AMD/ROCm/5.7/bin/hipcc.bat",
            "clang": "C:/AMD/ROCm/5.7/bin/clang++.exe",
            "error": "",
        },
    )
    rocm = {entry["id"]: entry for entry in toolchain.status(info)}["rocm"]
    assert rocm["state"] == "incompatible"
    assert rocm["incompatible"] is True and rocm["broken"] is False
    assert rocm["ok"] is False
    assert "6.4" in rocm["recommendation"]
    assert rocm["fix_action"] == rocm["recommendation"]
    assert "兼容性检测未通过" in rocm["check"]
    assert rocm["problems"] and "6.4" in rocm["problems"][0]
    assert "5.7" in rocm["detail"]
    assert [entry["id"] for entry in toolchain.missing_for_profile({"backend": "hip"}, info)] == [
        "rocm",
        "ninja",
    ]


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


def test_partial_cmake_install_is_broken_not_ready():
    info = _linux_info(
        tools={
            "git": _tool("/usr/bin/git", "git 2.43"),
            "cmake": {
                "path": "/opt/cmake/bin/cmake",
                "version": "",
                "ok": False,
                "error": "缺少 CMake Modules 文件（安装不完整）",
            },
            "gcc": _tool("/usr/bin/gcc", "gcc 13"),
            "g++": _tool("/usr/bin/g++", "g++ 13"),
            "make": _tool("/usr/bin/make", "make 4.4"),
        }
    )
    entries = {entry["id"]: entry for entry in toolchain.status(info)}
    cmake = entries["cmake"]
    assert cmake["ok"] is False
    assert cmake["state"] == "broken" and cmake["broken"] is True
    assert cmake["installable"] is True
    assert cmake["check"] == "可用性检测未通过"
    assert "不完整或不可用" in cmake["detail"]
    assert "缺少 CMake Modules 文件" in cmake["detail"]
    assert "清理残余并完整重装" in cmake["detail"]
    # Build flows see the broken entry as missing/not usable.
    assert [entry["id"] for entry in toolchain.missing_for_profile({"backend": "cpu"}, info)] == ["cmake"]


def test_ready_tools_report_usability_check():
    info = _linux_info(
        tools={
            "git": {"path": "/usr/bin/git", "version": "git version 2.43", "ok": True, "error": ""},
            "cmake": {"path": "/usr/bin/cmake", "version": "cmake version 4.5.2", "ok": True, "error": ""},
            "gcc": {"path": "/usr/bin/gcc", "version": "gcc 13", "ok": True, "error": ""},
            "g++": {"path": "/usr/bin/g++", "version": "g++ 13", "ok": True, "error": ""},
            "make": {"path": "/usr/bin/make", "version": "make 4.4", "ok": True, "error": ""},
        }
    )
    entries = {entry["id"]: entry for entry in toolchain.status(info)}
    for key in ("git", "cmake", "compiler"):
        assert entries[key]["state"] == "ready"
        assert entries[key]["ok"] is True
        assert "可用性检测通过" in entries[key]["check"]


def test_broken_git_compiler_cuda_and_vulkan_states(monkeypatch):
    monkeypatch.setattr(toolchain, "_winget_path", lambda: "C:/winget.exe")
    info = {
        "platform": "windows",
        "gpus": [{"vendor": "nvidia", "name": "RTX", "arch": "86"}],
        "rocm": {},
        "tools": {
            "git": {"path": "C:/git.exe", "version": "", "ok": False, "error": "退出码 127"},
            "cmake": {"path": "C:/cmake.exe", "version": "cmake version 4.5.2", "ok": True, "error": ""},
            "msvc": {
                "path": "C:/VS/cl.exe",
                "version": "14.51",
                "install_path": "C:/VS",
                "ok": False,
                "error": "cl.exe 无法运行（退出码 193）",
            },
        },
        "cuda": {
            "installed": False,
            "detected": True,
            "nvcc": "C:/CUDA/bin/nvcc.exe",
            "error": "nvcc 无法运行（退出码 1）",
        },
        "vulkan": {
            "glslc": "C:/VulkanSDK/1.4.370.0/Bin/glslc.exe",
            "glslc_ok": False,
            "glslc_error": "退出码 1",
            "headers": True,
            "loader": True,
            "detected": True,
        },
    }
    entries = {entry["id"]: entry for entry in toolchain.status(info)}
    assert entries["git"]["state"] == "broken" and "退出码 127" in entries["git"]["detail"]
    assert entries["cmake"]["state"] == "ready"
    assert entries["compiler"]["state"] == "broken"
    assert "cl.exe 无法运行" in entries["compiler"]["detail"]
    assert entries["cuda"]["state"] == "broken" and entries["cuda"]["installable"] is True
    assert "nvcc 无法运行" in entries["cuda"]["detail"]
    assert entries["vulkan"]["state"] == "broken"
    assert "glslc 无法运行" in entries["vulkan"]["detail"]

    linux_info = _linux_info(
        gpus=[{"vendor": "amd", "name": "RX", "arch": "gfx1100"}],
        rocm={"installed": False, "detected": True, "error": "hipcc 无法运行（退出码 1）"},
        tools={
            "git": _tool("/usr/bin/git", "git 2.43"),
            "cmake": _tool("/usr/bin/cmake", "cmake version 4.5.2"),
            "gcc": _tool("/usr/bin/gcc", "gcc 13"),
            "g++": _tool("/usr/bin/g++", "g++ 13"),
            "make": _tool("/usr/bin/make", "make 4.4"),
        },
    )
    rocm = {entry["id"]: entry for entry in toolchain.status(linux_info)}["rocm"]
    assert rocm["state"] == "broken" and "hipcc 无法运行" in rocm["detail"]


def test_partial_linux_compiler_is_broken():
    info = _linux_info(
        tools={
            "git": _tool("/usr/bin/git", "git 2.43"),
            "cmake": _tool("/usr/bin/cmake", "cmake version 4.5.2"),
            "gcc": _tool("/usr/bin/gcc", "gcc 13"),
        }
    )
    compiler = {entry["id"]: entry for entry in toolchain.status(info)}["compiler"]
    assert compiler["ok"] is False
    assert compiler["state"] == "broken"
    assert "缺少 C++ 编译器、make/ninja" in compiler["detail"]


def test_cleanup_component_removes_managed_remnants_and_cache():
    from llama_panel.platform import current as current_platform

    platform = current_platform()
    managed = platform.managed_tools_dir()
    exe = "cmake.exe" if platform.exe_suffix() else "cmake"
    (managed / "cmake" / "bin").mkdir(parents=True)
    (managed / "cmake" / "bin" / exe).write_text("partial", encoding="utf-8")
    (managed / ".cmake.extract").mkdir(parents=True)
    downloads = platform.cache_dir() / "downloads"
    downloads.mkdir(parents=True)
    cache = downloads / "cmake-4.5.2-windows-x86_64.zip"
    cache.write_text("broken", encoding="utf-8")
    unrelated = downloads / "other.zip"
    unrelated.write_text("keep", encoding="utf-8")

    job = Job("toolchain", "test")
    removed = toolchain.cleanup_component("cmake", job, _linux_info())
    assert not (managed / "cmake").exists()
    assert not (managed / ".cmake.extract").exists()
    assert not cache.exists()
    assert unrelated.exists()
    assert any("cmake-4.5.2" in item for item in removed)
    assert any("已清理" in line for line in job.log)

    # Nothing panel-managed left: a second cleanup explains that the system install is untouched.
    job2 = Job("toolchain", "test")
    assert toolchain.cleanup_component("cmake", job2, _linux_info()) == []
    assert any("未发现面板管理" in line for line in job2.log)


def test_install_and_verify_cleans_broken_install_before_reinstalling(monkeypatch):
    from llama_panel.platform import current as current_platform

    managed = current_platform().managed_tools_dir() / "cmake"
    exe = "cmake.exe" if current_platform().exe_suffix() else "cmake"
    (managed / "bin").mkdir(parents=True)
    (managed / "bin" / exe).write_text("bad", encoding="utf-8")

    broken_info = _linux_info(
        tools={
            "git": _tool("/usr/bin/git", "git 2.43"),
            "cmake": {"path": str(managed / "bin" / exe), "version": "", "ok": False, "error": "退出码 126"},
            "gcc": _tool("/usr/bin/gcc", "gcc 13"),
            "g++": _tool("/usr/bin/g++", "g++ 13"),
            "make": _tool("/usr/bin/make", "make 4.4"),
        }
    )
    clean_missing = _linux_info(
        tools={
            "git": _tool("/usr/bin/git", "git 2.43"),
            "gcc": _tool("/usr/bin/gcc", "gcc 13"),
            "g++": _tool("/usr/bin/g++", "g++ 13"),
            "make": _tool("/usr/bin/make", "make 4.4"),
        }
    )
    ready_info = _linux_info(
        tools={
            "git": _tool("/usr/bin/git", "git 2.43"),
            "cmake": _tool("/usr/bin/cmake", "cmake version 4.5.2"),
            "gcc": _tool("/usr/bin/gcc", "gcc 13"),
            "g++": _tool("/usr/bin/g++", "g++ 13"),
            "make": _tool("/usr/bin/make", "make 4.4"),
        }
    )
    responses = [clean_missing, ready_info]
    detect_calls = []

    def fake_detect(force=False):
        detect_calls.append(force)
        return responses.pop(0) if responses else ready_info

    installed_entries = []

    def fake_install(job, entries, info=None):
        installed_entries.append([(entry["id"], entry["state"]) for entry in entries])
        job.add_line("installed cmake")

    monkeypatch.setattr(toolchain, "install_components", fake_install)
    monkeypatch.setattr(toolchain.detect, "detect", fake_detect)
    job = Job("toolchain", "test")
    result = toolchain.install_and_verify(job, ["cmake"], broken_info)
    log = "\n".join(job.log)
    assert not managed.exists()
    assert detect_calls == [True, True]
    assert installed_entries == [[("cmake", "missing")]]
    assert result is ready_info
    assert "先清理残余文件" in log
    assert "已清理 CMake 残余文件" in log
    assert "已就绪" in log


def test_install_and_verify_failure_reports_structured_verify_failure(monkeypatch):
    missing_info = _linux_info(
        tools={
            "git": _tool("/usr/bin/git", "git 2.43"),
            "gcc": _tool("/usr/bin/gcc", "gcc 13"),
            "g++": _tool("/usr/bin/g++", "g++ 13"),
            "make": _tool("/usr/bin/make", "make 4.4"),
        }
    )
    monkeypatch.setattr(toolchain, "install_components", lambda job, entries, info=None: job.add_line("done"))
    monkeypatch.setattr(toolchain.detect, "detect", lambda force=False: missing_info)
    job = Job("toolchain", "test")
    with pytest.raises(toolchain.ToolchainError) as excinfo:
        toolchain.install_and_verify(job, ["cmake"], missing_info)
    assert "清理残余" in str(excinfo.value)
    failed = job.result["verify_failed"]
    assert failed == [{"id": "cmake", "label": "CMake", "detail": "未安装", "state": "missing"}]


def test_rocm_ready_and_broken_status_states():
    tools = {
        "git": _tool("/usr/bin/git", "git version 2.43"),
        "cmake": _tool("/usr/bin/cmake", "cmake version 4.5.2"),
        "gcc": _tool("/usr/bin/gcc", "gcc 13"),
        "g++": _tool("/usr/bin/g++", "g++ 13"),
        "make": _tool("/usr/bin/make", "make 4.4"),
    }
    ready = _linux_info(
        gpus=[{"vendor": "amd", "name": "RX 7900 XTX", "arch": "gfx1100"}],
        rocm={
            "installed": True,
            "detected": True,
            "path": "/opt/rocm-5.7.0",
            "version": "5.7.0",
            "hipcc": "/opt/rocm-5.7.0/bin/hipcc",
            "clang": "/opt/rocm-5.7.0/llvm/bin/clang++",
            "error": "",
        },
        tools=tools,
    )
    entry = {e["id"]: e for e in toolchain.status(ready)}["rocm"]
    assert entry["ok"] is True and entry["state"] == "ready"
    assert entry["detail"] == "/opt/rocm-5.7.0 · ROCm 5.7.0"
    assert "可用性检测通过" in entry["check"]

    broken = dict(ready)
    broken["rocm"] = {
        "installed": False,
        "detected": True,
        "path": "/opt/rocm-5.7.0",
        "version": "",
        "hipcc": "/opt/rocm-5.7.0/bin/hipcc",
        "clang": "",
        "error": "未找到 ROCm clang++ 编译器（HIP SDK 不完整）",
    }
    entry = {e["id"]: e for e in toolchain.status(broken)}["rocm"]
    assert entry["ok"] is False and entry["state"] == "broken"
    assert "clang++" in entry["detail"]
    assert entry["check"] == "可用性检测未通过"
    assert entry["missing_detail"] == "未找到 ROCm clang++ 编译器（HIP SDK 不完整）"


def test_windows_compiler_broken_when_msvc_sdk_or_link_missing():
    info = _windows_info()
    info["tools"] = {
        **info["tools"],
        "msvc": {
            "path": "C:/VS/cl.exe",
            "version": "19.44",
            "install_path": "C:/VS",
            "ok": True,
            "sdk_ok": False,
            "sdk_missing": ["Lib\\10.0.26100.0\\um\\x64\\kernel32.lib"],
            "link_ok": True,
            "mt_ok": True,
        },
    }
    compiler = {e["id"]: e for e in toolchain.status(info)}["compiler"]
    assert compiler["ok"] is False
    assert compiler["state"] == "broken"
    assert "kernel32.lib" in compiler["detail"]
    assert "Windows SDK" in compiler["detail"]
    assert any("kernel32.lib" in problem for problem in compiler["problems"])
    assert [e["id"] for e in toolchain.missing_for_profile({"backend": "cpu"}, info)] == ["compiler"]

    info["tools"]["msvc"] = {
        "path": "C:/VS/cl.exe",
        "version": "19.44",
        "install_path": "C:/VS",
        "ok": True,
        "sdk_ok": True,
        "sdk_missing": [],
        "link_ok": False,
        "mt_ok": True,
    }
    no_link = {e["id"]: e for e in toolchain.status(info)}["compiler"]
    assert no_link["state"] == "broken"
    assert "link.exe" in no_link["detail"]

    # Fixtures without the new probe fields remain ready (legacy snapshots/mocks).
    legacy = _windows_info()
    assert {e["id"]: e for e in toolchain.status(legacy)}["compiler"]["ok"] is True


def test_rocm_status_surfaces_msvc_stl_fallback_and_path():
    base_rocm = {
        "installed": True,
        "detected": True,
        "version": "5.7.0",
        "path": "C:/AMD/ROCm/5.7",
        "hipcc": "C:/AMD/ROCm/5.7/bin/hipcc.bat",
        "clang": "C:/AMD/ROCm/5.7/bin/clang++.exe",
        "clang_major": 17,
        "supports_gfx803": True,
        "compat_stl": "",
        "error": "",
    }
    info = _windows_info(
        gpus=[{"vendor": "amd", "name": "AMD Radeon RX 580", "arch": "gfx803"}],
        rocm=dict(base_rocm),
    )
    entry = {e["id"]: e for e in toolchain.status(info)}["rocm"]
    assert entry["ok"] is True and entry["state"] == "ready"
    assert "Clang 17" in entry["check"]
    assert "gfx803" in entry["check"]
    assert "shim" in entry["check"]
    assert "MSSTL-14.40" in entry["check"]
    assert "MSSTL-14.40" in entry["recommendation"]
    assert entry["problems"] == []

    with_stl = dict(base_rocm, compat_stl="C:/Tools/MSSTL-14.40")
    info_with = _windows_info(
        gpus=[{"vendor": "amd", "name": "AMD Radeon RX 580", "arch": "gfx803"}],
        rocm=with_stl,
    )
    entry_with = {e["id"]: e for e in toolchain.status(info_with)}["rocm"]
    assert entry_with["ok"] is True and entry_with["state"] == "ready"
    assert "C:/Tools/MSSTL-14.40" in entry_with["check"]
    assert "shim" not in entry_with["check"]

    incompatible = _windows_info(
        gpus=[{"vendor": "amd", "name": "AMD Radeon RX 9070 XT", "arch": "gfx1201"}],
        rocm=dict(base_rocm, clang_major=17, compat_stl=""),
    )
    incompatible_entry = {e["id"]: e for e in toolchain.status(incompatible)}["rocm"]
    assert incompatible_entry["state"] == "incompatible"
    assert incompatible_entry["incompatible"] is True
    assert "兼容性检测未通过" in incompatible_entry["check"]
    assert "Clang 17" in incompatible_entry["check"]


def test_linux_vulkan_status_requires_icds_and_matches_probe():
    tools = {
        "git": _tool("/usr/bin/git", "git version 2.43"),
        "cmake": _tool("/usr/bin/cmake", "cmake version 4.5.2"),
        "gcc": _tool("/usr/bin/gcc", "gcc 13"),
        "g++": _tool("/usr/bin/g++", "g++ 13"),
        "make": _tool("/usr/bin/make", "make 4.4"),
    }
    vulkan = {
        "available": True,
        "detected": True,
        "icds": ["radeon_icd.x86_64"],
        "loader": True,
        "headers": True,
        "glslc": "/usr/bin/glslc",
        "glslc_ok": True,
        "glslc_error": "",
    }
    entry = {e["id"]: e for e in toolchain.status(_linux_info(vulkan=dict(vulkan), tools=tools))}["vulkan"]
    assert entry["ok"] is True and entry["state"] == "ready"
    assert "ICD" in entry["check"] and "radeon_icd.x86_64" in entry["check"]

    no_icd = dict(vulkan, available=False, icds=[])
    entry_no_icd = {e["id"]: e for e in toolchain.status(_linux_info(vulkan=no_icd, tools=tools))}["vulkan"]
    assert entry_no_icd["ok"] is False
    assert entry_no_icd["state"] == "broken"
    assert any("ICD" in item for item in entry_no_icd["problems"])
    assert "ICD" in entry_no_icd["detail"]

    # A probe that explicitly reports unavailable stays not-ok even if the other fields exist.
    unavailable = dict(vulkan, available=False)
    entry_unavailable = {e["id"]: e for e in toolchain.status(_linux_info(vulkan=unavailable, tools=tools))}[
        "vulkan"
    ]
    assert entry_unavailable["ok"] is False


def test_detect_disk_info_reports_home_system_and_cwd(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from llama_panel.services import detect

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("SystemDrive", "Z:")

    def fake_usage(path):
        return SimpleNamespace(free=int(42 * 1024**3) if Path(path) == home else int(7 * 1024**3))

    monkeypatch.setattr(detect.shutil, "disk_usage", fake_usage)
    assert detect.disk_free_for(home) == 42.0
    entries = detect.disk_paths()
    kinds = [item["kind"] for item in entries]
    assert kinds[0] == "home" and "system" in kinds and "cwd" in kinds
    assert entries[0]["free_gib"] == 42.0
    assert all(item["free_gib"] >= 0 for item in entries)
    disk = detect.disk_info()
    assert disk["home"]["free_gib"] == 42.0
    assert disk["paths"] == entries

    lines = detect.summary_lines(
        {
            "platform": "windows",
            "cpu": {},
            "gpus": [],
            "rocm": {},
            "cuda": {},
            "vulkan": {},
            "disk_paths": entries,
            "disk_free_gib": 42.0,
        }
    )
    assert any("用户目录" in line and "42.0 GiB" in line for line in lines)
    assert any("当前目录" in line for line in lines)

    class FakePlatform:
        key = "linux"

        def cpu(self):
            return {}

        def gpus(self):
            return []

        def rocm(self):
            return {}

        def cuda(self):
            return {}

        def vulkan(self):
            return {}

        def tools(self):
            return {}

    monkeypatch.setattr(detect, "current_platform", lambda: FakePlatform())
    monkeypatch.setattr(detect, "_CACHE", {"at": 0.0, "info": None})
    info = detect.detect(force=True)
    assert info["disk_free_gib"] == 42.0
    assert info["disk"]["home"]["free_gib"] == 42.0
    assert [item["kind"] for item in info["disk_paths"]][0] == "home"

    monkeypatch.setattr(detect.shutil, "disk_usage", lambda path: (_ for _ in ()).throw(OSError("gone")))
    assert detect.disk_free_for(tmp_path) == 0.0
