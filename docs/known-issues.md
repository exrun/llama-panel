# Known issues

This page lists known interoperability problems between llama.cpp builds, hardware and parameters, with workarounds. The panel shows matching entries from `llama_panel/data/compat.json` inline in the preset editor and asks for confirmation before starting.

## KV cache quantization

**Symptom**

- K and V cache both quantized to `q4_0` (`-ctk q4_0 -ctv q4_0`) can make the model produce garbled output.
- In the bundled Web UI this appears as `Stream connection lost and could not be resumed`; direct API calls return either `The model produced output that does not match the expected peg-native format` (plain chat) or `Unexpected empty grammar stack after accepting piece ...` (with tools).
- `llama-server` logs show a grammar exception while `completion` requests expose nonsense text — the generation itself is corrupted, not the parser.

**Environment observed**

- ROCm (gfx906), llama.cpp `b95d4dc` / server build 13748, Muse-Glimmer 30B Q4_K.

**Workarounds (verified on the same setup)**

| K cache | V cache | Result |
|---|---|---|
| `q4_0` | `q4_0` | broken output |
| `q4_0` | `f16` | OK |
| `f16` | `q4_0` | OK |
| `q8_0` | `q8_0` | OK |

Keep `K=q4_0` and set `V=f16`, or use `q8_0` for both. This may be specific to certain models/backends — if you hit garbled output elsewhere, check this setting first.

## `--verbosity 0` makes llama-server exit silently

`llama-server -lv 0` exits with code 1 without printing anything. The panel enforces a minimum value of 1 (default 3) and ignores stored values below 1 when building the command line.

## Unknown multimodal projector (`unknown projector type`)

A `mmproj` file newer than the installed llama.cpp build can fail to load (`load_hparams: unknown projector type ...`). The run page shows this hint. Either set `mmproj` to none in the preset (text-only) or update the llama.cpp repository and rebuild.

## GPU memory estimator is approximate

The preset page shows estimated VRAM/RAM usage. Overhead constants are empirical defaults (`FIXED_GPU_MIB`, `SPEC_EXTRA_MIB`, `CPU_COMPUTE_MIB` in `services/estimate.py`) and can be overridden with `LLAMA_PANEL_EST_GPU_OVERHEAD_MIB`, `LLAMA_PANEL_EST_SPEC_EXTRA_MIB`, `LLAMA_PANEL_EST_CPU_COMPUTE_MIB`. Always confirm with the actual numbers in llama-server's load log.
