# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Fixed

- Windows Vulkan SDK detection now scans LunarG's default `C:\VulkanSDK\<version>` root (in addition to `%VULKAN_SDK%` and `Program Files\VulkanSDK`); previously an installed SDK was reported missing, and winget then returned `0x8A15002B` (`2316632107`, already installed/no applicable update). Winget already-installed codes are now treated as "verify actual state" instead of a hard failure.
- Windows Vulkan SDK installation now downloads the official LunarG installer directly (`vulkan.lunarg.com/sdk/files.json`, versioned URL, size + SHA256 verification) through the fastest-route downloader with percentage progress, then runs the silent installer elevated — replacing the winget path that produced the misleading error.
- Windows CMake generator selection now follows the Visual Studio version reported by `vswhere` (`Visual Studio 18 2026` for VS 18 Build Tools, `Visual Studio 17 2022` for VS 2022, `Visual Studio 16 2019` for VS 2019) instead of always hardcoding `Visual Studio 17 2022`. Machines where only VS 18 Build Tools has the C++ toolset previously failed with `Generator Visual Studio 17 2022 could not find any instance of Visual Studio`. Existing profiles whose configured Visual Studio generator is unavailable are switched automatically (logged) and a stale `CMakeCache.txt` from the old generator is cleared.
- Windows CUDA builds with the Visual Studio generator now configure correctly even when the panel process did not inherit `CUDA_PATH_V<major>_<minor>` (for example a GUI app started before the CUDA Toolkit was installed): `WindowsPlatform.cuda()` sets the versioned variable MSBuild's CUDA build customizations read (`CUDA_PATH_V13_5` for `CUDA\v13.5`) in addition to `CUDA_PATH` and `PATH`.
- Windows CUDA builds no longer flood the log with `warning C4819` (source contains characters not representable in code page 936): the build environment now sets `CL=/utf-8`, so `cl.exe` decodes UTF-8 CUDA/ggml headers as UTF-8 also during nvcc's host-compilation pass (llama.cpp only adds `/utf-8` to C/C++ sources, not CUDA).
- Unit tests no longer depend on the host machine: OS proxy discovery (Windows registry proxy) and installed CUDA Toolkit are isolated in the affected tests.
- Windows font clipping / incomplete labels: UI font is now an explicit CJK-capable family set by point size (Microsoft YaHei UI / PingFang SC / Noto CJK) and all stylesheet font sizes use `pt`; sidebar item height is computed from font metrics; wrapped empty-state text uses a fixed wrapping width.
- Windows tool detection: `WindowsPlatform` refreshes `PATH` from the registry and searches standard install locations for CMake, Git, CUDA, Vulkan SDK and MinGit/CMake managed under the panel data dir; MSVC Build Tools are detected via `vswhere -requires ...VC.Tools.x86.x64`.
- Empty-state descriptions and sidebar spacing regressions on high-DPI fonts.

### Added

- **China-friendly download routing** (`services/downloader.py`): every GitHub download speed-tests domestic mirrors (ghproxy.net, gh-proxy.com, ghfast.top, github.moeyy.xyz, gh.llkk.cc), detected system proxies (environment variables, Windows registry `ProxyEnable`/`ProxyServer`, macOS `scutil --proxy`, GNOME `gsettings`) and direct access concurrently, downloads via the fastest working route, and falls back to the next-fastest route on failure. GitHub API metadata uses the same routing plus bundled fallback release info.
- **Live download progress**: task banner shows download percentage; logs show measured route speeds, chosen route, percent/size/speed/ETA every 5% or 2 seconds. Indeterminate elevated installs (MSVC Build Tools, winget CUDA, Vulkan SDK installer) show an animated bar, elapsed time in the banner and a heartbeat log line every 15 seconds; install progress advances across multi-tool installs.

- **Environment check**: new sidebar page showing Git, CMake, compiler, CUDA, Vulkan and ROCm status with version/path, download size and admin requirement; startup check opens it when basic compile tools are missing, and prompts (with a "don't ask again" option) when GPU backend tools for a detected GPU are missing; "Install" / "Install all missing tools" / "Re-detect" actions.
- **One-click toolchain installation** (`services/toolchain.py`): portable CMake (Windows/Linux/macOS) and MinGit (Windows) downloaded from GitHub; MSVC Build Tools (`VCTools` workload + Windows SDK), CUDA Toolkit (`winget Nvidia.CUDA`) and Vulkan SDK (LunarG official installer, SHA256 verified) with UAC; Linux package managers via `pkexec`/`sudo` (including NVIDIA CUDA repo on Ubuntu/Debian, `cuda` on Arch, Vulkan packages); Xcode Command Line Tools prompt/wait on macOS. Installation runs as a streamed background job and re-detects/verifies afterwards.
- **Build-time missing-tool prompt**: clicking *Build & Install* refreshes tool state (picking up tools installed with `winget` etc. without restart), lists missing tools with sizes and, after confirmation, installs them and automatically continues the build.
- **Download official repository**: *Download official repo* button left of *Add repository*; confirms target (`~/llama.cpp`) and shallow-clones `ggml-org/llama.cpp`, installing Git first if needed, then registers the repo with default build profiles. Shallow repos fetch with `--depth 1` and checkout old refs on demand.
- Default profiles now offer a CUDA profile when an NVIDIA GPU is present (even before nvcc is installed) and a Vulkan profile for other GPUs, so the build prompt can install the backend toolchain.

## [0.2.0] - 2026-12-30

Cross-platform release: Qt 6 UI and Windows packages.

### Changed

- UI migrated from GTK4/libadwaita to Qt 6 (PySide6): same five pages, dialogs, preset editor with speculative-decoding section and VRAM/RAM estimate bars, task banner, toasts and dark/light theme following the system setting.
- Windows subprocess handling: hidden console windows (`CREATE_NO_WINDOW`), Job Objects (`KILL_ON_JOB_CLOSE`) so `llama-server` and builds die with the panel, graceful `terminate()` / `taskkill /T /F` stop sequence; all child output is decoded as UTF-8 instead of the system locale.
- `is_port_free()` probes with a TCP connect and platform-appropriate socket options (fixes false "free" results on Windows/macOS where `SO_REUSEADDR` has different semantics).
- Build pipeline: Visual Studio generator selection via `vswhere` with `-A x64`, `--config Release` for multi-config generators, artifacts discovered in `bin/<Config>/`, CUDA target architecture taken from the detected GPU (`CMAKE_CUDA_ARCHITECTURES`), platform-specific preflight hints.
- Packaging: PyInstaller onedir bundles for Linux and Windows; self-contained `.deb` and relocatable tarball; Windows portable zip and Inno Setup installer; application icon and Windows version resource.
- CI: ruff + pytest (including Qt offscreen UI tests) on Linux, Windows and macOS; release workflow publishes Linux + Windows artifacts with `SHA256SUMS`.

### Added

- `--selftest --out DIR` headless mode that renders every page to PNG (used locally and by the Windows build), `--version`, and single-instance command forwarding (`--page`, `--start`) via `QLocalServer`.
- Qt UI tests (`tests/test_ui_qt.py`) covering page rendering, preset/spec-decoding updates and run-page start → stop → restart against a fake server; builder and platform tests.
- `make bundle` / `make tarball` / `make deb`; `packaging/windows/build.ps1`, `llama-panel.iss`, `version_info.txt`, `llama-panel.ico`.

## [0.1.0] - 2026-12-29

First public release, Linux (GTK4 / libadwaita).

### Added

- Repository manager: register llama.cpp git clones, fetch, ahead/behind/dirty status, fast-forward, tag/commit pinning, rollback.
- Build profiles: hardware-aware profiles for ROCm/HIP, Vulkan, CUDA, CPU (Metal defined for macOS), preflight checks, streaming build logs, cancel, failure diagnostics, per-profile generator and CMake overrides.
- Versions: build output installed into independent directories, binary directory import, `--list-devices` probing, default version selection.
- Model library: multiple model directories, GGUF metadata and tensor-table parsing (quantization, architecture, context, layers, shards), mmproj and draft pairing, metadata cache, VRAM/RAM estimation for presets.
- Speculative decoding: per-model detection of MTP (built-in or sidecar draft) and DFlash drafts, conditional parameters in the preset editor.
- Presets: data-driven parameter table (`arg_specs.json`), live command preview, flag validation against the installed binary, `compat.json` known-issue warnings.
- Run page: `llama-server` supervision with `/health` readiness, live logs, stop/restart state machine, crash diagnostics.
- Packaging: Debian package, relocatable Linux tarball, Arch `PKGBUILD`, user-level `make install`.
- Open-source project scaffolding: MIT license, English and Chinese README, architecture and known-issues docs, issue/PR templates, CI workflow, release workflow, platform adapter layer for Linux/Windows/macOS, pytest test suite.

[Unreleased]: https://github.com/exrun/llama-panel/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/exrun/llama-panel/releases/tag/v0.2.0
[0.1.0]: https://github.com/exrun/llama-panel/releases/tag/v0.1.0
