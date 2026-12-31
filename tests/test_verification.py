from __future__ import annotations

import os
from pathlib import Path

import pytest

from llama_panel.platform import current
from llama_panel.services import installs, verification

VERSION_OUTPUT = "version: 9.9.9-dev (build 4242, commit abcdef1234)\nbuilt with fake"
ROCM_DEVICES = "Available devices:\n  ROCm0: Fake GPU (8192 MiB, 8000 MiB free)\n"
CPU_DEVICES = "Available devices:\n  CPU: Fake CPU (16 threads)\n"
GOOD_INFERENCE = (
    "system_info: n_threads = 4\n"
    "load_tensors: offloaded 1/1 layers to GPU\n"
    "Hi\n"
    "llama_perf_context_print: prompt eval time = 1.00 ms / 1 tokens\n"
)


def make_install(tmp_path: Path, *, cli: bool = True, server: bool = True) -> Path:
    bindir = tmp_path / "fake-llama" / "bin"
    bindir.mkdir(parents=True, exist_ok=True)
    suffix = current().exe_suffix()
    if cli:
        (bindir / f"llama-cli{suffix}").write_bytes(b"fake-cli")
    if server:
        (bindir / f"llama-server{suffix}").write_bytes(b"fake-server")
    return bindir


def make_model(tmp_path: Path, name: str = "smoke.gguf", content: bytes = b"GGUF" + b"\x00" * 128) -> Path:
    path = tmp_path / name
    path.write_bytes(content)
    return path


def probe_capture_factory(*, version=(0, VERSION_OUTPUT), devices=(0, ROCM_DEVICES)):
    calls: list[dict] = []

    def fake(cmd, cwd=None, env=None, timeout=30):
        calls.append({"cmd": list(cmd), "env": env, "timeout": timeout})
        if "--version" in cmd:
            return version
        if "--list-devices" in cmd:
            return devices
        return (0, "")

    return fake, calls


def record_capture(response):
    calls: list[dict] = []

    def fake(cmd, cwd=None, env=None, timeout=30):
        calls.append({"cmd": list(cmd), "env": env, "timeout": timeout})
        if isinstance(response, BaseException):
            raise response
        return response

    return fake, calls


def test_verify_install_gpu_verified_uses_ngl_99(tmp_path, monkeypatch):
    bindir = make_install(tmp_path)
    model = make_model(tmp_path)
    probe_fake, probe_calls = probe_capture_factory()
    infer_fake, infer_calls = record_capture((0, GOOD_INFERENCE))
    monkeypatch.setattr(installs, "capture", probe_fake)
    monkeypatch.setattr(verification, "capture", infer_fake)

    result = verification.verify_install(bindir, "hip", model_path=model, timeout=33)

    assert result["status"] == "verified"
    assert result["backend"] == "hip"
    assert result["devices"] == [{"id": "ROCm0", "name": "Fake GPU (8192 MiB, 8000 MiB free)"}]
    assert result["model"] == str(model)
    assert result["returncode"] == 0
    assert result["elapsed"] >= 0
    assert "Hi" in result["output_excerpt"]
    assert result["error"] == ""
    assert len(probe_calls) == 2
    assert len(infer_calls) == 1
    call = infer_calls[0]
    assert call["cmd"][0] == str(bindir / ("llama-cli" + current().exe_suffix()))
    assert call["cmd"][1:] == ["-m", str(model), "-p", "Hi", "-n", "1", "-ngl", "99"]
    assert call["timeout"] == 33
    # Optional flags known to be incompatible across versions must not be used.
    for flag in ("-st", "-no-cnv", "--no-warmup"):
        assert flag not in call["cmd"]


def test_verify_install_cpu_uses_ngl_0(tmp_path, monkeypatch):
    bindir = make_install(tmp_path)
    model = make_model(tmp_path)
    probe_fake, _calls = probe_capture_factory(devices=(0, CPU_DEVICES))
    infer_fake, infer_calls = record_capture((0, "Hi\nllama_perf_context_print: eval time = 1.0 ms\n"))
    monkeypatch.setattr(installs, "capture", probe_fake)
    monkeypatch.setattr(verification, "capture", infer_fake)

    result = verification.verify_install(bindir, "cpu", model_path=model)

    assert result["status"] == "verified"
    assert result["backend"] == "cpu"
    assert infer_calls[0]["cmd"][-2:] == ["-ngl", "0"]
    assert "-m" in infer_calls[0]["cmd"]


@pytest.mark.parametrize("backend", ["cuda", "vulkan", "metal"])
def test_verify_install_other_gpu_backends_use_ngl_99(tmp_path, monkeypatch, backend):
    devices_text = {
        "cuda": "Available devices:\n  CUDA0: Fake Nvidia (12288 MiB)\n",
        "vulkan": "Available devices:\n  Vulkan0: Fake Vulkan (8192 MiB)\n",
        "metal": "Available devices:\n  Metal: Apple M1\n",
    }[backend]
    bindir = make_install(tmp_path)
    model = make_model(tmp_path)
    probe_fake, _calls = probe_capture_factory(devices=(0, devices_text))
    infer_fake, infer_calls = record_capture((0, "Hi\nllama_perf_context_print: eval time = 1.0 ms\n"))
    monkeypatch.setattr(installs, "capture", probe_fake)
    monkeypatch.setattr(verification, "capture", infer_fake)

    result = verification.verify_install(bindir, backend, model_path=model)

    assert result["status"] == "verified"
    assert result["backend"] == backend
    assert infer_calls[0]["cmd"][-2:] == ["-ngl", "99"]


def test_verify_install_gpu_backend_with_cpu_devices_fails(tmp_path, monkeypatch):
    bindir = make_install(tmp_path)
    model = make_model(tmp_path)
    probe_fake, _calls = probe_capture_factory(devices=(0, CPU_DEVICES))
    infer_fake, infer_calls = record_capture((0, GOOD_INFERENCE))
    monkeypatch.setattr(installs, "capture", probe_fake)
    monkeypatch.setattr(verification, "capture", infer_fake)

    result = verification.verify_install(bindir, "hip", model_path=model)

    assert result["status"] == "failed"
    assert result["backend"] == "hip"
    assert "期望后端 hip" in result["error"]
    assert infer_calls == []


def test_verify_install_gpu_device_guard_runs_even_if_probe_says_ok(tmp_path, monkeypatch):
    bindir = make_install(tmp_path)
    model = make_model(tmp_path)

    def fake_probe(path, runtime_env=None, expected_backend=None):
        return {
            "ok": True,
            "error": "",
            "errors": [],
            "bindir": str(bindir),
            "devices": [{"id": "CPU", "name": "Fake CPU"}],
            "backend": "hip",
            "detected_backend": "hip",
            "expected_backend": "hip",
        }

    infer_fake, infer_calls = record_capture((0, GOOD_INFERENCE))
    monkeypatch.setattr(installs, "probe", fake_probe)
    monkeypatch.setattr(verification, "capture", infer_fake)

    result = verification.verify_install(bindir, "hip", model_path=model)
    assert result["status"] == "failed"
    assert "GPU 设备" in result["error"]
    assert infer_calls == []

    empty_probe = {
        "ok": True,
        "error": "",
        "errors": [],
        "bindir": str(bindir),
        "devices": [],
        "backend": "hip",
        "detected_backend": "hip",
        "expected_backend": "hip",
    }
    monkeypatch.setattr(installs, "probe", lambda *a, **k: empty_probe)
    result = verification.verify_install(bindir, "hip", model_path=model)
    assert result["status"] == "failed"
    assert "GPU 设备" in result["error"]
    assert infer_calls == []


def test_verify_install_probe_failure_returns_failed(tmp_path, monkeypatch):
    bindir = make_install(tmp_path)
    model = make_model(tmp_path)
    probe_fake, _calls = probe_capture_factory(version=(1, "llama-cli: boom"))
    infer_fake, infer_calls = record_capture((0, GOOD_INFERENCE))
    monkeypatch.setattr(installs, "capture", probe_fake)
    monkeypatch.setattr(verification, "capture", infer_fake)

    result = verification.verify_install(bindir, "hip", model_path=model)

    assert result["status"] == "failed"
    assert result["returncode"] is None
    assert "退出码 1" in result["error"]
    assert result["model"] == ""
    assert infer_calls == []


def test_verify_install_missing_model_returns_unverified(tmp_path, monkeypatch):
    bindir = make_install(tmp_path)
    monkeypatch.setattr(verification, "PACKAGE_SMOKE_MODEL", tmp_path / "missing-smoke.gguf")
    monkeypatch.delenv(verification.SMOKE_MODEL_ENV, raising=False)
    probe_fake, _calls = probe_capture_factory()
    infer_fake, infer_calls = record_capture((0, GOOD_INFERENCE))
    monkeypatch.setattr(installs, "capture", probe_fake)
    monkeypatch.setattr(verification, "capture", infer_fake)

    result = verification.verify_install(bindir, "hip")

    assert result["status"] == "unverified"
    assert result["model"] == ""
    assert result["returncode"] is None
    assert result["error"]
    assert verification.SMOKE_MODEL_ENV in result["error"]
    assert "smoke" in result["error"]
    assert infer_calls == []
    assert verification.verification_summary(result).startswith("未验证")


def test_verify_install_empty_model_file_returns_unverified(tmp_path, monkeypatch):
    bindir = make_install(tmp_path)
    empty = make_model(tmp_path, "empty.gguf", b"")
    monkeypatch.setattr(verification, "PACKAGE_SMOKE_MODEL", tmp_path / "missing-smoke.gguf")
    monkeypatch.delenv(verification.SMOKE_MODEL_ENV, raising=False)
    probe_fake, _calls = probe_capture_factory()
    infer_fake, infer_calls = record_capture((0, GOOD_INFERENCE))
    monkeypatch.setattr(installs, "capture", probe_fake)
    monkeypatch.setattr(verification, "capture", infer_fake)

    result = verification.verify_install(bindir, "cpu", model_path=empty)

    assert result["status"] == "unverified"
    assert "为空" in result["error"]
    assert infer_calls == []


def test_verify_install_uses_env_model_and_explicit_overrides_env(tmp_path, monkeypatch):
    bindir = make_install(tmp_path)
    env_model = make_model(tmp_path, "env-smoke.gguf")
    explicit = make_model(tmp_path, "explicit-smoke.gguf")
    monkeypatch.setattr(verification, "PACKAGE_SMOKE_MODEL", tmp_path / "missing-smoke.gguf")
    monkeypatch.setenv(verification.SMOKE_MODEL_ENV, str(env_model))
    probe_fake, _calls = probe_capture_factory()
    infer_fake, infer_calls = record_capture((0, GOOD_INFERENCE))
    monkeypatch.setattr(installs, "capture", probe_fake)
    monkeypatch.setattr(verification, "capture", infer_fake)

    result = verification.verify_install(bindir, "hip")
    assert result["status"] == "verified"
    assert result["model"] == str(env_model)
    assert infer_calls[0]["cmd"][2] == str(env_model)

    result = verification.verify_install(bindir, "hip", model_path=explicit)
    assert result["status"] == "verified"
    assert result["model"] == str(explicit)
    assert infer_calls[1]["cmd"][2] == str(explicit)


@pytest.mark.parametrize(
    ("response", "expected_error"),
    [
        ((1, "some log line\n"), "退出码 1"),
        ((124, "超时：llama-cli ..."), "超时"),
        ((126, "cannot execute"), "启动失败"),
        ((0, ""), "无输出"),
        ((0, "ggml_cuda_init: CUDA error: no kernel image is available\n"), "错误关键字"),
        ((0, "Hi\nfatal: broken\n"), "错误关键字"),
        ((0, "usage: llama-cli [options]\n  -m FNAME model path\n"), "usage/help"),
        ((0, "llama_model_loader: loaded meta data\nsystem_info: avx = 1\n"), "生成内容"),
        (
            (0, "load_tensors: offloaded 0/1 layers to GPU\nHi\nllama_perf_context_print: eval time\n"),
            "offloaded 0",
        ),
    ],
    ids=[
        "nonzero",
        "timeout",
        "startup",
        "empty-output",
        "error-keyword",
        "fatal-keyword",
        "usage-only",
        "logs-only",
        "gpu-not-offloaded",
    ],
)
def test_verify_install_inference_failures(tmp_path, monkeypatch, response, expected_error):
    bindir = make_install(tmp_path)
    model = make_model(tmp_path)
    probe_fake, _calls = probe_capture_factory()
    infer_fake, infer_calls = record_capture(response)
    monkeypatch.setattr(installs, "capture", probe_fake)
    monkeypatch.setattr(verification, "capture", infer_fake)

    result = verification.verify_install(bindir, "hip", model_path=model)

    assert result["status"] == "failed"
    assert expected_error in result["error"]
    assert result["returncode"] == response[0]
    assert len(infer_calls) == 1


def test_verify_install_inference_oserror_fails(tmp_path, monkeypatch):
    bindir = make_install(tmp_path)
    model = make_model(tmp_path)
    probe_fake, _calls = probe_capture_factory()
    infer_fake, _calls = record_capture(OSError("cannot execute llama-cli"))
    monkeypatch.setattr(installs, "capture", probe_fake)
    monkeypatch.setattr(verification, "capture", infer_fake)

    result = verification.verify_install(bindir, "hip", model_path=model)
    assert result["status"] == "failed"
    assert result["returncode"] == 126
    assert "启动失败" in result["error"]


def test_verify_install_missing_cli_fails(tmp_path, monkeypatch):
    bindir = make_install(tmp_path, cli=False, server=True)
    model = make_model(tmp_path)
    probe_fake, _calls = probe_capture_factory()
    infer_fake, infer_calls = record_capture((0, GOOD_INFERENCE))
    monkeypatch.setattr(installs, "capture", probe_fake)
    monkeypatch.setattr(verification, "capture", infer_fake)

    result = verification.verify_install(bindir, "hip", model_path=model)
    assert result["status"] == "failed"
    assert "llama-cli" in result["error"]
    assert infer_calls == []


def test_verify_install_applies_manifest_runtime_paths_and_env(tmp_path, monkeypatch):
    bindir = make_install(tmp_path)
    model = make_model(tmp_path)
    rocm_bin = tmp_path / "rocm" / "bin"
    extra_lib = tmp_path / "extra" / "lib"
    installs.write_manifest(
        bindir,
        {
            "backend": "hip",
            "runtime_env": {"HSA_OVERRIDE_GFX_VERSION": "8.0.3", "MANIFEST_ONLY": "1"},
            "runtime_paths": [str(rocm_bin)],
            "runtime_env_paths": {"LP_TEST_VERIFY_PATH": str(extra_lib)},
        },
    )
    probe_fake, probe_calls = probe_capture_factory()
    infer_fake, infer_calls = record_capture((0, GOOD_INFERENCE))
    monkeypatch.setattr(installs, "capture", probe_fake)
    monkeypatch.setattr(verification, "capture", infer_fake)
    monkeypatch.delenv("LP_TEST_VERIFY_PATH", raising=False)

    result = verification.verify_install(
        bindir,
        "",
        model_path=model,
        runtime_env={"EXTRA_FLAG": "yes", "MANIFEST_ONLY": "override"},
    )

    assert result["status"] == "verified"
    assert result["backend"] == "hip"
    probe_env = probe_calls[0]["env"]
    assert probe_env["HSA_OVERRIDE_GFX_VERSION"] == "8.0.3"
    assert probe_env["EXTRA_FLAG"] == "yes"
    assert probe_env["MANIFEST_ONLY"] == "override"

    infer_env = infer_calls[0]["env"]
    lib_var = current().lib_env_var()
    assert str(rocm_bin) in infer_env[lib_var].split(os.pathsep)
    assert infer_env[lib_var].split(os.pathsep)[0] == str(rocm_bin)
    assert infer_env["LP_TEST_VERIFY_PATH"] == str(extra_lib)
    assert infer_env["HSA_OVERRIDE_GFX_VERSION"] == "8.0.3"
    assert infer_env["MANIFEST_ONLY"] == "override"


def test_verify_install_output_excerpt_is_truncated_and_redacted(tmp_path, monkeypatch):
    bindir = make_install(tmp_path)
    model = make_model(tmp_path)
    payload = (
        "Authorization: Bearer secret-token\n"
        "api_key=supersecret\n"
        "https://user:pass@example.com/path\n"
        + ("x" * 4000)
        + "\nHi\nllama_perf_context_print: eval time = 1.0 ms\n"
    )
    probe_fake, _calls = probe_capture_factory()
    infer_fake, _calls = record_capture((0, payload))
    monkeypatch.setattr(installs, "capture", probe_fake)
    monkeypatch.setattr(verification, "capture", infer_fake)

    result = verification.verify_install(bindir, "hip", model_path=model)

    assert result["status"] == "verified"
    excerpt = result["output_excerpt"]
    assert len(excerpt) <= verification.MAX_EXCERPT_CHARS
    assert "已截断" in excerpt
    assert "secret-token" not in excerpt
    assert "supersecret" not in excerpt
    assert "user:pass@" not in excerpt
    assert "***" in excerpt


def test_verification_summary_variants():
    assert verification.verification_summary(None) == "尚未验证"
    verified = verification.verification_summary(
        {"status": "verified", "backend": "hip", "model": "/tmp/smoke.gguf", "elapsed": 1.25, "error": ""}
    )
    assert "验证通过" in verified and "hip" in verified and "smoke.gguf" in verified
    failed = verification.verification_summary({"status": "failed", "backend": "cuda", "error": "boom"})
    assert "验证失败" in failed and "cuda" in failed and "boom" in failed
    unverified = verification.verification_summary(
        {"status": "unverified", "backend": "cpu", "error": "缺模型"}
    )
    assert "未验证" in unverified and "缺模型" in unverified
    unknown = verification.verification_summary({"status": "weird", "backend": "cpu"})
    assert "weird" in unknown
