"""模型库：扫描 gguf、读 GGUF 头、缓存。"""

from __future__ import annotations

import hashlib
import mmap
import os
import re
import struct
import time
from pathlib import Path

from . import config

SHARD_RE = re.compile(r"^(?P<base>.+?)-(\d{4,5})-of-(\d{4,5})\.gguf$", re.I)
QUANT_RE = re.compile(r"(IQ\d+[_A-Za-z0-9]*|Q\d+_K(?:_[SML])?|Q\d+_[01]|BF16|F16|F32|MXFP4)", re.I)
MAX_DEPTH = 6
HEADER_BUDGET = 64 * 1024 * 1024

# GGUF general.file_type → 可读名称（拿不到时回退文件名）
FILE_TYPES = {
    0: "F32",
    1: "F16",
    2: "Q4_0",
    3: "Q4_1",
    7: "Q8_0",
    8: "Q5_0",
    9: "Q5_1",
    10: "Q2_K",
    11: "Q3_K_S",
    12: "Q3_K_M",
    13: "Q3_K_L",
    14: "Q4_K_S",
    15: "Q4_K_M",
    16: "Q5_K_S",
    17: "Q5_K_M",
    18: "Q6_K",
    19: "IQ2_XXS",
    20: "IQ2_XS",
    26: "IQ4_NL",
    27: "IQ4_XS",
    30: "BF16",
}

_FIXED = {
    0: ("<B", 1),
    1: ("<b", 1),
    2: ("<H", 2),
    3: ("<h", 2),
    4: ("<I", 4),
    5: ("<i", 4),
    6: ("<f", 4),
    7: ("<?", 1),
    10: ("<Q", 8),
    11: ("<q", 8),
    12: ("<d", 8),
}

INTERESTING = {
    "general.name",
    "general.architecture",
    "general.file_type",
    "general.size_label",
}


class _OutOfBounds(Exception):
    pass


def _u32(buf, offset: int, limit: int) -> int:
    if offset + 4 > limit:
        raise _OutOfBounds
    return struct.unpack_from("<I", buf, offset)[0]


def _u64(buf, offset: int, limit: int) -> int:
    if offset + 8 > limit:
        raise _OutOfBounds
    return struct.unpack_from("<Q", buf, offset)[0]


def _string(buf, offset: int, limit: int) -> tuple[str, int]:
    length = _u64(buf, offset, limit)
    offset += 8
    if length > limit or offset + length > limit:
        raise _OutOfBounds
    return buf[offset : offset + length].decode("utf-8", "replace"), offset + length


def _read_simple_array(buf, offset: int, limit: int) -> tuple[list, int]:
    """读取小型定长数值数组（用于 attention 元数据）；不支持的类型抛 _OutOfBounds。"""
    atype = _u32(buf, offset, limit)
    offset += 4
    count = _u64(buf, offset, limit)
    offset += 8
    if atype not in _FIXED or count > 100_000:
        raise _OutOfBounds
    fmt, width = _FIXED[atype]
    if offset + count * width > limit:
        raise _OutOfBounds
    values = [struct.unpack_from(fmt, buf, offset + i * width)[0] for i in range(count)]
    return values, offset + count * width


_ARRAY_KEY_SUFFIXES = (
    ".attention.head_count_kv",
    ".attention.key_length",
    ".attention.value_length",
    ".attention.recurrent_layers",
    ".attention.indexer.head_count",
    ".attention.indexer.key_length",
    ".full_attention_interval",
)


def _tensor_memory(tensor_infos: list[tuple[str, int]], data_start: int, file_size: int) -> dict | None:
    """按 GGUF 张量表估算权重分组（MiB），用于显存/内存预估。

    组：input（始终 CPU，如 token_embd / PLE）、output、每个 blk 层的总权重与 MoE 专家权重。
    张量字节数用相邻 data offset 差近似（包含对齐填充，误差极小）。
    """
    if not tensor_infos or file_size <= data_start:
        return None
    ordered = sorted(tensor_infos, key=lambda item: item[1])
    sizes: dict[str, int] = {}
    for index, (name, offset) in enumerate(ordered):
        end = ordered[index + 1][1] if index + 1 < len(ordered) else file_size - data_start
        if offset < 0 or end < offset:
            return None
        sizes[name] = end - offset
    total = sum(sizes.values())
    if total <= 0:
        return None
    input_bytes = 0
    output_bytes = 0
    layer_total: dict[int, int] = {}
    layer_expert: dict[int, int] = {}
    max_layer = -1
    block_re = re.compile(r"^blk\.(\d+)\.")
    for name, size in sizes.items():
        match = block_re.match(name)
        if match:
            idx = int(match.group(1))
            max_layer = max(max_layer, idx)
            layer_total[idx] = layer_total.get(idx, 0) + size
            if "_exps" in name or "expert" in name.lower():
                layer_expert[idx] = layer_expert.get(idx, 0) + size
        elif name.startswith("output"):
            output_bytes += size
        else:
            input_bytes += size
    if max_layer < 0:
        return None
    mib = 1024 * 1024
    layers = [
        [
            round(layer_total.get(index, 0) / mib),
            round(layer_expert.get(index, 0) / mib),
        ]
        for index in range(max_layer + 1)
    ]
    return {
        "total_mib": round(total / mib),
        "input_mib": round(input_bytes / mib),
        "output_mib": round(output_bytes / mib),
        "layers": layers,
    }


def _skip(buf, offset: int, limit: int, vtype: int) -> int:
    if vtype in _FIXED:
        return offset + _FIXED[vtype][1]
    if vtype == 8:
        length = _u64(buf, offset, limit)
        return offset + 8 + length
    if vtype == 9:
        atype = _u32(buf, offset, limit)
        offset += 4
        count = _u64(buf, offset, limit)
        offset += 8
        if count > 50_000_000:
            raise _OutOfBounds
        if atype in _FIXED:
            return offset + count * _FIXED[atype][1]
        if atype == 8:
            for _ in range(count):
                length = _u64(buf, offset, limit)
                offset += 8 + length
                if offset > limit:
                    raise _OutOfBounds
            return offset
        if atype == 9:
            for _ in range(count):
                offset = _skip(buf, offset, limit, 9)
            return offset
        raise _OutOfBounds
    raise _OutOfBounds


# 缓存结构版本：新增张量/投机解码字段时递增，旧缓存会被重新解析。
CACHE_VERSION = 4
MAX_TENSORS = 20000


def parse_gguf(path: str | Path, budget: int = HEADER_BUDGET) -> dict:
    meta: dict = {}
    try:
        with open(path, "rb") as handle:
            size = os.fstat(handle.fileno()).st_size
            limit = min(size, budget)
            if limit < 24:
                return meta
            buf = mmap.mmap(handle.fileno(), limit, access=mmap.ACCESS_READ)
            try:
                if bytes(buf[:4]) != b"GGUF":
                    return meta
                offset = 4
                meta["gguf_version"] = _u32(buf, offset, limit)
                offset += 4
                tensor_count = _u64(buf, offset, limit)
                meta["tensors"] = tensor_count
                offset += 8
                kv_count = _u64(buf, offset, limit)
                offset += 8
                raw: dict = {}
                for _ in range(min(kv_count, 4096)):
                    key, offset = _string(buf, offset, limit)
                    vtype = _u32(buf, offset, limit)
                    offset += 4
                    if vtype == 8:
                        value, offset = _string(buf, offset, limit)
                    elif vtype == 9 and key.endswith(_ARRAY_KEY_SUFFIXES):
                        value, offset = _read_simple_array(buf, offset, limit)
                    elif vtype in _FIXED:
                        fmt, width = _FIXED[vtype]
                        if offset + width > limit:
                            raise _OutOfBounds
                        value = struct.unpack_from(fmt, buf, offset)[0]
                        offset += width
                    else:
                        offset = _skip(buf, offset, limit, vtype)
                        continue
                    raw[key] = value
                arch = str(raw.get("general.architecture", "") or "")
                meta.update(
                    {
                        "arch": arch,
                        "name": raw.get("general.name", ""),
                        "file_type": raw.get("general.file_type"),
                        "size_label": raw.get("general.size_label", ""),
                    }
                )
                if arch:
                    meta["n_ctx"] = raw.get(f"{arch}.context_length")
                    meta["n_layers"] = raw.get(f"{arch}.block_count")
                    meta["n_embd"] = raw.get(f"{arch}.embedding_length")
                    meta["n_heads"] = raw.get(f"{arch}.attention.head_count")
                    hkv = raw.get(f"{arch}.attention.head_count_kv")
                    if isinstance(hkv, list):
                        meta["n_heads_kv"] = max(hkv) if hkv else None
                    else:
                        meta["n_heads_kv"] = hkv
                    meta["n_experts"] = raw.get(f"{arch}.expert_count")
                    meta["nextn_layers"] = raw.get(f"{arch}.nextn_predict_layers")
                    # KV 缓存相关元数据（供预估显存使用）
                    rec = raw.get(f"{arch}.attention.recurrent_layers")
                    n_layers = meta.get("n_layers")
                    nextn = meta.get("nextn_layers") or 0
                    main_layers = max(0, n_layers - nextn) if isinstance(n_layers, int) else 0
                    if isinstance(rec, list) and len(rec) >= main_layers > 0:
                        attn_layers = [i for i in range(main_layers) if not bool(rec[i])]
                    else:
                        attn_layers = list(range(main_layers))
                    key_len = raw.get(f"{arch}.attention.key_length")
                    val_len = raw.get(f"{arch}.attention.value_length")
                    n_embd = meta.get("n_embd")
                    n_heads = meta.get("n_heads")
                    if not isinstance(key_len, int) or key_len <= 0:
                        if isinstance(n_embd, int) and isinstance(n_heads, int) and n_heads > 0:
                            key_len = n_embd // n_heads
                        else:
                            key_len = 0
                    if not isinstance(val_len, int) or val_len <= 0:
                        val_len = key_len
                    idx_heads = raw.get(f"{arch}.attention.indexer.head_count")
                    idx_klen = raw.get(f"{arch}.attention.indexer.key_length")
                    n_recurrent = 0
                    if isinstance(rec, list) and len(rec) >= main_layers:
                        n_recurrent = sum(1 for i in range(main_layers) if bool(rec[i]))
                    rs_mib = (
                        round(63.0 * main_layers / 40.0, 1) if arch == "qwen4exp" and n_recurrent else 0.0
                    )
                    meta["kv"] = {
                        "attn_layers": attn_layers,
                        "n_main_layers": main_layers,
                        "head_count_kv": hkv if isinstance(hkv, (int, list)) else meta.get("n_heads_kv"),
                        "key_length": key_len,
                        "value_length": val_len,
                        "indexer": (
                            {"head_count": idx_heads, "key_length": idx_klen}
                            if isinstance(idx_heads, int) and isinstance(idx_klen, int)
                            else None
                        ),
                        "rs_mib": rs_mib,
                    }

                # 读张量表。llama.cpp 判断主模型是否支持 MTP 的依据是：
                #   存在张量 blk.<block_count-1>.nextn.eh_proj.weight
                # 没有 blk.0.* 张量、却带 nextn 张量的文件是独立的 MTP 草稿模型。
                names: list[str] = []
                tensor_infos: list[tuple[str, int]] = []
                try:
                    for _ in range(min(int(tensor_count), MAX_TENSORS)):
                        name, offset = _string(buf, offset, limit)
                        ndims = _u32(buf, offset, limit)
                        offset += 4
                        if ndims > 8:
                            raise _OutOfBounds
                        offset += 8 * ndims
                        _u32(buf, offset, limit)  # ggml_type
                        offset += 4
                        data_off = _u64(buf, offset, limit)
                        offset += 8
                        names.append(name)
                        tensor_infos.append((name, data_off))
                except _OutOfBounds:
                    pass
                complete = len(names) >= int(tensor_count)
                if complete and tensor_infos:
                    alignment = raw.get("general.alignment", 32)
                    if not isinstance(alignment, int) or alignment <= 0:
                        alignment = 32
                    data_start = (offset + alignment - 1) // alignment * alignment
                    mem = _tensor_memory(tensor_infos, data_start, size)
                    if mem:
                        meta["mem"] = mem
                name_set = set(names)
                block_count = meta.get("n_layers")
                has_mtp = bool(
                    isinstance(block_count, int)
                    and block_count > 0
                    and f"blk.{block_count - 1}.nextn.eh_proj.weight" in name_set
                )
                has_trunk = any(name.startswith("blk.0.") for name in names)
                meta["has_mtp"] = has_mtp
                if arch == "dflash":
                    meta["role"] = "dflash_draft"
                    # 与 llama.cpp src/models/dflash.cpp 的变体判定一致：
                    # 带 selector_hidden 张量的是 DFlash2，否则是初代 DFlash
                    meta["dflash_variant"] = "dflash2" if "selector_hidden.weight" in name_set else "dflash"
                elif complete and has_mtp and not has_trunk:
                    meta["role"] = "mtp_draft"
                else:
                    meta["role"] = "model"
            except _OutOfBounds:
                pass
            finally:
                buf.close()
    except (OSError, ValueError):
        return meta
    return meta


def _cache_path() -> Path:
    return config.cache_dir() / "models.json"


def load_cache() -> dict:
    data = config.load_json(_cache_path(), {})
    return data if isinstance(data, dict) else {}


def save_cache(cache: dict) -> None:
    config.atomic_write_json(_cache_path(), cache)


def _meta_for(path: Path, cache: dict) -> dict:
    key = str(path)
    try:
        stat = os.stat(path)
    except OSError:
        return {}
    entry = cache.get(key)
    if (
        isinstance(entry, dict)
        and entry.get("v") == CACHE_VERSION
        and entry.get("size") == stat.st_size
        and entry.get("mtime") == int(stat.st_mtime)
    ):
        return entry.get("meta", {})
    meta = parse_gguf(path)
    cache[key] = {
        "v": CACHE_VERSION,
        "size": stat.st_size,
        "mtime": int(stat.st_mtime),
        "meta": meta,
    }
    return meta


def _quant(name: str, meta: dict) -> str:
    match = QUANT_RE.search(name)
    if match:
        return match.group(1).upper()
    file_type = meta.get("file_type")
    if isinstance(file_type, int):
        return FILE_TYPES.get(file_type, f"type{file_type}")
    return ""


def _display(path: Path, root: Path) -> str:
    try:
        relative = path.relative_to(root)
    except ValueError:
        relative = path
    return str(relative)


_QUANT_TOKEN_RE = re.compile(r"^(iq\d+.*|q\d+.*|f16|f32|bf16|mxfp4)$", re.I)
_GENERIC_TOKENS = {"mtp", "dflash", "dflash2", "draft", "gguf", "model", "spec"}


def _name_tokens(name: str) -> set[str]:
    tokens = re.findall(r"[a-z0-9]+", name.lower())
    return {
        token
        for token in tokens
        if len(token) >= 2 and token not in _GENERIC_TOKENS and not _QUANT_TOKEN_RE.match(token)
    }


def _pair_drafts(entries: list[dict]) -> None:
    """把 DFlash / MTP 草稿模型配给同来源里名字最匹配的主模型。"""
    pools = {
        "dflash": [entry for entry in entries if entry["role"] == "dflash_draft"],
        "mtp": [entry for entry in entries if entry["role"] == "mtp_draft"],
    }
    for kind, pool in pools.items():
        if not pool:
            continue
        prefix = kind + "-"
        stems: dict[str, str] = {}
        for draft in pool:
            base = draft["name"]
            if base.lower().startswith(prefix):
                base = base[len(prefix) :]
            stems[draft["path"]] = base
        for entry in entries:
            if entry["role"] != "model":
                continue
            main_name = entry["name"].lower()
            main_tokens = _name_tokens(entry["name"])
            scored: list[tuple[float, str]] = []
            for draft in pool:
                stem = stems[draft["path"]]
                stem_lower = stem.lower()
                draft_tokens = _name_tokens(stem)
                if not draft_tokens:
                    continue
                overlap = len(draft_tokens & main_tokens) / len(draft_tokens)
                score = 0.0
                if main_name == stem_lower:
                    score = 100.0
                elif main_name.startswith(stem_lower) or stem_lower.startswith(main_name):
                    score = 80.0 + overlap * 10.0
                elif overlap >= 0.6:
                    score = overlap * 100.0
                if score <= 0:
                    continue
                if draft["dir"] == entry["dir"]:
                    score += 10.0
                scored.append((score, draft["path"]))
            scored.sort(key=lambda item: (-item[0], item[1]))
            entry["drafts"][kind] = [path for _, path in scored[:4]]


def scan_source(source: dict, cache: dict, on_progress=None) -> list[dict]:
    root = Path(os.path.expanduser(source["path"]))
    if not root.is_dir():
        return []

    groups: dict[tuple[str, str], list[Path]] = {}
    mmproj: dict[str, list[Path]] = {}
    seen_real: set[str] = set()

    for dirpath, dirnames, filenames in os.walk(root):
        try:
            depth = len(Path(dirpath).relative_to(root).parts)
        except ValueError:
            depth = 0
        if depth >= MAX_DEPTH:
            dirnames[:] = []
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        for filename in filenames:
            if not filename.lower().endswith(".gguf"):
                continue
            full = Path(dirpath) / filename
            if filename.lower().startswith("mmproj"):
                mmproj.setdefault(dirpath, []).append(full)
                continue
            real = os.path.realpath(full)
            if real in seen_real:
                continue
            seen_real.add(real)
            match = SHARD_RE.match(filename)
            base = match.group("base") if match else filename[: -len(".gguf")]
            groups.setdefault((dirpath, base), []).append(full)
        if on_progress and len(seen_real) % 25 == 0:
            on_progress(len(seen_real))

    entries: list[dict] = []
    for (dirpath, base), parts in groups.items():
        parts.sort(key=lambda p: p.name)
        first = parts[0]
        metas = [_meta_for(part, cache) for part in parts]
        meta = dict(metas[0])
        if len(parts) > 1:
            # 分片模型：MTP 张量可能落在最后一个分片
            if not meta.get("has_mtp") and metas[-1].get("has_mtp"):
                meta["has_mtp"] = True
            mems = [m.get("mem") for m in metas if isinstance(m.get("mem"), dict)]
            if mems:
                max_layers = max(len(mem.get("layers", [])) for mem in mems)
                merged_layers = []
                for index in range(max_layers):
                    total = 0
                    expert = 0
                    for mem in mems:
                        layers = mem.get("layers", [])
                        if index < len(layers):
                            total += int(layers[index][0])
                            expert += int(layers[index][1]) if len(layers[index]) > 1 else 0
                    merged_layers.append([total, expert])
                meta["mem"] = {
                    "total_mib": sum(int(mem.get("total_mib", 0)) for mem in mems),
                    "input_mib": sum(int(mem.get("input_mib", 0)) for mem in mems),
                    "output_mib": sum(int(mem.get("output_mib", 0)) for mem in mems),
                    "layers": merged_layers,
                }
            if "kv" not in meta:
                for candidate in metas[1:]:
                    if candidate.get("kv"):
                        meta["kv"] = candidate["kv"]
                        break
        try:
            size = sum(os.path.getsize(part) for part in parts)
            mtime = int(os.stat(first).st_mtime)
        except OSError:
            continue
        quant = _quant(first.name, meta)
        entries.append(
            {
                "id": hashlib.sha1(os.path.realpath(first).encode()).hexdigest()[:12],
                "name": base,
                "display_path": _display(first, root),
                "path": str(first),
                "dir": dirpath,
                "size": size,
                "mtime": mtime,
                "shards": len(parts),
                "quant": quant,
                "arch": meta.get("arch", ""),
                "role": meta.get("role", "model"),
                "dflash_variant": meta.get("dflash_variant", ""),
                "mtp": bool(meta.get("has_mtp")),
                "nextn_layers": meta.get("nextn_layers"),
                "drafts": {"dflash": [], "mtp": []},
                "n_ctx": meta.get("n_ctx"),
                "n_layers": meta.get("n_layers"),
                "n_heads_kv": meta.get("n_heads_kv"),
                "n_experts": meta.get("n_experts"),
                "n_embd": meta.get("n_embd"),
                "n_heads": meta.get("n_heads"),
                "mem": meta.get("mem"),
                "kv": meta.get("kv"),
                "mmproj": "",
                "source_id": source.get("id", ""),
                "source_name": source.get("name", ""),
            }
        )

    # 每个 mmproj 只挂给最匹配的一个模型：优先名称前缀匹配，其次同目录最大的模型。
    by_dir: dict[str, list[dict]] = {}
    for entry in entries:
        by_dir.setdefault(entry["dir"], []).append(entry)
    for dirpath, attachments in mmproj.items():
        models_here = by_dir.get(dirpath, [])
        if not models_here:
            continue
        for attachment in attachments:
            stem = attachment.name
            if stem.lower().startswith("mmproj-"):
                stem = stem[len("mmproj-") :]
            if stem.lower().endswith(".gguf"):
                stem = stem[: -len(".gguf")]
            stem = stem.lower()
            candidates = [item for item in models_here if item["name"].lower().startswith(stem)]
            if not candidates:
                candidates = [item for item in models_here if stem in item["name"].lower()]
            if not candidates:
                candidates = models_here
            target = max(candidates, key=lambda item: item["size"])
            if not target["mmproj"]:
                target["mmproj"] = str(attachment)

    _pair_drafts(entries)
    for entry in entries:
        entry.pop("dir", None)
    entries.sort(key=lambda item: (item["role"] != "model", item["name"].lower()))
    return entries


def index_path() -> Path:
    return config.cache_dir() / "index.json"


# 索引结构版本：字段变化时递增，界面发现旧索引会自动重扫一次。
INDEX_VERSION = 4


def load_index() -> dict:
    data = config.load_json(index_path(), {})
    if not isinstance(data, dict):
        return {"models": []}
    data.setdefault("models", [])
    return data


def index_stale() -> bool:
    data = config.load_json(index_path(), None)
    return not isinstance(data, dict) or data.get("version") != INDEX_VERSION


def scan_all(cfg: config.Config, on_progress=None) -> list[dict]:
    cache = load_cache()
    models: list[dict] = []
    for source in cfg.sources:
        if not source.get("enabled", True):
            source["count"] = 0
            continue
        found = scan_source(source, cache, on_progress)
        source["count"] = len(found)
        source["last_scan"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        models.extend(found)
    save_cache(cache)
    config.atomic_write_json(
        index_path(),
        {
            "version": INDEX_VERSION,
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "models": models,
        },
    )
    cfg.save()
    return models


def pretty_size(size: int) -> str:
    value = float(size)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024
    return f"{value:.1f} TiB"


def pretty_ctx(value) -> str:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return ""
    if number >= 1024 and number % 1024 == 0:
        return f"{number // 1024}K"
    return str(number)
