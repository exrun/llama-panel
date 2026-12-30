from __future__ import annotations

import importlib.util
from pathlib import Path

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
