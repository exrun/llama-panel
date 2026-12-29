from __future__ import annotations

from pathlib import Path

from gguf_util import write_gguf

from llama_panel.services import models


def test_parse_basic_metadata(tmp_path):
    path = write_gguf(tmp_path / "basic.gguf", arch="llama", block_count=2, ctx=8192)
    meta = models.parse_gguf(path)
    assert meta["arch"] == "llama"
    assert meta["n_layers"] == 2
    assert meta["n_ctx"] == 8192
    assert meta["has_mtp"] is False
    assert meta["role"] == "model"
    assert meta["tensors"] == 2
    assert meta["mem"]["total_mib"] >= 0


def test_parse_invalid_file_returns_empty(tmp_path):
    path = tmp_path / "not-gguf.gguf"
    path.write_bytes(b"hello world, definitely not a gguf" * 4)
    assert models.parse_gguf(path) == {}
    assert models.parse_gguf(tmp_path / "missing.gguf") == {}


def test_mtp_detected_by_nextn_tensor(tmp_path):
    tensors = [f"blk.{i}.attn_q.weight" for i in range(3)] + ["blk.2.nextn.eh_proj.weight", "output.weight"]
    path = write_gguf(tmp_path / "mtp-main.gguf", block_count=3, tensors=tensors)
    meta = models.parse_gguf(path)
    assert meta["has_mtp"] is True
    assert meta["role"] == "model"


def test_mtp_only_sidecar_is_recognised(tmp_path):
    tensors = ["output.weight", "blk.2.nextn.eh_proj.weight"]
    path = write_gguf(tmp_path / "mtp-model.gguf", block_count=3, tensors=tensors)
    meta = models.parse_gguf(path)
    assert meta["has_mtp"] is True
    assert meta["role"] == "mtp_draft"


def test_dflash_draft_variants(tmp_path):
    base = write_gguf(
        tmp_path / "dflash-1.gguf",
        arch="dflash",
        block_count=2,
        tensors=["blk.0.attn_q.weight", "fc.weight"],
    )
    meta = models.parse_gguf(base)
    assert meta["role"] == "dflash_draft"
    assert meta["dflash_variant"] == "dflash"

    v2 = write_gguf(
        tmp_path / "dflash-2.gguf",
        arch="dflash",
        block_count=2,
        tensors=["blk.0.attn_q.weight", "selector_hidden.weight"],
    )
    assert models.parse_gguf(v2)["dflash_variant"] == "dflash2"


def test_scan_source_pairs_mmproj_and_drafts(tmp_path):
    root = tmp_path / "models"
    write_gguf(root / "TestLlama-7B-Q4_K_M.gguf", block_count=2)
    write_gguf(root / "mmproj-TestLlama-7B-Q4_K_M.gguf", arch="clip", block_count=1)
    write_gguf(root / "dflash-TestLlama-7B-Q4_K_M.gguf", arch="dflash", block_count=2)
    write_gguf(
        root / "mtp-TestLlama-7B-Q8_0.gguf",
        block_count=3,
        tensors=["output.weight", "blk.2.nextn.eh_proj.weight"],
    )

    source = {"id": "ms_1", "name": "Local", "path": str(root), "enabled": True}
    found = models.scan_source(source, {})
    by_name = {item["name"]: item for item in found}

    assert set(by_name) == {
        "TestLlama-7B-Q4_K_M",
        "dflash-TestLlama-7B-Q4_K_M",
        "mtp-TestLlama-7B-Q8_0",
    }
    main = by_name["TestLlama-7B-Q4_K_M"]
    assert main["role"] == "model"
    assert main["mmproj"].endswith("mmproj-TestLlama-7B-Q4_K_M.gguf")
    assert [Path(p).name for p in main["drafts"]["dflash"]] == ["dflash-TestLlama-7B-Q4_K_M.gguf"]
    assert [Path(p).name for p in main["drafts"]["mtp"]] == ["mtp-TestLlama-7B-Q8_0.gguf"]
    assert by_name["dflash-TestLlama-7B-Q4_K_M"]["role"] == "dflash_draft"
    assert by_name["mtp-TestLlama-7B-Q8_0"]["role"] == "mtp_draft"
    # main models are listed before draft models
    assert [item["role"] for item in found][:1] == ["model"]


def test_scan_source_groups_shards(tmp_path):
    root = tmp_path / "shards"
    write_gguf(root / "Model-1B-00001-of-00002.gguf", block_count=1, tensors=["blk.0.attn_q.weight"])
    write_gguf(root / "Model-1B-00002-of-00002.gguf", block_count=1, tensors=["output.weight"])

    found = models.scan_source({"id": "ms", "name": "S", "path": str(root), "enabled": True}, {})
    assert len(found) == 1
    entry = found[0]
    assert entry["name"] == "Model-1B"
    assert entry["shards"] == 2
    assert entry["size"] == sum(p.stat().st_size for p in root.glob("*.gguf"))


def test_index_stale_flag(tmp_path):
    assert models.index_stale() is True
    models.config.atomic_write_json(models.index_path(), {"version": models.INDEX_VERSION, "models": []})
    assert models.index_stale() is False
