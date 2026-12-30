# Architecture

This document describes how llama-panel is put together. It is intentionally generic: nothing here depends on a particular machine.

## Layers

```
llama_panel/
├── app.py                  Qt application entry point (single instance, CLI flags, offscreen selftest)
├── platform/               OS adapters (paths, hardware probes, process control)
│   ├── base.py             Platform interface + PosixPlatform + shared probes
│   ├── linux.py            Linux (XDG dirs, rocminfo/lspci, Vulkan ICDs)
│   ├── windows.py          Windows (APPDATA dirs, CIM/PowerShell, taskkill, Job Objects, vswhere)
│   └── darwin.py           macOS (Library dirs, sysctl/system_profiler, Metal)
├── services/               Toolkit-free business logic (unit-testable, no display needed)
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
├── ui_qt/                  Qt 6 (PySide6) interface
│   ├── theme.py            light/dark palettes, stylesheet, Qt palette setup
│   ├── widgets.py          reusable widgets (cards, pills, rows, list items)
│   ├── dialogs.py          confirm/alert, folder picker, ref chooser, profile editor, details
│   ├── window.py           main window, sidebar, task banner, toasts, timers, server lifecycle
│   ├── repos.py installs.py models.py presets.py run.py
│   └── ...                 one module per page
├── assets/                 application icon
└── data/
    ├── arg_specs.json      run parameters (id, flag, type, default, group, when)
    ├── build_profiles.json build backends (os, cmake template, label)
    ├── compat.json         known-problematic parameter combos + scope
    └── diagnostics.json    error pattern → hint
```

`services/` and `platform/` must not import Qt. This is what lets the test suite run on any OS without a display and keeps the business logic reusable.

## How the UI talks to the services

The Qt UI never blocks on background work and never touches widgets from worker threads:

- **Jobs** (`services/tasks.py`): a single-worker `TaskCenter` runs git/import/build/scan jobs. Workers only mutate the config / service state and append to `job.log`. `MainWindow` polls with a 150 ms timer: it updates the progress banner, shows a toast when a job finishes and refreshes the pages.
- **Server** (`services/runtime.py`): `Server` callbacks (`on_line`, `on_state`) fire on background threads and simply push tuples into a `queue.Queue`. The same timer drains it on the main thread: log lines go to the run page, state transitions refresh the status card and raise toasts.
- **Toasts and dialogs** run on the main thread; destructive actions always ask for confirmation (and config-saving known-issue combos ask again before starting).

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
| Directories | `config_dir()`, `data_dir()`, `state_dir()`, `cache_dir()` (env overrides `LLAMA_PANEL_*_DIR` for tests); Linux XDG, macOS `~/Library/...`, Windows `%APPDATA%` / `%LOCALAPPDATA%` |
| Binaries | `exe_suffix()` (`.exe` on Windows), `lib_env_var()` + `prepend_lib_path()` (`LD_LIBRARY_PATH`, `DYLD_LIBRARY_PATH`, `PATH`) |
| Processes | `popen_kwargs()` (POSIX: new session; Windows: `CREATE_NO_WINDOW \| CREATE_NEW_PROCESS_GROUP`), `run_kwargs()` (`CREATE_NO_WINDOW` for probes), `adopt_process()` (Windows Job Object with `KILL_ON_JOB_CLOSE`, so `llama-server` dies with the panel), `signal_process(proc, "int"\|"term"\|"kill")` (process-group signals on POSIX; `CTRL_BREAK` / `terminate` / `taskkill /T /F` on Windows) |
| GLib signals | `register_signals(glib, callback)` (POSIX only; no-op on Windows) |
| Hardware | `cpu()`, `memory_total_mib()`, `gpu_total_mib()`, `gpus()`, `rocm()`, `cuda()`, `vulkan()`, `tools()` |
| Git | `git_env()` (disables prompts, sets `LC_ALL=C`) |

Hardware probes use native tools per OS: Linux reads `/proc`, `/sys/class/drm`, `rocminfo`, `lspci`, Vulkan ICDs; Windows uses PowerShell CIM queries, `ctypes` (`GlobalMemoryStatusEx`), `nvidia-smi`, `vulkan-1.dll`, `vswhere.exe`; macOS uses `sysctl`, `system_profiler`. Every probe returns the same dict shape so `services/` never branches on the OS.

All piped subprocesses read output as UTF-8 (`errors="replace"`) — on Chinese Windows the default locale encoding (cp936) would otherwise corrupt paths or crash on model logs.

## Build pipeline (`builder.py`)

1. `preflight()` — toolchain presence, backend/OS support, writable build dir, free disk space, backend-specific requirements (VS Build Tools / `cl` on Windows, `glslc`/Vulkan headers, ROCm, `nvcc`).
2. `resolve_vars()` — common Release flags + backend template from `build_profiles.json` + per-arch rules (e.g. `GGML_HIP_MMQ_MFMA` only on CDNA; `CMAKE_CUDA_ARCHITECTURES` from the detected GPU) + user overrides.
3. `cmake -S repo -B build-dir -G <generator> [-A x64] -D...` → `cmake --build ... --parallel N [--config Release]` (the config flag is added for multi-config generators such as Visual Studio/Xcode), streaming output into the job log (progress parsed from `[n/m]`).
4. `_artifact_dir()` locates binaries in `bin/` or `bin/<Config>/`; they are copied to `installs/<slug>-<commit7>/` (skip `test-*`, static libs, debug symbols), with an `install.json` manifest.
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

`Server` wraps `subprocess.Popen` with platform-specific process flags, streams stdout/stderr (UTF-8) to a ring buffer + log file, polls `/health` until ready (or timeout), and stops gracefully: `int` → wait → `term` → wait → `kill`. State values: `starting`, `ready`, `stopping`, `stopped`, `error`. The run page renders one of three cards (active / stopped / failed); stopped and failed cards offer *Restart* with the same preset and freeze the uptime.

## Packaging

- **Bundles**: PyInstaller onedir spec (`packaging/llama-panel.spec`, entry `packaging/entry.py`) produces `llama-panel` (Linux) or `llama-panel.exe` (Windows) with `_internal/` containing Python, Qt and the data files. `make bundle` / `packaging/windows/build.ps1`.
- **Linux**: `make deb` wraps the bundle into `/usr/lib/llama-panel` + `/usr/bin/llama-panel` (`packaging/linux/build_deb.sh`); `make tarball` ships the raw bundle; the Arch `PKGBUILD` installs from source against the distro's `pyside6`, as does `make install`.
- **Windows**: `build.ps1` builds the bundle, runs the offscreen selftest and zips it; `llama-panel.iss` builds the Inno Setup installer.
- **CI**: `.github/workflows/ci.yml` runs ruff + pytest on Linux/Windows/macOS with Qt offscreen; `release.yml` builds Linux + Windows artifacts on tag push and publishes them to a GitHub Release.

## Testing

`tests/` never requires a display:

- synthetic GGUF files (`tests/gguf_util.py`) cover metadata, shards, mmproj/draft pairing and MTP/DFlash detection;
- temporary git repositories cover fetch/fast-forward/tag/rollback/dirty state;
- a fake HTTP server script covers the runtime state machine (ready / failure / stop);
- fake `rocminfo`/`hipconfig` output covers the Linux platform probe;
- fake `llama-cli`/`llama-server` shell scripts cover install probing (skipped on Windows);
- `tests/test_ui_qt.py` drives the real Qt main window with `QT_QPA_PLATFORM=offscreen`: renders every page, checks the speculative-decoding/preview logic and runs start → stop → restart against the fake server.

`python3 -m llama_panel --selftest --out <dir>` renders all pages to PNG headlessly (used locally and by the Windows build script) and is also handy for manual UI checks.
