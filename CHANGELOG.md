# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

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
- Optional PWA-style web UI shortcut: open the server's bundled Web UI from the run page.
- Packaging: Debian package (`make deb`), relocatable Linux tarball (`make tarball`), Arch `PKGBUILD`, user-level `make install`.
- Open-source project scaffolding: MIT license, English and Chinese README, architecture and known-issues docs, issue/PR templates, CI workflow (lint + tests on Linux/Windows/macOS), release workflow publishing `.deb`, tarball and SHA256 sums, platform adapter layer for Linux/Windows/macOS, pytest test suite.

[Unreleased]: https://github.com/exrun/llama-panel/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/exrun/llama-panel/releases/tag/v0.1.0
