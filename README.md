# llama-panel

[![CI](https://github.com/exrun/llama-panel/actions/workflows/ci.yml/badge.svg)](https://github.com/exrun/llama-panel/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

A desktop panel (GTK4 + libadwaita) for managing **llama.cpp** on Linux: repositories, build profiles, runnable versions, local models and launch presets — with a built-in `llama-server` supervisor.

> Not affiliated with [ggml-org/llama.cpp](https://github.com/ggml-org/llama.cpp).

![Presets page](docs/screenshots/presets.png)

## Features

- **Repositories** — register existing llama.cpp git clones; fetch and see ahead / behind / diverged status plus uncommitted changes; fast-forward, switch to a tag/commit and pin it, or roll back.
- **Builds** — hardware-aware build profiles (ROCm/HIP, Vulkan, CUDA, CPU; Metal on macOS), one-click *Build & Install*, streaming logs with cancel, failure hints for common toolchain problems.
- **Versions** — every build is installed into its own directory (`bin/` + shared libraries) and registered as a runnable version; you can also import an existing binary directory (e.g. a downloaded Vulkan release).
- **Models** — add any number of model directories (LM Studio, Hugging Face cache or plain folders); scans `.gguf` files, reads GGUF metadata and tensor tables (quantization, architecture, context, layers, shards, mmproj, MTP heads, DFlash drafts) and estimates VRAM/RAM usage for a preset.
- **Presets** — version + model + run parameters saved together with a live command preview. Speculative decoding support (MTP / DFlash) is detected per model and only the applicable parameters are shown.
- **Run** — start/stop `llama-server` inside the panel, stream logs, wait for `/health`, open the bundled Web UI, restart the last preset after it stops.

| Repositories | Models | Run |
|---|---|---|
| ![Repositories page](docs/screenshots/repos.png) | ![Models page](docs/screenshots/models.png) | ![Run page](docs/screenshots/run.png) |

## Platform support

| Platform | Status in v0.1 |
|---|---|
| Linux (Debian/Ubuntu 22.04+, Arch) | **Supported** — `.deb`, relocatable tarball, `PKGBUILD`, `make install` |
| Windows 10/11 x64 | Not released yet — service layer has a `platform/windows.py` adapter; UI toolkit migration planned (see [Roadmap](#roadmap)) |
| macOS (Intel / Apple Silicon) | Not released yet — service layer has a `platform/darwin.py` adapter and a Metal build profile; UI toolkit migration planned |

Requirements (Linux): Python ≥ 3.10, PyGObject (`python3-gi`), GTK ≥ 4.6 (`gir1.2-gtk-4.0`), libadwaita ≥ 1.1 (`gir1.2-adw-1`).

Optional, only needed for building llama.cpp from source: `git`, `cmake`, `ninja-build`, a C/C++ compiler, and the backend toolchain — `glslc` + `libvulkan-dev` for Vulkan, ROCm (`hipcc`/`hipconfig`) for HIP, CUDA Toolkit (`nvcc`) for CUDA.

## Install

### Debian / Ubuntu package

Download `llama-panel_<version>_all.deb` from [Releases](https://github.com/exrun/llama-panel/releases) and run:

```bash
sudo apt install ./llama-panel_<version>_all.deb
llama-panel
```

### Relocatable tarball

```bash
tar -xzf llama-panel-<version>-linux.tar.gz
./llama-panel-<version>/bin/llama-panel
```

### From source (user-level, no sudo)

```bash
make install        # installs to ~/.local (bin, lib, .desktop, icon)
llama-panel
make uninstall
```

### Arch Linux

`packaging/linux/arch/PKGBUILD` is provided (update `sha256sums` for a tagged release):

```bash
cd packaging/linux/arch && makepkg -si
```

## Usage

1. **Repositories** → *Add repository* → pick your `llama.cpp` clone. Build profiles for the detected backends are created automatically.
2. Click *Build & Install* on a profile. The result appears on the **Versions** page as an independent, runnable version.
3. **Models** → *Add source* → pick a directory containing `.gguf` files; the panel scans it (model metadata, shards, mmproj, paired DFlash / MTP draft files).
4. **Presets** → *New preset* → choose version, model and parameters. The speculative-decoding section adapts to the selected model.
5. **Run** → *Start*. The panel waits for `llama-server`'s `/health` check, then offers *Open Web UI*. After stopping, use *Restart* to start the same preset again.

## Data locations

| Path (Linux, XDG) | Content |
|---|---|
| `~/.config/llama-panel/config.json` | repositories, build profiles, versions, model sources, presets |
| `~/.local/share/llama-panel/installs/<name>/` | installed versions (`bin/`, libraries, `install.json`) |
| `~/.local/state/llama-panel/logs/` | build and server logs |
| `~/.cache/llama-panel/` | model metadata cache, flag cache |

`LLAMA_PANEL_CONFIG_DIR`, `LLAMA_PANEL_DATA_DIR`, `LLAMA_PANEL_STATE_DIR` and `LLAMA_PANEL_CACHE_DIR` override these locations (used by tests and portable setups). macOS and Windows use the native per-user directories (`~/Library/...`, `%APPDATA%` / `%LOCALAPPDATA%`).

## How it works

### Build backends

Backends are declarative (`llama_panel/data/build_profiles.json`): each entry declares its label, supported operating systems, required toolchain and CMake variables. `builder.py` renders the template (e.g. `GPU_TARGETS=${arch}`) and adds common release flags.

- **HIP** — the gfx architecture is detected via `rocminfo`; `GGML_HIP_MMQ_MFMA` is enabled only for CDNA architectures (gfx908/gfx90a/gfx94x/gfx950) and disabled for Vega/RDNA.
- **Vulkan** — requires `glslc`, Vulkan headers and loader.
- **CUDA** — enabled when `nvcc` is found.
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
python3 -m pip install --user pytest ruff   # dev tools
make test        # pytest (no display required; service/platform tests only)
make lint        # ruff check + format --check
make run         # launch with your real config
make deb         # build dist/llama-panel_<version>_all.deb
make tarball     # build dist/llama-panel_<version>-linux.tar.gz
```

Use temporary config directories for manual testing:

```bash
LLAMA_PANEL_CONFIG_DIR=/tmp/lp/config LLAMA_PANEL_DATA_DIR=/tmp/lp/data \
LLAMA_PANEL_STATE_DIR=/tmp/lp/state LLAMA_PANEL_CACHE_DIR=/tmp/lp/cache make run
```

Architecture notes: [docs/architecture.md](docs/architecture.md). Contributions: [CONTRIBUTING.md](CONTRIBUTING.md).

## Roadmap

- **v0.1** (current) — Linux release: `.deb`, tarball, `PKGBUILD`; service layer portability for Windows/macOS; tests + CI.
- **v0.2** — cross-platform UI (planned: PySide6) and Windows/macOS installers.
- Later — UI internationalization (English/Chinese), signed releases, additional build backends.

## License

[MIT](LICENSE) © llama-panel contributors.
