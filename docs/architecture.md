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
│   ├── compat.py           cross-toolchain compatibility rules (CUDA/MSVC, llama.cpp/ROCm)
│   ├── rocm_support.py     GPU-aware ROCm advice, gfx803 legacy-mode detection
│   ├── installs.py         version registry, binary probing, import, removal
│   ├── models.py           GGUF scanning + metadata/tensor parsing + caches
│   ├── estimate.py         VRAM/RAM estimator for a preset
│   ├── presets.py          arg specs → argv, spec-decoding capabilities, compat rules
│   ├── runtime.py          llama-server process, log streaming, /health, stop
│   ├── downloader.py       mirror/proxy/direct speed-test routing + progress streaming
│   ├── toolchain.py        environment checks + cross-platform toolchain installation
│   └── tasks.py            single-worker job queue with streaming logs + cancel
├── ui_qt/                  Qt 6 (PySide6) interface
│   ├── theme.py            light/dark palettes, point-size font setup, stylesheet, palette
│   ├── widgets.py          reusable widgets (cards, pills, rows, list items)
│   ├── dialogs.py          confirm/alert, folder picker, ref chooser, profile editor, details
│   ├── window.py           main window, sidebar, task banner, toasts, timers, server lifecycle
│   ├── repos.py installs.py environment.py models.py presets.py run.py
│   └── ...                 one module per page
├── assets/                 application icon
└── data/
    ├── arg_specs.json      run parameters (id, flag, type, default, group, when)
    ├── build_profiles.json build backends (os, cmake template, label)
    ├── compat.json         known-problematic parameter combos + scope
    ├── diagnostics.json    error pattern → hint
    ├── hip_legacy_compile.py  ROCm 5.7 / gfx803 compiler launcher (kernel-arg 16-byte padding)
    └── (packaged) llama-panel-hip-launcher.exe  bundled console helper built from the script above
```

`services/` and `platform/` must not import Qt. This is what lets the test suite run on any OS without a display and keeps the business logic reusable.

## How the UI talks to the services

The Qt UI never blocks on background work and never touches widgets from worker threads:

- **Jobs** (`services/tasks.py`): a single-worker `TaskCenter` runs git/import/build/scan/toolchain/clone jobs. Workers only mutate the config / service state and append to `job.log`; refreshed detection info is passed back through `job.result["info"]`. `MainWindow` polls with a 150 ms timer: it updates the progress banner, shows a toast when a job finishes, applies refreshed info and refreshes the pages.
- **Fonts** (`ui_qt/theme.py`): `apply_font()` picks an explicit CJK-capable UI font per OS and sets a point size; all stylesheet font sizes are in `pt` so label metrics match rendered glyphs on Windows high-DPI displays (avoids clipped text).
- **Server** (`services/runtime.py`): `Server` callbacks (`on_line`, `on_state`) fire on background threads and simply push tuples into a `queue.Queue`. The same timer drains it on the main thread: log lines go to the run page, state transitions refresh the status card and raise toasts.
- **Toasts and dialogs** run on the main thread; destructive actions always ask for confirmation (and config-saving known-issue combos ask again before starting).

## Data model

Everything lives in one user config file (`config.json`, schema versioned):

- **repos** — git clones: path, remote, branch, optional `pin`, cached `last_fetch` state.
- **profiles** — build profiles: repo, backend, arch, build dir, generator, jobs, optional cmake overrides, last build result.
- **installs** — runnable versions: path to `bin/` + libraries, backend, commit, toolchain versions, devices found via `--list-devices`. Built installs are managed; imported ones point at an existing directory.
- **model_sources** — directories to scan for `.gguf` files.
- **presets** — `install_id`, `model`, `mmproj`, `mode` (server/cli), `params` (flat map driven by `arg_specs.json`), `extra_args`.

Derived data (safe to delete) lives under the cache dir: `models.json` (per-file metadata/tensor cache), `index.json` (scanned model list, versioned), `flags/` (`--help` flag cache per install) and `downloads/` (cached toolchain archives). Panel-installed portable tools live under the data dir in `tools/` (`cmake/`, `git/`).

## Platform adapter

`llama_panel/platform.current()` returns the adapter for the running OS. Services go through it for anything OS-specific:

| Concern | Interface |
|---|---|
| Directories | `config_dir()`, `data_dir()`, `state_dir()`, `cache_dir()` (env overrides `LLAMA_PANEL_*_DIR` for tests); Linux XDG, macOS `~/Library/...`, Windows `%APPDATA%` / `%LOCALAPPDATA%` |
| Binaries | `exe_suffix()` (`.exe` on Windows), `lib_env_var()` + `prepend_lib_path()` (`LD_LIBRARY_PATH`, `DYLD_LIBRARY_PATH`, `PATH`) |
| Processes | `popen_kwargs()` (POSIX: new session; Windows: `CREATE_NO_WINDOW \| CREATE_NEW_PROCESS_GROUP`), `run_kwargs()` (`CREATE_NO_WINDOW` for probes), `adopt_process()` (Windows Job Object with `KILL_ON_JOB_CLOSE`, so `llama-server` dies with the panel), `signal_process(proc, "int"\|"term"\|"kill")` (process-group signals on POSIX; `CTRL_BREAK` / `terminate` / `taskkill /T /F` on Windows) |
| GLib signals | `register_signals(glib, callback)` (POSIX only; no-op on Windows) |
| Hardware | `cpu()`, `memory_total_mib()`, `gpu_total_mib()`, `gpus()`, `rocm()`, `cuda()`, `vulkan()`, `tools()` |
| Tools | `managed_tools_dir()` (`data_dir()/tools`, used for panel-downloaded CMake/MinGit), `_prepend_env_path()` for putting newly found tool directories on `PATH` |
| Git | `git_env()` (disables prompts, sets `LC_ALL=C`) |

Hardware probes use native tools per OS: Linux reads `/proc`, `/sys/class/drm`, `rocminfo`, `lspci`, Vulkan ICDs; Windows uses PowerShell CIM queries, `ctypes` (`GlobalMemoryStatusEx`), `nvidia-smi`, `vulkan-1.dll`, `vswhere.exe`, and refreshes `PATH` from the registry plus standard install locations so tools installed with `winget` are found without restarting; macOS uses `sysctl`, `system_profiler`, `xcode-select` and avoids invoking `/usr/bin` shims when Command Line Tools are missing. Every probe returns the same dict shape so `services/` never branches on the OS.

## Environment check and toolchain installation (`services/toolchain.py`)

`status(info)` turns the detected state into component entries (`git`, `cmake`, `compiler`, `cuda`, `vulkan`, `rocm`) with `ok`, `state` (`ready` / `missing` / `broken` / `unavailable`), `check` (usability result text), `problems`, `removable`, `applicable`, `required`, `installable`, download size, admin requirement and detail text. The platform probes actually run each tool (`probe_tool()` in `platform/base.py`, `--version` must exit 0 with output): CMake additionally requires its `share/cmake*/Modules` directory (`cmake_resources_present`), Windows MSVC runs `cl.exe` and checks `vcruntime.h`, CUDA requires `nvcc --version` to parse a release, Vulkan requires `glslc --version` plus headers and loader, ROCm requires `hipcc` to run and `hipconfig -R`. A component that is found but fails verification becomes `broken` (never `ok`), so partial/interrupted installs (e.g. truncated `cmake.exe`) are shown as *incomplete* instead of *installed*. `missing_for_profile(profile, info)` selects the required base tools plus the toolchain of the profile's backend from all non-`ready` entries.

- On the **Environment** page each missing entry has a *Install / 一键安装* button, each broken entry has *Clean & reinstall / 清理并重装* (and panel-managed CMake/MinGit entries also have a *Delete / 删除* button), and each row shows the install state pill plus the usability check line. *Install all missing tools* and *Clean & reinstall* queue the corresponding base tools. `cleanup_component()` removes the panel-owned directories (`tools/cmake`, `tools/git`, `*.extract` staging dirs) and matching cached downloads for broken components; system-wide installs are not deleted (reinstall runs the installer again to overwrite/repair). After deletion the component returns to `missing` and can be installed with one click; after an external deletion *Re-detect* reports it as `missing`. On startup `MainWindow.environment_check_on_startup()` opens a dialog pointing to this page when base tools are missing or broken.
- Clicking *Build & Install* on a repository refreshes tool state (Windows registry/PATH + known locations), calls `missing_for_profile()` and, if anything is missing or broken, shows a confirmation with sizes/reasons; the same build job then runs `install_and_verify()` (clean broken remnants → install → fresh `detect(force=True)` → verify all requested components by re-probing) and continues into `builder.build()` with the refreshed info. If verification still fails, `job.result["verify_failed"]` is populated and the UI prompts *Clean remnants & reinstall* (which queues `reinstall_tools()`).
- Installation mechanisms: portable CMake from GitHub releases on all platforms; portable MinGit on Windows; Visual Studio 2022 Build Tools bootstrapper (UAC, `VCTools` workload + Windows SDK); CUDA via `winget` (`Nvidia.CUDA`, treating winget's `0x8A15002B` already-installed/no-upgrade code as "verify actual state") on Windows, NVIDIA repo / distro package on Linux; Vulkan SDK on Windows by downloading the LunarG official installer (`vulkan.lunarg.com/sdk/files.json` → versioned URL, size + SHA256 verified, streamed with progress via the same route selector) and running `install --accept-licenses --default-answer --confirm-command` elevated, distro packages on Linux; Linux package managers (`apt-get`/`dnf`/`pacman`/`zypper`) through `pkexec` or passwordless `sudo` (or directly when root); Xcode Command Line Tools (`xcode-select --install`, waiting for the GUI install to finish) on macOS. Downloads are cached under `cache/downloads/`.
- **Windows Vulkan detection** searches `%VULKAN_SDK%`, `C:\VulkanSDK\<version>` (LunarG's default install root), `%ProgramFiles%\VulkanSDK\*` and checks `Bin\glslc.exe`, `Include\vulkan\vulkan.h` and `System32\vulkan-1.dll`; Windows `PATH` refresh also adds SDK `Bin` directories from those roots.
- **ROCm / HIP SDK detection and GPU compatibility** (`platform/base.py#rocm`, `services/rocm_support.py`): ROCm roots are discovered from `HIP_PATH`/`HIP_DIR`/`ROCM_PATH`, `%ProgramFiles%\AMD\ROCm\<version>` (Windows, newest first) and `/opt/rocm`, `/opt/rocm-*` (Linux); `<root>/bin` is added to `PATH` and both `HIP_PATH`/`ROCM_PATH` are exported (overwriting stale values). Windows HIP SDK batch tools (`hipcc.BAT`, `hipconfig.bat`) are launched by full path via `cmd /c` (`base.run_tool_path`), and POSIX-looking `hipconfig -R/-l` output (the `/opt/rocm` fallback when `ROCM_PATH` is unset) is ignored on Windows. Usability requires a working `hipcc --version` and a `clang++`/`amdclang++` compiler (`hipconfig -R/-l` only refines root/library paths). `rocm_support.rocm_advice(info)` maps the GPU gfx target (from `rocminfo`/`amdgpu-arch`/`hipInfo` or the GPU marketing name) to the supporting ROCm/HIP SDK version range; the Environment page shows the advice (适配建议) and marks an installed ROCm that does not support the detected GPU as incompatible (`broken`) rather than ready. The ROCm probe also records `clang_version`/`clang_major` (parsed from `hipcc --version` / `clang++ --version`), `clang_c` (the `clang.exe` sibling of `clang++.exe`), `supports_gfx803` (whether the root's rocBLAS libraries contain gfx803 kernel files) and `compat_stl` (a Clang-compatible MSVC STL header tree such as `C:\Tools\MSSTL-14.40`, env `LLAMA_PANEL_MSSTL_DIR`; needed because VS 2026 STL 14.5x requires Clang 20+ while ROCm 5.7 ships Clang 17). When the GPU is gfx803 and the installed ROCm 5.x SDK ships gfx803 kernels, `rocm_support.legacy_mode(info)` is true: `rocm_advice()`/`build_target()` report `level="ok"` with `legacy=True`, the Environment page shows `ROCm ...（gfx803 兼容）` and `...（ROCm 5.7 gfx803 兼容模式）` instead of broken/unsupported, and `compat.hip_compat()` returns `ok=True` with legacy advice even when the checkout requires a newer HIP (e.g. 6.3) — no repo downgrade or pin is suggested.
- **Download routing** (`services/downloader.py`): `system_proxies()` discovers environment proxies plus OS settings (Windows registry `ProxyEnable`/`ProxyServer`, macOS `scutil --proxy`, GNOME `gsettings`); `build_candidates()` orders domestic GitHub mirrors → system proxies → direct. `probe_all()` fetches a bounded range from every candidate concurrently (5 s timeout) and `download_file()` picks the fastest working route, falling back to next-fastest on failure and retrying. GitHub release metadata uses `fetch_json_fastest()` with the same route set and `FALLBACK_RELEASES` in `toolchain.py` as a last resort.
- **Progress and liveness**: the streamed downloader updates `job.progress` (banner percent) and logs size/speed/ETA every 5% or 2 s; `_run_elevated()` on Windows runs the elevated installer in a thread while emitting a heartbeat every 15 s, and the main window banner shows elapsed time for indeterminate jobs. Install components get a sub-range of the job progress so multi-tool installs advance smoothly.
- Manual-only cases (e.g. ROCm on non-Arch Linux, Vulkan SDK on macOS) keep a manual hint/link and are reported before queuing a build instead of failing silently.

## Official repository download

`ReposPage._download_official()` asks for confirmation, targets `gitrepo.default_clone_path()` (`~/llama.cpp`, or the next free `llama.cpp-N`), and runs a background `clone` job (`git clone --depth 1 --progress https://github.com/ggml-org/llama.cpp.git`). Git is installed first if missing. On completion the repository is validated, registered with a snapshot of its sync state and default build profiles, then refreshed via the normal job-finished path. Shallow repositories fetch with `--depth 1` and checkout of an old tag/commit falls back to fetching that ref on demand.

All piped subprocesses read output as UTF-8 (`errors="replace"`) — on Chinese Windows the default locale encoding (cp936) would otherwise corrupt paths or crash on model logs.

## Build pipeline (`builder.py`)

1. `preflight()` — toolchain presence, backend/OS support, writable build dir, free disk space, backend-specific requirements (VS Build Tools / `cl` on Windows, `glslc`/Vulkan headers, ROCm, `nvcc`). On Windows the default generator follows the installed Visual Studio version reported by `vswhere` (`Visual Studio 18 2026` / `17 2022` / `16 2019`); `_effective_generator()` switches a profile whose configured Visual Studio generator is not installed, and a stale `CMakeCache.txt` from the previous generator is cleared before configuring. Windows HIP profiles always use Ninja (managed from the Environment page with one-click portable install; ROCm `clang++` cannot be used with the Visual Studio generator). In gfx803 legacy mode preflight resolves the bundled `llama-panel-hip-launcher` helper (packaged builds) or a verified Python 3.10+ interpreter (source fallback; Store aliases skipped) and verifies the compatibility headers/shadow HIP package. Windows compiler checks also validate Windows SDK / `mt.exe` / `link.exe`, and ROCm checks report Clang/MSSTL status.
2. `resolve_vars()` — common Release flags + backend template from `build_profiles.json` + per-arch rules (e.g. `GGML_HIP_MMQ_MFMA` only on CDNA; `CMAKE_CUDA_ARCHITECTURES` from the detected GPU) + user overrides. For Windows HIP, `_windows_hip_variables()` points `CMAKE_C_COMPILER`/`CMAKE_CXX_COMPILER` at ROCm's `clang.exe`/`clang++.exe` (not `cl.exe`). When the installed ROCm clang is older than 20, or `legacy_mode` is active, it adds `-nostdinc++ -isystem <compat_stl>` (or fallback STL shim flags when no compatible STL is found) and `-O2 -DNDEBUG -D_DLL -D_MT -Xclang --dependent-lib=msvcrt` to the C/C++ flags, and turns off `GGML_NATIVE`, `GGML_AVX`, `GGML_AVX2`, `GGML_FMA`, `GGML_F16C`, `GGML_BMI2`, `GGML_OPENMP`, `GGML_LLAMAFILE` and `GGML_HIP_MMQ_MFMA` (ROCm clang 17's InstCombine crashes on AVX2/FMA `ggml-cpu` code; OpenMP is not shipped by the HIP SDK). In gfx803 legacy mode it also sets `GGML_CUDA_FA=OFF` and `GGML_CCACHE=OFF`, writes compatibility headers `hip/hip_fp8.h` (software E4M3 decode, 2-arg `hipStreamWaitEvent`, `__shfl*_sync`/`__ballot_sync`/`__all_sync`/`__any_sync` macros) and `hip/hip_bf16.h` (CUDA-like bfloat16 class) to `<cache>/hip-legacy/include` (added with `-I`), creates a shadow HIP CMake package in `<cache>/hip-legacy/cmake/hip` (`hip-config.cmake` includes the real ROCm 5.7 config; `hip-config-version.cmake` reports the checkout's required HIP version, e.g. 6.3.0) and passes it as `hip_DIR` when the checkout requires more than the installed ROCm, so llama.cpp's `At least ROCM/HIP V6.3` gate passes without editing the repo; Linux legacy builds get the shadow `hip_DIR` too. It sets `CMAKE_CXX_COMPILER_LAUNCHER` to the packaged `llama-panel-hip-launcher.exe` helper (built from the same `llama_panel/data/hip_legacy_compile.py`), or to the CMake launcher list `<python>;<script>` when running from source; no `.cmd` wrapper is generated. `profile.cmake_vars` cannot override managed keys (compiler/launcher/hip_DIR/flags/GGML feature switches) and attempts are logged as warnings. The launcher intercepts clang++ `-x hip` `.cu` compiles and works around a ROCm 5.7 Windows runtime bug (`amdhip64.dll` access violation when a kernel's user argument block occupies an odd number of 8-byte slots, leaving hidden args at 8 mod 16): it compiles device asm (`--cuda-device-only -S`), pads affected kernels by shifting hidden args +8 (metadata `.offset`s, `.kernarg_segment_size`, `.amdhsa_kernarg_size`, hidden-arg `s_load_dword* ..., s[4:5], 0xOFF` loads, and `s_add_u32 sN, s4, 0xOFF` instructions that materialize a pointer to the hidden-arg area, e.g. for grid/block dimensions; wide loads crossing the boundary are split into `s_load_dword` words), reassembles + lld-links + bundles the device object, then compiles the host side with `-fcuda-include-gpubinary`. Every other compile passes through unchanged. On CMake 4.x the legacy build also sets `CMAKE_POLICY_VERSION_MINIMUM=3.5` so ROCm 5.7's `hip-config.cmake` (which calls `cmake_minimum_required(VERSION 3.3)`) is accepted.
3. Cache fingerprint check (`.llama-panel-build.json`) compares generator/tools/key variables; changed fingerprints or stale caches trigger a full cleanup of known generated artifacts (CMakeCache/CMakeFiles/ninja files/bin/lib/VS outputs) while refusing source trees. `build_env()` constructs a controlled environment (keeps MSVC/SDK/system/proxy variables, prepends detected absolute tool dirs, moves Store alias dirs to the end, merges `profile.env` safely, sets `VSLANG=1033`), and a redacted snapshot is written to logs/manifests. `cmake -S repo -B build-dir -G <generator> [-A x64] -D...` → `cmake --build ... --parallel N [--config Release]` streams output into the durable job log (full file on disk; progress parsed from `[n/m]`; binary output decoded with UTF-8 → locale/GBK fallback; cancellation kills the process tree).
4. `_artifact_dir()` validates `llama-cli`/`llama-server` exists and prefers the active generator layout; `_copy_install()` copies to a staging directory, validates, swaps with backup/rollback, and writes `install.json` (commit captured before configure; includes build snapshot, launcher, runtime paths, verification). `ProfileDialog` recalculates default generator/build_dir when switching backends.
5. `installs.probe()` runs `--version`/`--list-devices` with return-code/timeout/expected-backend checks (GPU builds must see matching GPU devices; no silent CPU fallback), then `verification.verify_install()` performs an optional L3 minimal `llama-cli` inference (`-ngl 99` GPU / `-ngl 0` CPU; model from `LLAMA_PANEL_SMOKE_MODEL` or packaged `smoke.gguf`, otherwise `unverified`). Failed verification marks the build degraded and does not register a default version; `runtime_paths` are recorded so ROCm/CUDA/Vulkan runtime DLLs resolve later.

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
- `tests/test_ui_qt.py` drives the real Qt main window with `QT_QPA_PLATFORM=offscreen`: renders every page, checks the speculative-decoding/preview logic, build missing-tool confirmation/install-then-build flow, download-official button placement and runs start → stop → restart against the fake server;
- `tests/test_toolchain.py` covers component status for Linux/Windows/macOS, installability/package selection, archive extraction, portable CMake installation and `install_and_verify()`;
- `tests/test_downloader.py` covers proxy parsing (Windows/macOS/environment), candidate ordering, fastest-route selection, fallback order, streamed progress/size checks and JSON route fallback without any network access.

`python3 -m llama_panel --selftest --out <dir>` renders all pages to PNG headlessly (used locally and by the Windows build script) and is also handy for manual UI checks.
