from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "llama_panel" / "data" / "hip_legacy_compile.py"
_spec = importlib.util.spec_from_file_location("hip_legacy_compile", SCRIPT)
hip_legacy_compile = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(hip_legacy_compile)


def _sample_asm(user_offsets: tuple[int, ...], hidden_offsets: tuple[int, ...]) -> str:
    args = []
    for off in user_offsets:
        args.append(f"        - .offset:         {off}\n          .value_kind:     global_buffer\n")
    for off in hidden_offsets:
        args.append(f"        - .offset:         {off}\n          .value_kind:     hidden_group_size_x\n")
    return (
        "\t.text\n"
        "_Z3k3vPKfPfi:\n"
        "\ts_load_dword s0, s[4:5], 0x24\n"
        "\ts_load_dword s1, s[4:5], 0x10\n"
        "\t.amdhsa_kernel _Z3k3vPKfPfi\n"
        "\t\t.amdhsa_kernarg_size 280\n"
        "\t.end_amdhsa_kernel\n"
        "\t.amdgpu_metadata\n"
        "amdhsa.kernels:\n"
        "  - .args:\n" + "".join(args) + "    .kernarg_segment_size: 280\n"
        "    .name:           _Z3k3vPKfPfi\n"
        "amdhsa.version:\n"
        "  - 1\n"
        "  - 2\n"
        "\t.end_amdgpu_metadata\n"
    )


def test_patch_asm_pads_hidden_args_to_16_bytes():
    text, count = hip_legacy_compile.patch_asm_text(_sample_asm((0, 8, 16), (24, 28)))
    assert count == 1
    assert ".offset:         32\n" in text
    assert ".offset:         36\n" in text
    assert ".kernarg_segment_size: 288\n" in text
    assert ".amdhsa_kernarg_size 288\n" in text
    assert "s_load_dword s0, s[4:5], 0x2c\n" in text
    assert "s_load_dword s1, s[4:5], 0x10\n" in text  # user arg unchanged


def test_patch_asm_shifts_hidden_arg_base_pointer_add():
    text = _sample_asm((0, 8, 16), (24, 28))
    text = text.replace(
        "\ts_load_dword s1, s[4:5], 0x10\n",
        "\ts_add_u32 s2, s4, 0x18\n"
        "\ts_addc_u32 s3, s5, 0\n"
        "\ts_add_u32 s6, s4, 0x10\n"
        "\ts_load_dword s1, s[4:5], 0x10\n",
    )
    patched, count = hip_legacy_compile.patch_asm_text(text)
    assert count == 1
    assert "\ts_add_u32 s2, s4, 0x20\n" in patched
    assert "\ts_addc_u32 s3, s5, 0\n" in patched
    assert "\ts_add_u32 s6, s4, 0x10\n" in patched  # user arg offset unchanged


def test_patch_asm_leaves_even_slot_kernels_alone():
    original = _sample_asm((0, 8, 16, 20), (32, 36))
    text, count = hip_legacy_compile.patch_asm_text(original)
    assert count == 0
    assert text == original


def test_patch_asm_splits_wide_load_crossing_user_hidden_boundary():
    text = _sample_asm((0, 8, 16), (24, 28))
    text = text.replace(
        "\ts_load_dword s1, s[4:5], 0x10\n",
        "\ts_load_dword s1, s[4:5], 0x10\n\ts_load_dwordx4 s[8:11], s[4:5], 0x10\n",
    )
    patched, count = hip_legacy_compile.patch_asm_text(text)
    assert count == 1
    assert "\ts_load_dword s8, s[4:5], 0x10\n" in patched
    assert "\ts_load_dword s9, s[4:5], 0x14\n" in patched
    assert "\ts_load_dword s10, s[4:5], 0x20\n" in patched
    assert "\ts_load_dword s11, s[4:5], 0x24\n" in patched
    assert "s_load_dwordx4" not in patched


def test_offload_arch_supports_separated_and_equals_forms():
    assert hip_legacy_compile._offload_arch(["--offload-arch=gfx803"]) == "gfx803"
    assert hip_legacy_compile._offload_arch(["a", "--offload-arch", "gfx803", "b"]) == "gfx803"
    for arch_args in (["--offload-arch=gfx803"], ["--offload-arch", "gfx803"]):
        base, dep, output = hip_legacy_compile._strip_compile_args(
            [*arch_args, "-c", "kernel.cu", "-o", "kernel.o", "-DFOO=1"], "kernel.cu"
        )
        assert base == ["-DFOO=1"]
        assert dep == []
        assert output == "kernel.o"
        assert "gfx803" not in base


def test_expand_response_files_handles_quotes_and_nested_files(tmp_path):
    inner = tmp_path / "inner.rsp"
    inner.write_text('-DNAME="hello world" --offload-arch=gfx803\n', encoding="utf-8")
    outer = tmp_path / "outer.rsp"
    outer.write_text(
        f'-x hip @"{(tmp_path / "inner.rsp").as_posix()}" '
        '-c "C:/path with space/kernel.cu" -o "out dir/kernel.o" --label \'single quoted\'\n',
        encoding="utf-8",
    )
    args = hip_legacy_compile.expand_response_files([f"@{outer}", "--extra"])
    assert "-DNAME=hello world" in args
    assert "--offload-arch=gfx803" in args
    assert "C:/path with space/kernel.cu" in args
    assert "out dir/kernel.o" in args
    assert "single quoted" in args
    assert args[-1] == "--extra"


def test_expand_response_files_missing_file_raises(tmp_path):
    with pytest.raises(hip_legacy_compile.ResponseFileError):
        hip_legacy_compile.expand_response_files([f"@{tmp_path / 'missing.rsp'}"])


def test_main_expands_response_file_for_separated_arch(tmp_path, monkeypatch):
    kernel = tmp_path / "kernel.cu"
    kernel.write_text("//", encoding="utf-8")
    rsp = tmp_path / "compile.rsp"
    rsp.write_text(f'--offload-arch gfx803 -c "{kernel.as_posix()}" -o out.o\n', encoding="utf-8")
    seen = {}

    def fake_compile(compiler, args, source):
        seen.update(compiler=compiler, args=list(args), source=source)
        return 0

    monkeypatch.setattr(hip_legacy_compile, "compile_hip", fake_compile)
    rc = hip_legacy_compile.main(["launcher", "clang++", f"@{rsp}"])
    assert rc == 0
    assert seen["compiler"] == "clang++"
    assert seen["source"] == kernel.as_posix()
    assert "--offload-arch" in seen["args"]


def test_run_timeout_is_configurable_and_reports_context(monkeypatch):
    monkeypatch.setenv("LP_HIP_LEGACY_TIMEOUT", "0.2")
    with pytest.raises(hip_legacy_compile.HipLegacyError) as excinfo:
        hip_legacy_compile._run(
            [sys.executable, "-c", "import time; time.sleep(5)"],
            "device assembly",
            source="C:/src/kernel.cu",
            arch="gfx803",
        )
    message = str(excinfo.value)
    assert "timed out" in message
    assert "source=C:/src/kernel.cu" in message
    assert "step=device assembly" in message
    assert "arch=gfx803" in message


def test_main_error_context_includes_source_step_and_arch(tmp_path, capsys):
    source = tmp_path / "kernel.cu"
    source.write_text("//", encoding="utf-8")
    missing = tmp_path / "missing-clang++.exe"
    rc = hip_legacy_compile.main(
        [
            "launcher",
            str(missing),
            "--offload-arch",
            "gfx803",
            "-c",
            str(source),
            "-o",
            str(tmp_path / "kernel.o"),
        ]
    )
    err = capsys.readouterr().err
    assert rc == 1
    assert "step=device assembly" in err
    assert f"source={source}" in err
    assert "arch=gfx803" in err


def test_main_missing_response_file_reports_context(tmp_path, capsys):
    rc = hip_legacy_compile.main(["launcher", "clang++", f"@{tmp_path / 'missing.rsp'}"])
    err = capsys.readouterr().err
    assert rc == 1
    assert "response file" in err
    assert "step=response file" in err


def _fake_patched_run(calls):
    def fake_run(cmd, label, *, source="", arch=""):
        calls.append((label, list(cmd), source, arch))
        if label == "device assembly":
            Path(cmd[cmd.index("-o") + 1]).write_text(_sample_asm((0, 8, 16), (24, 28)), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    return fake_run


def test_compile_hip_patched_stdout_clean_and_stderr_log_optional(tmp_path, monkeypatch, capsys):
    source = tmp_path / "kernel.cu"
    source.write_text("//", encoding="utf-8")
    output = tmp_path / "kernel.o"
    args = ["--offload-arch", "gfx803", "-x", "hip", "-c", str(source), "-o", str(output)]

    def unexpected_passthrough(*args, **kwargs):
        raise AssertionError("patched compile must not fall back to passthrough")

    monkeypatch.setattr(hip_legacy_compile, "_passthrough", unexpected_passthrough)
    monkeypatch.delenv("LP_HIP_LEGACY_LOG", raising=False)
    quiet_calls = []
    monkeypatch.setattr(hip_legacy_compile, "_run", _fake_patched_run(quiet_calls))
    rc = hip_legacy_compile.compile_hip("clang++", args, str(source))
    captured = capsys.readouterr()
    assert rc == 0
    assert captured.out == ""
    assert captured.err == ""
    assert [call[0] for call in quiet_calls] == [
        "device assembly",
        "assemble",
        "device link",
        "bundle",
        "host compile",
    ]
    assert all(call[2] == str(source) and call[3] == "gfx803" for call in quiet_calls)
    device_cmd = quiet_calls[0][1]
    assert "--offload-arch" not in device_cmd
    assert device_cmd.count("--offload-arch=gfx803") == 1
    host_cmd = quiet_calls[-1][1]
    assert host_cmd.count("--offload-arch=gfx803") == 1

    monkeypatch.setenv("LP_HIP_LEGACY_LOG", "1")
    log_calls = []
    monkeypatch.setattr(hip_legacy_compile, "_run", _fake_patched_run(log_calls))
    rc = hip_legacy_compile.compile_hip("clang++", args, str(source))
    captured = capsys.readouterr()
    assert rc == 0
    assert captured.out == ""
    assert "patched 1 kernel" in captured.err
    assert "source=" in captured.err and "arch=gfx803" in captured.err


def test_compile_hip_unpatched_falls_back_to_passthrough(tmp_path, monkeypatch):
    source = tmp_path / "kernel.cu"
    source.write_text("//", encoding="utf-8")
    output = tmp_path / "kernel.o"
    seen = {}

    def fake_run(cmd, label, *, source="", arch=""):
        if label == "device assembly":
            Path(cmd[cmd.index("-o") + 1]).write_text(_sample_asm((0, 8, 16, 20), (32, 36)), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    def fake_passthrough(compiler, args, **kwargs):
        seen.update(compiler=compiler, args=list(args), kwargs=kwargs)
        return 0

    monkeypatch.setattr(hip_legacy_compile, "_run", fake_run)
    monkeypatch.setattr(hip_legacy_compile, "_passthrough", fake_passthrough)
    rc = hip_legacy_compile.compile_hip(
        "clang++",
        ["--offload-arch", "gfx803", "-c", str(source), "-o", str(output)],
        str(source),
    )
    assert rc == 0
    assert seen["compiler"] == "clang++"
    assert seen["kwargs"]["source"] == str(source)
    assert seen["kwargs"]["arch"] == "gfx803"
