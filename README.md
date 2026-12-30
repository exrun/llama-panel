# llama-panel

[![CI](https://github.com/exrun/llama-panel/actions/workflows/ci.yml/badge.svg)](https://github.com/exrun/llama-panel/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

A cross-platform desktop panel (Qt 6 / PySide6) for managing **llama.cpp** on Linux and Windows: repositories, build profiles, runnable versions, local models and launch presets — with a built-in `llama-server` supervisor.

> Not affiliated with [ggml-org/llama.cpp](https://github.com/ggml-org/llama.cpp).

![Presets page](docs/screenshots/presets.png)

## Features

- **Repositories** — register existing llama.cpp git clones; fetch and see ahead / behind / diverged status plus uncommitted changes; fast-forward, switch to a tag/commit and pin it, or roll back.
- **Builds** — hardware-aware build profiles (ROCm/HIP, Vulkan, CUDA, CPU; Metal on macOS), one-click *Build & Install*, streaming logs with cancel, failure hints for common toolchain problems. On Windows it uses the Visual Studio generator, `--config Release` and the detected CUDA architecture automatically.
- **Versions** — every build is installed into its own directory (`bin/` + shared libraries) and registered as a runnable version; you can also import an existing binary directory (e.g. a downloaded Vulkan release).
- **Models** — add any number of model directories (LM Studio, Hugging Face cache or plain folders); scans `.gguf` files, reads GGUF metadata and tensor tables (quantization, architecture, context, layers, shards, mmproj, MTP heads, DFlash drafts) and estimates VRAM/RAM usage for a preset.
- **Presets** — version + model + run parameters saved together with a live command preview. Speculative decoding support (MTP / DFlash) is detected per model and only the applicable parameters are shown.
- **Run** — start/stop `llama-server` inside the panel, stream logs, wait for `/health`, open the bundled Web UI, restart the last preset after it stops.

| Repositories | Models | Run |
|---|---|---|
| ![Repositories page](docs/screenshots/repos.png) | ![Models page](docs/screenshots/models.png) | ![Run page](docs/screenshots/run.png) |

## Platform support

| Platform | Status |
|---|---|
| Linux (Debian/Ubuntu 22.04+, Arch) | **Supported** — `.deb` (self-contained bundle), relocatable tarball, `PKGBUILD`, source install |
| Windows 10/11 x64 | **Supported** — portable `.zip` and Inno Setup installer (self-contained, no Python needed) |
| macOS (Intel / Apple Silicon) | Not packaged yet — uses the same Qt UI; the service layer already has a `darwin` adapter and Metal build profile |

Prebuilt bundles ship Python and Qt; nothing needs to be installed. Optional tools are only needed when building llama.cpp from source: `git`, `cmake`, a C/C++ compiler (MSVC Build Tools on Windows), plus the backend SDK — `glslc` + Vulkan SDK/headers for Vulkan, ROCm for HIP, CUDA Toolkit for CUDA.

Building/running from source needs Python ≥ 3.10 and `PySide6-Essentials` (`pip install PySide6-Essentials`).

## Install

### Windows

Download from [Releases](https://github.com/exrun/llama-panel/releases):

- `llama-panel-<version>-windows-x64-setup.exe` — installer (per-user, optional desktop shortcut), or
- `llama-panel-<version>-windows-x64.zip` — portable, unzip and run `llama-panel.exe`.

The binaries are not code-signed yet, so Windows SmartScreen may ask for confirmation on first launch.

### Debian / Ubuntu

```bash
sudo apt install ./llama-panel_<version>_amd64.deb
llama-panel
```

### Linux tarball

```bash
tar -xzf llama-panel-<version>-linux-x86_64.tar.gz
./llama-panel/llama-panel
```

The bundle needs the usual X11/GL libraries (on Ubuntu/Debian: `libxcb-cursor0 libxkbcommon-x11-0 libgl1 libegl1 libfontconfig1 libdbus-1-3`); the `.deb` declares them as dependencies.

### Arch Linux

`packaging/linux/arch/PKGBUILD` installs from source and depends on `python` + `pyside6`:

```bash
cd packaging/linux/arch && makepkg -si
```

### From source (any supported OS)

```bash
python3 -m pip install PySide6-Essentials
make run            # or: make install (to ~/.local) / make uninstall
```

## Usage

1. **Repositories** → *Add repository* → pick your `llama.cpp` clone. Build profiles for the detected backends are created automatically.
2. Click *Build & Install* on a profile. The result appears on the **Versions** page as an independent, runnable version.
3. **Models** → *Add source* → pick a directory containing `.gguf` files; the panel scans it (model metadata, shards, mmproj, paired DFlash / MTP draft files).
4. **Presets** → *New preset* → choose version, model and parameters. The speculative-decoding section adapts to the selected model.
5. **Run** → *Start*. The panel waits for `llama-server`'s `/health` check, then offers *Open Web UI*. After stopping, use *Restart* to start the same preset again.

## Data locations

| Platform | Config | Installs / cache | Logs |
|---|---|---|---|
| Linux | `~/.config/llama-panel/` | `~/.local/share/llama-panel/`, `~/.cache/llama-panel/` | `~/.local/state/llama-panel/logs/` |
| Windows | `%APPDATA%\llama-panel\` | `%LOCALAPPDATA%\llama-panel\` | `%LOCALAPPDATA%\llama-panel\state\logs\` |
| macOS | `~/Library/Application Support/llama-panel/` | `~/Library/Caches/llama-panel/` | `~/Library/Logs/llama-panel/` |

`LLAMA_PANEL_CONFIG_DIR`, `LLAMA_PANEL_DATA_DIR`, `LLAMA_PANEL_STATE_DIR` and `LLAMA_PANEL_CACHE_DIR` override these locations (used by tests and portable setups).

## How it works

### Build backends

Backends are declarative (`llama_panel/data/build_profiles.json`): each entry declares its label, supported operating systems and CMake variables. `builder.py` renders the template (e.g. `GPU_TARGETS=${arch}`), picks a generator (Ninja, Unix Makefiles, Visual Studio + `-A x64` detected via `vswhere`) and handles multi-config output (`bin/Release/`).

- **HIP** — the gfx architecture is detected via `rocminfo`; `GGML_HIP_MMQ_MFMA` is enabled only for CDNA architectures (gfx908/gfx90a/gfx94x/gfx950) and disabled for Vega/RDNA.
- **Vulkan** — requires `glslc`, Vulkan headers and loader.
- **CUDA** — enabled when `nvcc` is found; the compute capability of the first GPU sets `CMAKE_CUDA_ARCHITECTURES`.
- **Metal** — offered on macOS.
- **CPU** — always available.

Build directories live inside the repository (`build-panel-*`, ignored by llama.cpp's `.gitignore`). Successful builds are copied to `installs/` so deleting a build directory never breaks an installed version.

### Speculative decoding

Detected while scanning GGUF files (matching llama.cpp's `common_speculative_types_from_gguf`):

| Type | Detection rule | Extra arguments in the preset |
|---|---|---|
| MTP (built into main model) | tensor `blk.<block_count-1>.nextn.eh_proj.weight` in the main model | `--spec-type draft-mtp` |
| MTP (sidecar draft) | separate `mtp-*.gguf` with the same architecture, nextn tensor but no `blk.0.*` | `--spec-type draft-mtp -md <draft>` |
| DFlash | paired `dflash-*.gguf` with `general.architecture == "dflash"` | `--spec-type draft-dflash -md <draft>` |

Common spec parameters: `--spec-draft-n-max`, `--spec-draft-n-min`, `--spec-draft-backend-sampling`, `--spec-draft-type-k/v`. DFlash adds `--spec-draft-p-min`, `--spec-draft-sampling`, `--spec-draft-ngl`.

### Parameters and known issues are data

- `llama_panel/data/arg_specs.json` defines every run parameter (id, flag, type, default, group, visibility condition). The UI builds its form from this table; before launch the panel checks long flags against the selected version's `--help`.
- `llama_panel/data/compat.json` holds known-problematic parameter combinations, scoped to backend/architecture where appropriate. They show up as inline hints and a confirmation before starting.
- `llama_panel/data/diagnostics.json` maps build/server error patterns to actionable hints.

See [docs/known-issues.md](docs/known-issues.md) for the current list.

## Development

```bash
python3 -m pip install PySide6-Essentials pytest ruff pyinstaller
make test                 # pytest (Qt runs offscreen; see tests/test_ui_qt.py)
make lint                 # ruff check + format --check
make run                  # launch with your real config
make bundle               # PyInstaller onedir bundle -> dist/llama-panel/
make tarball              # dist/llama-panel-<version>-linux-x86_64.tar.gz
make deb                  # dist/llama-panel_<version>_amd64.deb
```

Headless UI smoke test (renders every page to PNG through Qt's offscreen platform):

```bash
QT_QPA_PLATFORM=offscreen python3 -m llama_panel --selftest --out /tmp/lp-selftest
```

Windows build (from a PowerShell in the repo root, with Python 3.12 + `PySide6-Essentials` + `pyinstaller`):

```powershell
pwsh packaging\windows\build.ps1
# optional installer: ISCC.exe packaging\windows\llama-panel.iss
```

Use temporary config directories for manual testing:

```bash
LLAMA_PANEL_CONFIG_DIR=/tmp/lp/config LLAMA_PANEL_DATA_DIR=/tmp/lp/data \
LLAMA_PANEL_STATE_DIR=/tmp/lp/state LLAMA_PANEL_CACHE_DIR=/tmp/lp/cache make run
```

Architecture notes: [docs/architecture.md](docs/architecture.md). Contributions: [CONTRIBUTING.md](CONTRIBUTING.md).

## Roadmap

- **v0.1** — Linux GTK release (still available under the `v0.1.0` tag).
- **v0.2** (current) — Qt 6 (PySide6) UI for all platforms, Windows portable zip + Inno Setup installer, Windows-ready service layer (no console windows, Job Objects, UTF-8 pipes, MSVC/CUDA build support), offscreen UI tests in CI.
- Next — macOS packaging (same Qt UI), UI internationalization (English/Chinese), signed releases, more build options.

## License

[MIT](LICENSE) © llama-panel contributors.
