# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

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
