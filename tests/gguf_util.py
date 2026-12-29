"""Tiny GGUF writer used to build synthetic model files for the tests."""

from __future__ import annotations

import struct
from pathlib import Path

T_UINT32 = 4
T_STRING = 8
T_ARRAY = 9


def _string(value: str) -> bytes:
    data = value.encode("utf-8")
    return struct.pack("<Q", len(data)) + data


def _kv(key: str, vtype: int, value) -> bytes:
    out = _string(key) + struct.pack("<I", vtype)
    if vtype == T_STRING:
        out += _string(str(value))
    elif vtype == T_UINT32:
        out += struct.pack("<I", int(value))
    elif vtype == T_ARRAY:
        elem_type, items = value
        out += struct.pack("<I", elem_type) + struct.pack("<Q", len(items))
        if elem_type == T_UINT32:
            out += b"".join(struct.pack("<I", int(item)) for item in items)
        elif elem_type == T_STRING:
            out += b"".join(_string(str(item)) for item in items)
        else:  # pragma: no cover - only used for simple fixtures
            raise ValueError(elem_type)
    else:  # pragma: no cover
        raise ValueError(vtype)
    return out


def write_gguf(
    path: Path,
    *,
    arch: str = "llama",
    block_count: int = 2,
    tensors: list[str] | None = None,
    ctx: int = 4096,
    extra_kv: dict | None = None,
    payload_per_tensor: int = 4096,
) -> Path:
    """Write a minimal GGUF v3 file that llama-panel's parser can read."""
    if tensors is None:
        tensors = [f"blk.{i}.attn_q.weight" for i in range(block_count)]
    kv: list[tuple[str, int, object]] = [
        ("general.architecture", T_STRING, arch),
        ("general.name", T_STRING, path.stem),
        (f"{arch}.block_count", T_UINT32, block_count),
        (f"{arch}.context_length", T_UINT32, ctx),
        (f"{arch}.attention.head_count", T_UINT32, 8),
        (f"{arch}.attention.head_count_kv", T_UINT32, 2),
    ]
    for key, value in (extra_kv or {}).items():
        if isinstance(value, tuple):
            kv.append((key, value[0], value[1]))
        elif isinstance(value, int):
            kv.append((key, T_UINT32, value))
        else:
            kv.append((key, T_STRING, str(value)))

    alignment = 32
    header = bytearray()
    header += b"GGUF"
    header += struct.pack("<I", 3)
    header += struct.pack("<Q", len(tensors))
    header += struct.pack("<Q", len(kv))
    for key, vtype, value in kv:
        header += _kv(key, vtype, value)
    for index, name in enumerate(tensors):
        header += _string(name)
        header += struct.pack("<I", 2)
        header += struct.pack("<QQ", 32, 32)
        header += struct.pack("<I", 0)  # ggml_type F32
        header += struct.pack("<Q", index * payload_per_tensor)
    while len(header) % alignment:
        header += b"\x00"

    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(header)
        handle.write(b"\x00" * (payload_per_tensor * len(tensors)))
    return path
