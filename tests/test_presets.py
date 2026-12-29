from __future__ import annotations

from llama_panel.services import presets


def make_preset(tmp_path, **params):
    model = tmp_path / "model.gguf"
    model.write_bytes(b"x")
    preset = presets.new_preset("test")
    preset["model"] = str(model)
    preset["params"].update(params)
    return preset


def test_new_preset_defaults():
    preset = presets.new_preset("demo")
    assert preset["mode"] == "server"
    assert preset["params"]["spec_type"] == "none"
    assert preset["params"]["spec_draft_model"] == ""
    assert preset["params"]["port"] == 9931
    assert preset["params"]["verbosity"] == 3


def test_build_argv_without_spec(tmp_path):
    preset = make_preset(tmp_path, ctx=4096, ngl=20, port=9000)
    argv = presets.build_argv(preset, None)
    assert argv[:4] == ["--host", "127.0.0.1", "--port", "9000"]
    assert "-m" in argv
    assert "--spec-type" not in argv
    assert "-md" not in argv
    assert not any(arg.startswith("--spec-draft") for arg in argv)
    assert "--reasoning" in argv


def test_build_argv_mtp(tmp_path):
    preset = make_preset(
        tmp_path,
        spec_type="draft-mtp",
        spec_draft_n_max=3,
        spec_draft_n_min=0,
        spec_draft_backend_sampling=True,
        spec_draft_type_k="q4_0",
        spec_draft_type_v="q4_0",
    )
    argv = presets.build_argv(preset, None)
    assert argv[argv.index("--spec-type") + 1] == "draft-mtp"
    assert "-md" not in argv
    assert "--spec-draft-n-max" in argv and argv[argv.index("--spec-draft-n-max") + 1] == "3"
    assert "--spec-draft-backend-sampling" in argv
    assert "--spec-draft-type-k" in argv and "--spec-draft-type-v" in argv
    # DFlash-only options must not leak into MTP commands
    assert "--spec-draft-p-min" not in argv
    assert "--spec-draft-sampling" not in argv


def test_build_argv_dflash(tmp_path):
    draft = tmp_path / "dflash-demo.gguf"
    draft.write_bytes(b"x")
    preset = make_preset(
        tmp_path,
        spec_type="draft-dflash",
        spec_draft_model=str(draft),
        spec_draft_n_max=7,
        spec_draft_p_min=0.5,
        spec_draft_sampling="probabilistic",
        spec_draft_ngl="all",
        spec_draft_backend_sampling=False,
    )
    argv = presets.build_argv(preset, None)
    assert argv[argv.index("--spec-type") + 1] == "draft-dflash"
    assert argv[argv.index("-md") + 1] == str(draft)
    assert argv[argv.index("--spec-draft-p-min") + 1] == "0.50"
    assert argv[argv.index("--spec-draft-sampling") + 1] == "probabilistic"
    assert argv[argv.index("--spec-draft-ngl") + 1] == "all"
    assert "--no-spec-draft-backend-sampling" in argv
    assert "--spec-draft-backend-sampling" not in argv


def test_unknown_flags_are_reported(tmp_path, monkeypatch):
    preset = make_preset(tmp_path, spec_type="draft-mtp")
    monkeypatch.setattr(
        presets, "help_flags", lambda install, mode="server": {"--host", "--port", "--spec-type"}
    )
    unknown = presets.unknown_flags(preset, {"id": "in", "path": str(tmp_path)})
    assert "--spec-draft-n-max" in unknown
    assert "--spec-type" not in unknown
    assert "--host" not in unknown


def test_validate_reports_missing_model_and_draft(tmp_path):
    preset = presets.new_preset("x")
    install = {"id": "in", "path": str(tmp_path)}
    problems = presets.validate(preset, install)
    assert any("没有选择模型" in item for item in problems)

    preset = make_preset(tmp_path, spec_type="draft-dflash", spec_draft_model="")
    problems = presets.validate(preset, install)
    assert any("草稿模型" in item for item in problems)

    preset = make_preset(tmp_path, spec_type="draft-dflash", spec_draft_model=str(tmp_path / "gone.gguf"))
    problems = presets.validate(preset, install)
    assert any("草稿模型不存在" in item for item in problems)


def test_compat_rules_are_scoped_to_backend(tmp_path):
    preset = make_preset(tmp_path, kv_type_k="q4_0", kv_type_v="q4_0")
    assert presets.compat_warnings(preset, {"backend": "hip"})
    assert presets.compat_warnings(preset, {"backend": "cpu"}) == []
    assert presets.compat_warnings(preset, None)  # unknown install keeps the warning
    preset["params"]["kv_type_v"] = "f16"
    assert presets.compat_warnings(preset, {"backend": "hip"}) == []


def test_spec_capabilities_from_scan_entry(tmp_path):
    draft = tmp_path / "dflash-x.gguf"
    draft.write_bytes(b"x")
    model = {
        "role": "model",
        "mtp": True,
        "nextn_layers": 1,
        "drafts": {"mtp": [], "dflash": [str(draft)]},
    }
    caps = presets.spec_capabilities(model)
    assert caps["mtp_builtin"] is True
    assert caps["dflash_drafts"] == [str(draft)]
    assert presets.spec_types_for(model) == ["draft-mtp", "draft-dflash"]
    # old index entries (no role/drafts) are treated as unknown
    assert presets.spec_capabilities({"path": "/x"})["known"] is False
