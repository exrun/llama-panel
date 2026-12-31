# llama-panel

[![CI](https://github.com/exrun/llama-panel/actions/workflows/ci.yml/badge.svg)](https://github.com/exrun/llama-panel/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

A cross-platform desktop panel (Qt 6 / PySide6) for managing **llama.cpp** on Linux and Windows: repositories, build profiles, runnable versions, local models and launch presets — with a built-in `llama-server` supervisor.

> Not affiliated with [ggml-org/llama.cpp](https://github.com/ggml-org/llama.cpp).

![Presets page](docs/screenshots/presets.png)

## Features

- **Environment check** — on startup and on the **Environment** page the panel checks Git, CMake, the C/C++ compiler and GPU toolchains, and verifies each one is actually usable (runs `--version`, checks CMake Modules, `cl.exe`/MSVC headers, `nvcc`, `glslc`, `hipcc`). Each component shows its state — *ready*, *not installed*, *incomplete/unusable* or *not applicable* — together with the usability check result. Missing tools show a download size and an *Install* button; incomplete or broken installs (e.g. an interrupted CMake extraction) are flagged as *incomplete* and offer *Clean & reinstall*, which removes panel-managed remnants and cached downloads first. Panel-managed CMake/MinGit can be *deleted* to return to the not-installed state; after deleting tools outside the panel, *Re-detect* updates the state. ROCm / HIP SDK detection scans every installed version (`C:\Program Files\AMD\ROCm\<version>`, `/opt/rocm-*`, …) and shows GPU-aware version advice from the graphics card's gfx target (e.g. RDNA4 RX 9000 needs ROCm 6.4+, gfx1030 on Windows is supported only up to HIP SDK 6.x; Polaris is unsupported by official ROCm 5.x+, but a ROCm 5.7 community/patched SDK shipping gfx803 kernels automatically enables the gfx803 compatibility build); an installed ROCm that does not support the detected GPU is flagged as incompatible.
- **Repositories** — click *Download official repo* to shallow-clone the latest [ggml-org/llama.cpp](https://github.com/ggml-org/llama.cpp) to `~/llama.cpp` automatically, or register existing clones; fetch and see ahead / behind / diverged status plus uncommitted changes; fast-forward, switch to a tag/commit and pin it, or roll back.
- **Builds** — hardware-aware build profiles (ROCm/HIP, Vulkan, CUDA, CPU; Metal on macOS), one-click *Build & Install*, streaming logs with cancel, failure hints for common toolchain problems. If a required tool (Git, CMake, MSVC Build Tools, CUDA Toolkit, Vulkan SDK, …) is missing, the panel asks to install it and continues the build automatically after installation. On Windows it uses the Visual Studio generator, `--config Release` and the detected CUDA architecture automatically.
- **Versions** — every build is installed into its own directory (`bin/` + shared libraries) and registered as a runnable version; you can also import an existing binary directory (e.g. a downloaded Vulkan release).
- **Models** — add any number of model directories (LM Studio, Hugging Face cache or plain folders); scans `.gguf` files, reads GGUF metadata and tensor tables (quantization, architecture, context, layers, shards, mmproj, MTP heads, DFlash drafts) and estimates VRAM/RAM usage for a preset.
- **Presets** — version + model + run parameters saved together with a live command preview. Speculative decoding support (MTP / DFlash) is detected per model and only the applicable parameters are shown.
- **Run** — start/stop `llama-server` inside the panel, stream logs, wait for `/health`, open the bundled Web UI, restart the last preset after it stops.

| Repositories | Environment | Run |
|---|---|---|
| ![Repositories page](docs/screenshots/repos.png) | ![Environment page](docs/screenshots/environment.png) | ![Run page](docs/screenshots/run.png) |

## Platform support

| Platform | Status |
|---|---|
| Linux (Debian/Ubuntu 22.04+, Arch) | **Supported** — `.deb` (self-contained bundle), relocatable tarball, `PKGBUILD`, source install |
| Windows 10/11 x64 | **Supported** — portable `.zip` and Inno Setup installer (self-contained, no Python needed) |
| macOS (Intel / Apple Silicon) | Not packaged yet — uses the same Qt UI; the service layer already has a `darwin` adapter and Metal build profile |

Prebuilt bundles ship Python and Qt; nothing needs to be installed. Tools for building llama.cpp from source (`git`, `cmake`, a C/C++ compiler, CUDA Toolkit, Vulkan SDK, Xcode Command Line Tools, …) can be downloaded and installed from inside the panel on the **Environment** page or when a build reports them missing. Administrator rights are requested through the system dialog when needed (UAC on Windows, polkit/`pkexec` or `sudo` on Linux, the Xcode install prompt on macOS).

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

1. **Repositories** → *Download official repo* → confirm: the latest `llama.cpp` is cloned to `~/llama.cpp` and added with build profiles for the detected backends. If Git is missing the panel offers to install it first. You can still use *Add repository* for an existing clone.
2. **Build & Install** on a profile. If Git / CMake / MSVC Build Tools / CUDA Toolkit / Vulkan SDK are missing, the panel lists them with download sizes and asks for confirmation, installs them automatically, then continues the build. The result appears on the **Versions** page as an independent, runnable version.
3. **Environment** — at any time, inspect hardware and every toolchain component (Git, CMake, compiler, CUDA, Vulkan, ROCm), click *Install* for a single missing tool or *Install all missing tools*, and *Re-detect* after installing something outside the panel. On startup the panel checks the environment: missing basic tools always open a prompt, and missing GPU backend tools for detected GPUs are reported with an option to stop prompting.
4. **Models** → *Add source* → pick a directory containing `.gguf` files; the panel scans it (model metadata, shards, mmproj, paired DFlash / MTP draft files).
5. **Presets** → *New preset* → choose version, model and parameters. The speculative-decoding section adapts to the selected model.
6. **Run** → *Start*. The panel waits for `llama-server`'s `/health` check, then offers *Open Web UI*. After stopping, use *Restart* to start the same preset again.

### Automatic toolchain installation

| Tool | Windows | Linux | macOS |
|---|---|---|---|
| Git | Portable MinGit downloaded into the panel data dir (no admin) | `apt-get` / `dnf` / `pacman` / `zypper` | Xcode Command Line Tools |
| CMake | Official portable zip from GitHub (no admin) | Official portable tarball from GitHub (no admin) | Official universal tarball from GitHub (no admin) |
| C/C++ compiler | Visual Studio 2022 Build Tools (`VCTools` workload + Windows SDK, UAC) | `build-essential` / `base-devel` / `gcc gcc-c++ make` | Xcode Command Line Tools |
| CUDA Toolkit | `winget` package `Nvidia.CUDA` (UAC) | NVIDIA CUDA repo on Ubuntu/Debian (fallback: distro `nvidia-cuda-toolkit`), `cuda` on Arch, repo on Fedora | — |
| Vulkan SDK | LunarG official installer downloaded with progress + SHA256 verification, silent install (UAC ~280 MB) | `libvulkan-dev vulkan-tools shaderc/glslc` (apt), `vulkan-* shaderc` (pacman) | Manual (Metal is native) |
| ROCm / HIP | Manual HIP SDK | Arch `rocm-hip-sdk`; other distros manual | — |

Tools installed by the panel are placed in the standard system location or under the panel's data directory (`tools/`); downloads are cached in `cache/downloads/`. Windows PATH and known install locations are refreshed automatically, so tools installed with `winget install cmake` are picked up even if the panel was already running — or press *Re-detect* on the Environment page.

**Download routing (China-friendly):** before every GitHub download the panel tests the available routes concurrently — domestic GitHub mirrors (ghproxy.net, gh-proxy.com, ghfast.top, …), the detected system proxy (environment variables, Windows registry proxy settings, macOS `scutil --proxy`, GNOME `gsettings`) and a direct connection — then uses the fastest working route. If that route fails mid-download it falls back to the next-fastest route, then retries. GitHub release metadata uses the same route selection, with a bundled fallback version if the API is unreachable.

**Progress:** downloads stream with a live percentage in the task banner and log lines every 5% (or every 2 seconds) showing downloaded/total size, current speed and estimated time remaining. Indeterminate phases (for example winget installing the CUDA Toolkit) show an animated progress bar, elapsed time in the banner, and a heartbeat log line every 15 seconds so the app never looks frozen.

Sizes are shown before installing. Expect roughly 60 MB for CMake, 50 MB for MinGit, 280 MB for the Vulkan SDK, 3–4 GB for CUDA and 4–8 GB for MSVC Build Tools. Installation requires an internet connection; cancelling the administrator prompt aborts safely.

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

- **HIP** — the gfx architecture is detected via `rocminfo`; `GGML_HIP_MMQ_MFMA` is enabled only for CDNA architectures (gfx908/gfx90a/gfx94x/gfx950) and disabled for Vega/RDNA. When the GPU is gfx803 (e.g. RX 580 / RX 590) and the installed ROCm 5.x SDK's rocBLAS ships gfx803 kernels, an auto-detected gfx803 legacy mode builds the current llama.cpp checkout (no old-tag pin) on community ROCm 5.7: on Windows it switches to ROCm clang 17 + Ninja with a compatible MSVC STL (`C:\Tools\MSSTL-14.40`-style headers or `LLAMA_PANEL_MSSTL_DIR`), disables AVX2/FMA/flash-attention and related flags, passes the ROCm 6.3 version gate through a shadow HIP CMake package in the cache dir, and uses the bundled `llama-panel-hip-launcher` helper to pad odd 8-byte kernel argument slots to 16 bytes and avoid the ROCm 5.7 Windows runtime crash. Packaged Windows builds need no external Python; source runs fall back to a verified Python 3.10+ interpreter. Ninja is managed from the Environment page and installs with one click.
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
- **v0.2** (current) — Qt 6 (PySide6) UI for all platforms, Windows portable zip + Inno Setup installer, Windows-ready service layer (no console windows, Job Objects, UTF-8 pipes, MSVC/CUDA build support), environment check + automatic toolchain installation on Windows/Linux/macOS, one-click official llama.cpp download, offscreen UI tests in CI.
- Next — macOS packaging (same Qt UI), UI internationalization (English/Chinese), signed releases, more build options.

## License

[MIT](LICENSE) © llama-panel contributors.
