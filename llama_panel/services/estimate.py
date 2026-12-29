"""按预设参数预估显存 / 内存占用。

模型权重按 GGUF 张量表（models.parse_gguf 生成的 mem 摘要）和 llama.cpp 的放置规则计算：
  - 输入张量（token_embd / PLE 等）始终在 CPU；
  - 后 ngl 个单元（层 + 输出层）放 GPU；
  - --n-cpu-moe N 把前 N 层的 MoE 专家张量留在 CPU；
  - MTP 开启时才加载 nextn 层，同时额外占用少量草稿上下文显存。
KV 缓存 / 计算缓冲 / mmproj / 驱动开销用实测系数估算，结果在预设页提示为“预估”。
"""

from __future__ import annotations

import os
import re

from ..platform import current as current_platform
from . import models

# KV 量化类型每元素平均字节数（与 ggml 块大小一致）
KV_BYTES = {
    "f32": 4.0,
    "f16": 2.0,
    "bf16": 2.0,
    "q8_0": 1.0625,
    "q5_1": 0.75,
    "q5_0": 0.6875,
    "q4_1": 0.625,
    "q4_0": 0.5625,
    "iq4_nl": 0.5625,
}

# 经验开销模型（在一台 ROCm 显卡机器上测得；不同后端/驱动会有偏差）。
# 可用环境变量按机器覆盖，避免把某台机器的常数当成普适值。
FIXED_GPU_MIB = float(os.environ.get("LLAMA_PANEL_EST_GPU_OVERHEAD_MIB", "610"))
SPEC_EXTRA_MIB = float(os.environ.get("LLAMA_PANEL_EST_SPEC_EXTRA_MIB", "276"))
CPU_COMPUTE_MIB = float(os.environ.get("LLAMA_PANEL_EST_CPU_COMPUTE_MIB", "48"))
MIB = 1024.0 * 1024.0


def vram_total_mib(install: dict | None, info: dict | None = None) -> int:
    total = 0
    if install:
        for device in install.get("devices") or []:
            match = re.search(r"\(\s*(\d+)\s*MiB", str(device.get("name", "")))
            if match:
                total += int(match.group(1))
    if total <= 0 and info:
        for gpu in info.get("gpus") or []:
            try:
                total += int(float(gpu.get("vram_gib") or 0) * 1024)
            except (TypeError, ValueError):
                pass
    if total <= 0:
        # 平台层兜底（Linux 为 AMD 专用显存 sysfs）
        total = current_platform().gpu_total_mib()
    return total


def _fallback_profile(entry: dict) -> dict | None:
    """旧索引没有张量明细时，按总量与架构粗略拆分。"""
    size = entry.get("size")
    if not size:
        return None
    n_layers = int(entry.get("n_layers") or 0)
    if n_layers <= 0:
        return None
    total = size / MIB
    arch = entry.get("arch", "")
    input_frac = 0.40 if arch == "qwen4exp" else 0.03
    output_frac = 0.012
    input_mib = total * input_frac
    output_mib = total * output_frac
    rest = max(0.0, total - input_mib - output_mib)
    per_layer = rest / n_layers
    expert_frac = 0.80 if entry.get("n_experts") else 0.0
    layers = [[round(per_layer), round(per_layer * expert_frac)] for _ in range(n_layers)]
    return {
        "total_mib": round(total),
        "input_mib": round(input_mib),
        "output_mib": round(output_mib),
        "layers": layers,
        "estimated": True,
    }


def _profile(entry: dict) -> dict | None:
    mem = entry.get("mem")
    if isinstance(mem, dict) and mem.get("layers"):
        return mem
    return _fallback_profile(entry)


def _find_entry(path: str, index_models: list[dict] | None = None) -> dict | None:
    if not path:
        return None
    if index_models is None:
        index_models = models.load_index().get("models", [])
    for item in index_models:
        if item.get("path") == path:
            return item
    return None


def _kv_mib(entry: dict, ctx: int, params: dict, parallel: int) -> tuple[float, dict]:
    """返回 (单序列/总 KV+索引器+循环状态 MiB, 明细)。"""
    kv = entry.get("kv")
    if not isinstance(kv, dict):
        return 0.0, {"available": False}
    n_layers = int(entry.get("n_layers") or 0)
    nextn = int(entry.get("nextn_layers") or 0)
    main_layers = int(kv.get("n_main_layers") or max(0, n_layers - nextn))
    attn_layers = kv.get("attn_layers")
    if not isinstance(attn_layers, list):
        attn_layers = list(range(main_layers))
    attn_layers = [int(i) for i in attn_layers if 0 <= int(i) < main_layers]
    hkv = kv.get("head_count_kv")
    key_len = int(kv.get("key_length") or 0)
    val_len = int(kv.get("value_length") or key_len)
    bytes_k = KV_BYTES.get(str(params.get("kv_type_k") or "f16"), 2.0)
    bytes_v = KV_BYTES.get(str(params.get("kv_type_v") or "f16"), 2.0)
    base = 0.0
    if ctx > 0 and key_len > 0:
        for index in attn_layers:
            if isinstance(hkv, list) and index < len(hkv):
                heads = int(hkv[index] or 0)
            elif isinstance(hkv, (int, float)):
                heads = int(hkv)
            else:
                heads = int(entry.get("n_heads_kv") or 0)
            if heads <= 0:
                continue
            base += ctx * heads * (key_len * bytes_k + val_len * bytes_v)
    base_mib = base / MIB
    indexer_mib = base_mib * 0.25 if kv.get("indexer") else 0.0
    rs_mib = float(kv.get("rs_mib") or 0.0) * max(1, parallel)
    total = base_mib + indexer_mib + rs_mib
    return total, {
        "available": True,
        "base_mib": round(base_mib, 1),
        "indexer_mib": round(indexer_mib, 1),
        "rs_mib": round(rs_mib, 1),
        "layers": len(attn_layers),
    }


def estimate_preset(
    preset: dict | None,
    install: dict | None = None,
    model_entry: dict | None = None,
    info: dict | None = None,
) -> dict:
    result = {
        "available": False,
        "reason": "",
        "vram": {"used_mib": 0.0, "total_mib": 0.0, "fraction": 0.0, "status": "ok"},
        "ram": {"used_mib": 0.0, "total_mib": 0.0, "fraction": 0.0, "status": "ok"},
        "tooltip": "",
    }
    if not preset:
        result["reason"] = "未选择预设"
        return result
    params = preset.get("params") or {}
    entry = (
        model_entry
        if isinstance(model_entry, dict) and model_entry.get("path") == preset.get("model")
        else None
    )
    if entry is None:
        entry = _find_entry(preset.get("model", ""))
    if entry is None:
        result["reason"] = "模型尚未建立索引，请到「模型」页重新扫描"
        return result
    profile = _profile(entry)
    if not profile:
        result["reason"] = "缺少模型权重信息"
        return result

    mem_layers = profile.get("layers") or []
    input_mib = float(profile.get("input_mib") or 0.0)
    output_mib = float(profile.get("output_mib") or 0.0)
    n_layers = int(entry.get("n_layers") or len(mem_layers))
    nextn = int(entry.get("nextn_layers") or 0)
    if n_layers <= 0:
        n_layers = len(mem_layers)
    main_layers = max(0, n_layers - nextn)

    # 哪些层会被加载：nextn 层只在启用主模型内置 MTP 时加载（llama.cpp nextn_flags）
    spec_type = str(params.get("spec_type") or "none")
    draft_model = str(params.get("spec_draft_model") or "").strip()
    use_nextn = bool(spec_type == "draft-mtp" and entry.get("mtp") and not draft_model and nextn > 0)
    active_layers = list(range(min(main_layers, len(mem_layers))))
    if use_nextn:
        active_layers += [i for i in range(main_layers, min(main_layers + nextn, len(mem_layers)))]

    # 与 llama.cpp 一致：后 ngl 个单元（加载的层 + 输出层）放 GPU
    try:
        ngl = int(params.get("ngl", 0) or 0)
    except (TypeError, ValueError):
        ngl = 0
    try:
        ncmoe = max(0, int(params.get("n_cpu_moe", 0) or 0))
    except (TypeError, ValueError):
        ncmoe = 0
    total_items = len(active_layers) + 1
    ngl_clamped = max(0, min(ngl, total_items))
    i_gpu_start = max(total_items - ngl_clamped, 0)

    gpu_model = 0.0
    for position, layer_index in enumerate(active_layers):
        layer_total = float(mem_layers[layer_index][0]) if layer_index < len(mem_layers) else 0.0
        layer_expert = (
            float(mem_layers[layer_index][1])
            if layer_index < len(mem_layers) and len(mem_layers[layer_index]) > 1
            else 0.0
        )
        if position >= i_gpu_start:
            gpu_model += layer_total - (layer_expert if layer_index < ncmoe else 0.0)
    output_on_gpu = (total_items - 1) >= i_gpu_start
    if output_on_gpu:
        gpu_model += output_mib
    loaded_model_mib = (
        sum(float(mem_layers[i][0]) for i in active_layers if i < len(mem_layers)) + output_mib + input_mib
    )
    host_model_mib = max(0.0, loaded_model_mib - gpu_model)

    # KV 缓存
    try:
        ctx = int(params.get("ctx", 0) or 0)
    except (TypeError, ValueError):
        ctx = 0
    if ctx <= 0:
        ctx = int(entry.get("n_ctx") or 0)
    try:
        parallel = max(1, int(params.get("parallel", 1) or 1))
    except (TypeError, ValueError):
        parallel = 1
    ctx_mib, kv_detail = _kv_mib(entry, ctx, params, parallel)

    no_kv_offload = bool(params.get("no_kv_offload"))
    gpu_ctx = 0.0 if no_kv_offload else ctx_mib
    host_ctx = ctx_mib if no_kv_offload else 0.0

    # 计算缓冲：随 ubatch 近似线性变化
    try:
        ubatch = max(1, int(params.get("ubatch", 512) or 512))
    except (TypeError, ValueError):
        ubatch = 512
    gpu_compute = 100.0 + 0.6 * ubatch

    # mmproj（默认加载到 GPU）
    mmproj_mib = 0.0
    mmproj_path = str(preset.get("mmproj") or "")
    if mmproj_path:
        try:
            mmproj_mib = os.path.getsize(mmproj_path) / MIB
        except OSError:
            mmproj_mib = 0.0

    # 独立草稿模型（DFlash / 外部 MTP）
    draft_mib = 0.0
    draft_on_gpu = True
    if spec_type != "none" and draft_model:
        if str(params.get("spec_draft_ngl") or "").strip() == "0":
            draft_on_gpu = False
        draft_entry = _find_entry(draft_model)
        if draft_entry and draft_entry.get("size"):
            draft_mib = float(draft_entry["size"]) / MIB

    spec_extra = SPEC_EXTRA_MIB if spec_type != "none" else 0.0
    fixed_gpu = FIXED_GPU_MIB

    gpu_used = (
        gpu_model
        + gpu_ctx
        + gpu_compute
        + mmproj_mib
        + fixed_gpu
        + spec_extra
        + (draft_mib if draft_on_gpu else 0.0)
    )
    host_used = host_model_mib + host_ctx + CPU_COMPUTE_MIB + (0.0 if draft_on_gpu else draft_mib)

    vram_total = vram_total_mib(install, info)
    ram_total = current_platform().memory_total_mib()
    if ram_total <= 0 and info:
        ram_total = int(float((info.get("cpu") or {}).get("mem_gib") or 0) * 1024)

    def _status(used: float, total: float, margin: float) -> str:
        if total <= 0:
            return "ok"
        if used > total:
            return "over"
        if used > total - margin:
            return "warn"
        return "ok"

    vram_fraction = (gpu_used / vram_total) if vram_total > 0 else 0.0
    ram_fraction = (host_used / ram_total) if ram_total > 0 else 0.0

    breakdown_gpu = [
        f"模型权重 {gpu_model:.0f} MiB",
        f"KV/上下文 {gpu_ctx:.0f} MiB" if gpu_ctx > 0 else "KV 在内存",
        f"计算缓冲 {gpu_compute:.0f} MiB",
    ]
    if mmproj_mib > 0:
        breakdown_gpu.append(f"mmproj {mmproj_mib:.0f} MiB")
    if spec_type != "none":
        breakdown_gpu.append(
            f"投机解码 {spec_extra:.0f} MiB"
            + (f" + 草稿 {draft_mib:.0f} MiB" if draft_on_gpu and draft_mib else "")
        )
    breakdown_gpu.append(f"驱动/运行时 {fixed_gpu:.0f} MiB")
    breakdown_ram = [
        f"模型权重(主机) {host_model_mib:.0f} MiB",
        f"KV/上下文(主机) {host_ctx:.0f} MiB" if host_ctx > 0 else "",
        f"计算缓冲 {CPU_COMPUTE_MIB:.0f} MiB",
    ]
    breakdown_ram = [item for item in breakdown_ram if item]
    notes = []
    if profile.get("estimated"):
        notes.append("模型缺少张量明细，权重为粗略估算")
    if ngl <= 0:
        notes.append("未向 GPU 卸载层")
    tooltip_lines = [
        "按当前预设参数估算，实际占用以 llama-server 加载日志为准",
        f"显存：{gpu_used:.0f} / {vram_total} MiB" if vram_total > 0 else f"显存：{gpu_used:.0f} MiB",
        "  " + " · ".join(breakdown_gpu),
        f"内存：{host_used:.0f} / {ram_total} MiB" if ram_total > 0 else f"内存：{host_used:.0f} MiB",
        "  " + " · ".join(breakdown_ram),
        "内存仅估算 llama-server 进程（mmap 模型页按常驻计），不含桌面/系统其他占用。",
    ]
    if notes:
        tooltip_lines.append("；".join(notes))

    result.update(
        {
            "available": True,
            "vram": {
                "used_mib": gpu_used,
                "total_mib": float(vram_total),
                "fraction": max(0.0, min(1.0, vram_fraction)),
                "status": _status(gpu_used, float(vram_total), 1024.0),
                "remaining_mib": float(vram_total) - gpu_used,
                "breakdown": {
                    "model": round(gpu_model, 1),
                    "kv": round(gpu_ctx, 1),
                    "compute": round(gpu_compute, 1),
                    "mmproj": round(mmproj_mib, 1),
                    "fixed": round(fixed_gpu, 1),
                    "spec": round(spec_extra + (draft_mib if draft_on_gpu else 0.0), 1),
                },
            },
            "ram": {
                "used_mib": host_used,
                "total_mib": float(ram_total),
                "fraction": max(0.0, min(1.0, ram_fraction)),
                "status": _status(host_used, float(ram_total), 4096.0),
                "breakdown": {
                    "model": round(host_model_mib, 1),
                    "kv": round(host_ctx, 1),
                    "compute": CPU_COMPUTE_MIB,
                },
            },
            "kv": kv_detail,
            "tooltip": "\n".join(tooltip_lines),
        }
    )
    return result
