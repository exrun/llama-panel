from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from llama_panel.platform import current
from llama_panel.services import config, installs

VERSION_OUTPUT = "version: 9.9.9-dev (build 4242, commit abcdef1234)\nbuilt with fake"
ROCM_DEVICES = "Available devices:\n  ROCm0: Fake GPU (8192 MiB, 8000 MiB free)\n"
CPU_DEVICES = "Available devices:\n  CPU: Fake CPU (16 threads)\n"

FAKE_CLI = """#!/bin/sh
if [ "$1" = "--version" ]; then
  echo "version: 9.9.9-dev (build 4242, commit abcdef1234)"
  exit 0
fi
exit 0
"""

FAKE_SERVER = """#!/bin/sh
if [ "$1" = "--list-devices" ]; then
  echo "Available devices:"
  echo "  ROCm0: Fake GPU (8192 MiB, 8000 MiB free)"
  exit 0
fi
exit 0
"""


def make_fake_binaries(tmp_path: Path, *, cli: bool = True, server: bool = True) -> Path:
    """Create empty placeholder binaries; capture is monkeypatched in cross-platform tests."""
    bindir = tmp_path / "fake-llama" / "bin"
    bindir.mkdir(parents=True, exist_ok=True)
    if cli:
        installs._bin(bindir, "llama-cli").write_bytes(b"fake-cli")
    if server:
        installs._bin(bindir, "llama-server").write_bytes(b"fake-server")
    return bindir


def make_fake_install(tmp_path: Path) -> Path:
    """POSIX shell-script install used by the real-capture integration test."""
    bindir = tmp_path / "fake-llama" / "bin"
    bindir.mkdir(parents=True)
    cli = bindir / "llama-cli"
    srv = bindir / "llama-server"
    cli.write_text(FAKE_CLI, encoding="utf-8")
    srv.write_text(FAKE_SERVER, encoding="utf-8")
    cli.chmod(0o755)
    srv.chmod(0o755)
    return bindir


def fake_capture_factory(
    *,
    version=(0, VERSION_OUTPUT),
    devices=(0, ROCM_DEVICES),
):
    calls: list[dict] = []

    def fake(cmd, cwd=None, env=None, timeout=30):
        calls.append({"cmd": list(cmd), "env": env, "timeout": timeout})
        if "--version" in cmd:
            response = version
        elif "--list-devices" in cmd:
            response = devices
        else:
            response = (0, "")
        if isinstance(response, BaseException):
            raise response
        if callable(response):
            return response(cmd, env, timeout)
        return response

    return fake, calls


def test_find_bindir_supports_bin_subdir(tmp_path):
    bindir = make_fake_binaries(tmp_path)
    assert installs.find_bindir(tmp_path / "fake-llama") == bindir
    assert installs.find_bindir(tmp_path) is None


def test_probe_reads_version_devices_and_backend(tmp_path, monkeypatch):
    bindir = make_fake_binaries(tmp_path)
    fake, calls = fake_capture_factory()
    monkeypatch.setattr(installs, "capture", fake)

    result = installs.probe(bindir)
    assert result["ok"] is True
    assert result["error"] == ""
    assert result["errors"] == []
    assert result["bindir"] == str(bindir)
    assert "build 4242" in result["version_line"]
    assert result["commit"] == "abcdef1234"
    assert result["backend"] == "hip"
    assert result["detected_backend"] == "hip"
    assert result["expected_backend"] == ""
    assert result["devices"] == [{"id": "ROCm0", "name": "Fake GPU (8192 MiB, 8000 MiB free)"}]
    assert result["rc_version"] == 0
    assert result["rc_devices"] == 0
    device_calls = [call for call in calls if "--list-devices" in call["cmd"]]
    assert device_calls and device_calls[0]["timeout"] >= 30
    assert len(calls) == 2


def test_probe_missing_binaries(tmp_path):
    result = installs.probe(tmp_path)
    assert result["ok"] is False
    assert "error" in result and result["error"]
    assert result["errors"]
    assert result["devices"] == []

    missing = installs.probe(tmp_path / "does-not-exist")
    assert missing["ok"] is False
    assert "目录不存在" in missing["error"]


def test_probe_version_nonzero_exit_records_error(tmp_path, monkeypatch):
    bindir = make_fake_binaries(tmp_path)
    fake, calls = fake_capture_factory(version=(2, "llama-cli: boom"))
    monkeypatch.setattr(installs, "capture", fake)

    result = installs.probe(bindir)
    assert result["ok"] is False
    assert result["rc_version"] == 2
    assert result["rc_devices"] is None
    assert "退出码 2" in result["error"]
    assert "boom" in result["error"]
    assert result["detected_backend"] == ""
    assert len(calls) == 1


def test_probe_version_timeout_records_error(tmp_path, monkeypatch):
    bindir = make_fake_binaries(tmp_path)
    fake, _calls = fake_capture_factory(version=(124, "超时：llama-cli --version"))
    monkeypatch.setattr(installs, "capture", fake)

    result = installs.probe(bindir)
    assert result["ok"] is False
    assert result["rc_version"] == 124
    assert "超时" in result["error"]


def test_probe_version_oserror_records_start_failure(tmp_path, monkeypatch):
    bindir = make_fake_binaries(tmp_path)
    fake, _calls = fake_capture_factory(version=OSError("cannot execute"))
    monkeypatch.setattr(installs, "capture", fake)

    result = installs.probe(bindir)
    assert result["ok"] is False
    assert result["rc_version"] == 126
    assert "启动失败" in result["error"]
    assert "cannot execute" in result["error"]


@pytest.mark.parametrize(
    "version_output",
    ["", "hello world\n", "version: 9.9.9-dev\n"],
    ids=["empty", "unparseable", "missing-commit"],
)
def test_probe_version_parse_failures_record_error(tmp_path, monkeypatch, version_output):
    bindir = make_fake_binaries(tmp_path)
    fake, _calls = fake_capture_factory(version=(0, version_output), devices=(0, CPU_DEVICES))
    monkeypatch.setattr(installs, "capture", fake)

    result = installs.probe(bindir, expected_backend="cpu")
    assert result["ok"] is False
    assert result["error"]
    assert result["rc_version"] == 0


def test_probe_parses_new_style_commit_in_parentheses(tmp_path, monkeypatch):
    bindir = make_fake_binaries(tmp_path)
    version = "version: 6478 (abcdef123)\nbuilt with cc 13.3"
    fake, _calls = fake_capture_factory(version=(0, version), devices=(0, ROCM_DEVICES))
    monkeypatch.setattr(installs, "capture", fake)

    result = installs.probe(bindir)
    assert result["ok"] is True
    assert result["commit"] == "abcdef123"
    assert result["version_line"].startswith("version: 6478")


def test_probe_devices_failure_records_error(tmp_path, monkeypatch):
    bindir = make_fake_binaries(tmp_path)
    fake, _calls = fake_capture_factory(devices=(2, "invalid argument --list-devices"))
    monkeypatch.setattr(installs, "capture", fake)

    result = installs.probe(bindir)
    assert result["ok"] is False
    assert result["rc_version"] == 0
    assert result["rc_devices"] == 2
    assert "list-devices" in result["error"]
    assert "退出码 2" in result["error"]
    assert result["devices"] == []
    assert result["detected_backend"] == ""


def test_probe_devices_timeout_records_error(tmp_path, monkeypatch):
    bindir = make_fake_binaries(tmp_path)
    fake, _calls = fake_capture_factory(devices=(124, "超时：llama-server --list-devices"))
    monkeypatch.setattr(installs, "capture", fake)

    result = installs.probe(bindir)
    assert result["ok"] is False
    assert result["rc_devices"] == 124
    assert "超时" in result["error"]


def test_probe_expected_gpu_backend_with_cpu_devices_fails(tmp_path, monkeypatch):
    bindir = make_fake_binaries(tmp_path)
    fake, _calls = fake_capture_factory(devices=(0, CPU_DEVICES))
    monkeypatch.setattr(installs, "capture", fake)

    result = installs.probe(bindir, expected_backend="hip")
    assert result["ok"] is False
    assert result["detected_backend"] == "cpu"
    assert result["expected_backend"] == "hip"
    assert result["backend"] == "cpu"
    assert "期望后端 hip" in result["error"]
    assert result["devices"] == [{"id": "CPU", "name": "Fake CPU (16 threads)"}]


def test_probe_expected_gpu_backend_with_matching_device_succeeds(tmp_path, monkeypatch):
    bindir = make_fake_binaries(tmp_path)
    fake, _calls = fake_capture_factory(devices=(0, ROCM_DEVICES))
    monkeypatch.setattr(installs, "capture", fake)

    result = installs.probe(bindir, expected_backend="rocm")
    assert result["ok"] is True
    assert result["expected_backend"] == "hip"
    assert result["detected_backend"] == "hip"
    assert result["backend"] == "hip"


@pytest.mark.parametrize(
    ("devices_text", "expected_backend", "device_id"),
    [
        ("Available devices:\n  CUDA0: Fake Nvidia (12288 MiB)\n", "cuda", "CUDA0"),
        ("Available devices:\n  Vulkan0: Fake Vulkan (8192 MiB)\n", "vulkan", "Vulkan0"),
        ("Available devices:\n  Metal: Apple M1\n", "metal", "Metal"),
        ("Available devices:\n  MTL0: Apple M2\n", "metal", "MTL0"),
    ],
)
def test_probe_backend_detection_variants(tmp_path, monkeypatch, devices_text, expected_backend, device_id):
    bindir = make_fake_binaries(tmp_path)
    fake, _calls = fake_capture_factory(devices=(0, devices_text))
    monkeypatch.setattr(installs, "capture", fake)

    result = installs.probe(bindir, expected_backend=expected_backend)
    assert result["ok"] is True
    assert result["backend"] == expected_backend
    assert result["detected_backend"] == expected_backend
    assert result["devices"][0]["id"] == device_id


def test_probe_missing_server_does_not_fabricate_devices(tmp_path, monkeypatch):
    bindir = make_fake_binaries(tmp_path, server=False)
    fake, _calls = fake_capture_factory()
    monkeypatch.setattr(installs, "capture", fake)

    plain = installs.probe(bindir)
    assert plain["ok"] is True
    assert plain["devices"] == []
    assert plain["detected_backend"] == ""
    assert plain["rc_devices"] is None
    assert plain["warnings"]

    gpu = installs.probe(bindir, expected_backend="hip")
    assert gpu["ok"] is False
    assert gpu["backend"] == "hip"
    assert gpu["detected_backend"] == ""
    assert "llama-server" in gpu["error"]
    assert "期望后端 hip" in gpu["error"]


def test_import_directory_registers_and_validates(tmp_path, monkeypatch):
    bindir = make_fake_binaries(tmp_path)
    fake, _calls = fake_capture_factory()
    monkeypatch.setattr(installs, "capture", fake)
    cfg = config.Config(tmp_path / "config.json")
    install = installs.import_directory(cfg, str(bindir), "Imported")
    assert install["kind"] == "imported"
    assert install["name"] == "Imported"
    assert install["managed"] is False
    assert cfg.settings["default_install"] == install["id"]
    assert installs.valid(install) is True
    assert installs.bin_path(install, "server").name == "llama-server" + current().exe_suffix()
    assert installs.bin_path(install, "cli").name == "llama-cli" + current().exe_suffix()

    env = installs.env_for(install)
    assert str(bindir) in env[current().lib_env_var()]


def test_remove_imported_install_keeps_files(tmp_path, monkeypatch):
    bindir = make_fake_binaries(tmp_path)
    fake, _calls = fake_capture_factory()
    monkeypatch.setattr(installs, "capture", fake)
    cfg = config.Config(tmp_path / "config.json")
    install = installs.import_directory(cfg, str(bindir))
    installs.remove(cfg, install)
    assert cfg.installs == []
    assert bindir.exists()


@pytest.mark.skipif(sys.platform == "win32", reason="fixture uses POSIX shell scripts")
def test_probe_real_posix_shell_scripts(tmp_path):
    bindir = make_fake_install(tmp_path)
    result = installs.probe(bindir)
    assert result["ok"] is True
    assert result["bindir"] == str(bindir)
    assert "build 4242" in result["version_line"]
    assert result["commit"] == "abcdef1234"
    assert result["backend"] == "hip"
    assert result["devices"] == [{"id": "ROCm0", "name": "Fake GPU (8192 MiB, 8000 MiB free)"}]


def test_env_for_prepends_runtime_paths_list(tmp_path, monkeypatch):
    bindir = make_fake_binaries(tmp_path)
    rocm_bin = tmp_path / "rocm" / "bin"
    rocm_lib = tmp_path / "rocm" / "lib"
    var = current().lib_env_var()
    monkeypatch.setenv(var, "C:/existing" if os.name == "nt" else "/existing")

    env = installs.env_for(
        {
            "path": str(tmp_path / "fake-llama"),
            "bindir": str(bindir),
            "runtime_paths": [str(rocm_bin), str(rocm_lib), str(rocm_bin)],
        }
    )
    parts = env[var].split(os.pathsep)
    assert parts[:3] == [str(rocm_bin), str(rocm_lib), str(bindir)]
    assert parts.count(str(rocm_bin)) == 1
    assert parts[-1] == ("C:/existing" if os.name == "nt" else "/existing")


def test_env_for_prepends_runtime_paths_dict_and_runtime_env_paths(tmp_path, monkeypatch):
    bindir = make_fake_binaries(tmp_path)
    custom_a = tmp_path / "custom-a"
    custom_b = tmp_path / "custom-b"
    path_dir = tmp_path / "path-dir"
    monkeypatch.delenv("LP_TEST_RUNTIME_PATH", raising=False)
    monkeypatch.setenv("PATH", "/usr/bin" if os.name != "nt" else str(tmp_path / "system"))

    env = installs.env_for(
        {
            "path": str(tmp_path / "fake-llama"),
            "bindir": str(bindir),
            "runtime_env": {"HSA_OVERRIDE_GFX_VERSION": "8.0.3"},
            "runtime_paths": {"LP_TEST_RUNTIME_PATH": [str(custom_a), str(custom_b)]},
            "runtime_env_paths": {"LP_TEST_RUNTIME_PATH": str(custom_b), "PATH": str(path_dir)},
        }
    )
    assert env["LP_TEST_RUNTIME_PATH"].split(os.pathsep) == [str(custom_a), str(custom_b)]
    assert env["PATH"].split(os.pathsep)[0] == str(path_dir)
    assert env["HSA_OVERRIDE_GFX_VERSION"] == "8.0.3"


def test_env_for_legacy_manifest_without_runtime_paths(tmp_path):
    bindir = make_fake_binaries(tmp_path)
    env = installs.env_for(
        {
            "path": str(tmp_path / "fake-llama"),
            "bindir": str(bindir),
            "runtime_env": {"HSA_OVERRIDE_GFX_VERSION": "8.0.3"},
        }
    )
    assert env["HSA_OVERRIDE_GFX_VERSION"] == "8.0.3"
    assert str(bindir) in env[current().lib_env_var()]


def test_runtime_paths_for_helper_collects_backend_dirs(tmp_path):
    rocm_root = tmp_path / "ROCm" / "6.2"
    cuda_root = tmp_path / "CUDA"
    info = {
        "rocm": {"path": str(rocm_root)},
        "cuda": {"nvcc": str(cuda_root / "bin" / ("nvcc.exe" if os.name == "nt" else "nvcc"))},
    }

    hip_paths = installs.runtime_paths_for("hip", info)
    assert str(Path(rocm_root) / "bin") in hip_paths
    if current().key != "windows":
        assert str(Path(rocm_root) / "lib") in hip_paths

    cuda_paths = installs.runtime_paths_for("cuda", info)
    assert str(Path(cuda_root) / "bin") in cuda_paths
    if current().key != "windows":
        assert str(Path(cuda_root) / "lib64") in cuda_paths

    assert installs.runtime_paths_for("cpu", info) == []

    linux_vulkan = installs.runtime_paths_for(
        "vulkan", {"platform": "linux", "vulkan": {"sdk": str(tmp_path / "vksdk")}}
    )
    assert str(tmp_path / "vksdk" / "bin") in linux_vulkan
    assert str(tmp_path / "vksdk" / "lib") in linux_vulkan
    windows_vulkan = installs.runtime_paths_for(
        "vulkan", {"platform": "windows", "vulkan": {"sdk": str(tmp_path / "vksdk")}}
    )
    assert windows_vulkan == [str(tmp_path / "vksdk" / "Bin")]
