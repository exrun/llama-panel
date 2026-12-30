# Contributing

Thanks for taking the time to improve llama-panel!

## Development setup

- Python ≥ 3.10
- Runtime dependency: `python3 -m pip install PySide6-Essentials`
- Dev tools: `python3 -m pip install pytest ruff pyinstaller`
- `git`, `cmake`, `ninja-build` and a C/C++ compiler if you want to exercise build profiles

```bash
make test     # pytest: services, platform and Qt UI tests (Qt runs offscreen, no display required)
make lint     # ruff check + ruff format --check
make run      # launch the app with your real config
make check    # byte-compile all sources
make bundle   # PyInstaller onedir bundle -> dist/llama-panel/
```

To hack on the UI without touching your real data:

```bash
LLAMA_PANEL_CONFIG_DIR=/tmp/lp/config LLAMA_PANEL_DATA_DIR=/tmp/lp/data \
LLAMA_PANEL_STATE_DIR=/tmp/lp/state LLAMA_PANEL_CACHE_DIR=/tmp/lp/cache make run
```

Headless UI check (renders every page to PNG using Qt's offscreen platform plugin):

```bash
QT_QPA_PLATFORM=offscreen python3 -m llama_panel --selftest --out /tmp/lp-selftest
```

Windows packaging helpers live in `packaging/windows/` (see its README).

## Project layout and rules

- `llama_panel/platform/` — everything OS-specific (directories, hardware probes, process flags/signals, Job Objects, library path env vars, executable suffix, git env). **Services must not call `os.killpg`, `LD_LIBRARY_PATH`, `/proc`, `/sys`, `lspci`, or pass raw `Popen` flags directly**; add a method to the platform adapter and keep the dict shapes returned by probes identical across OSes.
- `llama_panel/services/` — toolkit-free logic. Must stay importable without `PySide6` so tests run on all platforms and the UI can be replaced. Toolchain detection/installation lives in `services/toolchain.py` (platform-specific install commands, download/extract helpers, `missing_for_profile`, `install_and_verify`); keep each installer idempotent and verify with a fresh `detect(force=True)`.
- `llama_panel/ui_qt/` — Qt widgets only; no business rules. Background work goes through `services.tasks` and `services.runtime`; never update widgets from worker threads (the main window drains queues with a timer — see `ui_qt/window.py`). Use point-size fonts via `theme.apply_font` / QSS `pt` sizes (not `px`) so CJK text is not clipped on Windows high-DPI displays.
- `llama_panel/data/*.json` — data over code: run parameters (`arg_specs.json`), build backends (`build_profiles.json`), known issues (`compat.json`), error hints (`diagnostics.json`). Prefer editing these files over hardcoding values.
- Avoid machine- or user-specific constants. If a heuristic needed a measured value, make it a documented default with an override (see `services/estimate.py` for the pattern).

## Tests

- Add a test under `tests/` for every service/platform/UI change. Tests must not require a display, network, or a real llama.cpp checkout.
- `tests/gguf_util.py` can generate minimal GGUF files (metadata, tensors, shards) for model-scanning tests.
- Qt tests need `PySide6-Essentials` and set `QT_QPA_PLATFORM=offscreen`; they skip automatically when PySide6 is missing.
- Toolchain/download tests must never touch the network or run real package managers/installers; mock `_github_assets` / `_download_file` / `probe_all` / `_stream_download` / `run_command` instead (see `tests/test_toolchain.py` and `tests/test_downloader.py`).
- Run `make test` and `make lint` before opening a PR.

## Commits and pull requests

- Keep commits focused; explain the *why* in the commit message.
- Update `CHANGELOG.md` under `[Unreleased]` for user-visible changes.
- Update README / `docs/` when behavior, parameters, or packaging changes.
- PRs should pass CI (ruff + pytest on Linux, Windows and macOS).

## Reporting bugs

Use the issue template and include:

- panel version (`llama-panel --version` or the About dialog), OS/desktop, GPU and driver/backend versions (ROCm / CUDA / Vulkan / Metal),
- llama.cpp commit (shown on the Versions page) and how the binary was built,
- relevant lines from the panel's log (`~/.local/state/llama-panel/logs/` on Linux, `%LOCALAPPDATA%\llama-panel\state\logs\` on Windows) with any API keys removed.

## Security

Please do not open public issues for security problems — see [SECURITY.md](SECURITY.md).
