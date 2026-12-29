# Architecture

This document describes how llama-panel is put together. It is intentionally generic: nothing here depends on a particular machine.

## Layers

```
llama_panel/
├── app.py                  Adw.Application entry point, CSS, signal wiring
├── platform/               OS adapters (paths, hardware probes, process control)
│   ├── base.py             Platform interface + PosixPlatform + shared probes
│   ├── linux.py            Linux (XDG dirs, rocminfo/lspci, Vulkan ICDs)
│   ├── windows.py          Windows (APPDATA dirs, CIM/PowerShell, taskkill)
│   └── darwin.py           macOS (Library dirs, sysctl/system_profiler, Metal)
├── services/               GTK-free business logic (unit-testable, no display needed)
│   ├── config.py           JSON config (atomic writes, schema migration)
│   ├── detect.py           hardware/toolchain detection facade (cached)
│   ├── gitrepo.py          fetch / status / fast-forward / checkout / rollback
│   ├── builder.py          profile → CMake → build → install → smoke test
│   ├── installs.py         version registry, binary probing, import, removal
│   ├── models.py           GGUF scanning + metadata/tensor parsing + caches
│   ├── estimate.py         VRAM/RAM estimator for a preset
│   ├── presets.py          arg specs → argv, spec-decoding capabilities, compat rules
│   ├── runtime.py          llama-server process, log streaming, /health, stop
│   └── tasks.py            single-worker job queue with streaming logs + cancel
├── ui/                     GTK4 + libadwaita views (pages, dialogs, widgets)
└── data/
    ├── arg_specs.json      run parameters (id, flag, type, default, group, when)
    ├── build_profiles.json build backends (os, cmake template, label)
    ├── compat.json         known-problematic parameter combos + scope
    └── diagnostics.json    error pattern → hint
```

`services/` and `platform/` must not import `gi` (GTK). This is what lets the test suite run headless on any OS and makes a future non-GTK UI possible without touching the service layer.

## Data model

Everything lives in one user config file (`config.json`, schema versioned):

- **repos** — git clones: path, remote, branch, optional `pin`, cached `last_fetch` state.
- **profiles** — build profiles: repo, backend, arch, build dir, generator, jobs, optional cmake overrides, last build result.
- **installs** — runnable versions: path to `bin/` + libraries, backend, commit, toolchain versions, devices found via `--list-devices`. Built installs are managed; imported ones point at an existing directory.
- **model_sources** — directories to scan for `.gguf` files.
- **presets** — `install_id`, `model`, `mmproj`, `mode` (server/cli), `params` (flat map driven by `arg_specs.json`), `extra_args`.

Derived data (safe to delete) lives under the cache dir: `models.json` (per-file metadata/tensor cache), `index.json` (scanned model list, versioned) and `flags/` (`--help` flag cache per install).

## Platform adapter

`llama_panel/platform.current()` returns the adapter for the running OS. Services go through it for anything OS-specific:

| Concern | Interface |
|---|---|
| Directories | `config_dir()`, `data_dir()`, `state_dir()`, `cache_dir()` (env overrides `LLAMA_PANEL_*_DIR` for tests) |
| Binaries | `exe_suffix()` (`.exe` on Windows), `lib_env_var()` + `prepend_lib_path()` (`LD_LIBRARY_PATH`, `DYLD_LIBRARY_PATH`, `PATH`) |
| Processes | `popen_kwargs()` (new session / process group), `signal_process(proc, "int"\|"term"\|"kill")` (process-group signals on POSIX, `CTRL_BREAK` / `terminate` / `taskkill /T /F` on Windows) |
| GLib signals | `register_signals(glib, callback)` (POSIX only) |
| Hardware | `cpu()`, `memory_total_mib()`, `gpu_total_mib()`, `gpus()`, `rocm()`, `cuda()`, `vulkan()`, `tools()` |
| Git | `git_env()` (disables prompts, sets `LC_ALL=C`) |

Hardware probes use native tools per OS: Linux reads `/proc`, `/sys/class/drm`, `rocminfo`, `lspci`, Vulkan ICDs; Windows uses PowerShell CIM queries, `ctypes` (`GlobalMemoryStatusEx`), `nvidia-smi`, `vulkan-1.dll`; macOS uses `sysctl`, `system_profiler`. Every probe returns the same dict shape so `services/` never branches on the OS.

## Build pipeline (`builder.py`)

1. `preflight()` — toolchain presence, backend/OS support, writable build dir, free disk space, backend-specific requirements.
2. `resolve_vars()` — common Release flags + backend template from `build_profiles.json` + per-arch rules (e.g. `GGML_HIP_MMQ_MFMA` only on CDNA) + user overrides.
3. `cmake -S repo -B build-dir -G <generator> [-A x64] -D...` → `cmake --build ... --parallel N`, streaming output into the job log (progress parsed from `[n/m]`).
4. Copy `build/bin/*` to `installs/<slug>-<commit7>/` (skip `test-*`, static libs, debug symbols), write `install.json`.
5. Smoke test the copied binaries (`--version`, `--list-devices`), record devices/backend, register the install.

Jobs run one at a time via `tasks.TaskCenter`; cancellation sends `"term"` to the process tree.

## Model scanning (`models.py`)

- Walks each source directory (depth ≤ 6, skips dot-directories), groups shards (`-0000N-of-0000M.gguf`), pairs `mmproj*` files and draft models (`dflash-*`, `mtp-*`) by name-token similarity.
- `parse_gguf()` reads the KV section and the tensor-info table with `mmap` (bounded budget): architecture, context, layers, head counts, KV-cache metadata, per-tensor sizes for the estimator, plus speculative-decoding facts:
  - MTP: tensor `blk.<block_count-1>.nextn.eh_proj.weight` (same rule as llama.cpp).
  - `role="mtp_draft"`: same tensor but no `blk.0.*` (MTP-only sidecar file).
  - `role="dflash_draft"`: `general.architecture == "dflash"` (variant `dflash2` when `selector_hidden.weight` exists).
- Results are cached per file by `(size, mtime)` with a cache version; the index carries its own version and is rescanned automatically when stale.

## Presets (`presets.py`)

`build_argv()` merges defaults with the preset's `params` and emits flags in order: server host/port, model, mmproj, speculative decoding (`--spec-type`, optional `-md`, `--spec-draft-*` filtered by `when.spec_type`), then every spec item from `arg_specs.json` that applies to the mode/spec type. `unknown_flags()` compares long flags against the installed version's `--help`; `compat_warnings()` evaluates `compat.json` rules; `validate()` blocks missing model/draft files, bad ports and invalid spec settings.

## Runtime (`runtime.py`)

`Server` wraps `subprocess.Popen` with platform-specific process-group creation, streams stdout/stderr to a ring buffer + log file, polls `/health` until ready (or timeout), and stops gracefully: `int` → wait → `term` → wait → `kill`. State values: `starting`, `ready`, `stopping`, `stopped`, `error`. The run page renders one of three cards (active / stopped / failed); stopped and failed cards offer *Restart* with the same preset and freeze the uptime.

## Testing

`tests/` only imports `llama_panel.services` and `llama_panel.platform`:

- synthetic GGUF files (`tests/gguf_util.py`) cover metadata, shards, mmproj/draft pairing and MTP/DFlash detection;
- temporary git repositories cover fetch/fast-forward/tag/rollback/dirty state;
- a fake HTTP server script covers the runtime state machine (ready / failure / stop);
- fake `rocminfo`/`hipconfig` output covers the Linux platform probe;
- fake `llama-cli`/`llama-server` shell scripts cover install probing (skipped on Windows).

The GTK UI is not imported by the tests; run `make run` or `python3 -m llama_panel --page <installs|repos|models|presets|run>` to exercise it manually.
