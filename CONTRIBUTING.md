# Contributing

Thanks for taking the time to improve llama-panel!

## Development setup

- Python ≥ 3.10
- For the GTK UI: PyGObject, GTK ≥ 4.6, libadwaita ≥ 1.1 (on Debian/Ubuntu: `python3-gi gir1.2-gtk-4.0 gir1.2-adw-1`)
- `git`, `cmake`, `ninja-build` and a C/C++ compiler if you want to exercise build profiles
- Dev tools: `python3 -m pip install --user pytest ruff`

```bash
make test     # pytest: service + platform tests, no display required
make lint     # ruff check + ruff format --check
make run      # launch the app with your real config
make check    # byte-compile all sources
```

To hack on the UI without touching your real data:

```bash
LLAMA_PANEL_CONFIG_DIR=/tmp/lp/config LLAMA_PANEL_DATA_DIR=/tmp/lp/data \
LLAMA_PANEL_STATE_DIR=/tmp/lp/state LLAMA_PANEL_CACHE_DIR=/tmp/lp/cache make run
```

## Project layout and rules

- `llama_panel/platform/` — everything OS-specific (directories, hardware probes, process signals, library path env vars). **Services must not call `os.killpg`, `LD_LIBRARY_PATH`, `/proc`, `/sys`, `lspci`, etc. directly**; add a method to the platform adapter instead and keep the dict shapes returned by probes identical across OSes.
- `llama_panel/services/` — GTK-free logic. Must stay importable without `gi` so tests run on all platforms and a future UI toolkit migration is possible.
- `llama_panel/ui/` — GTK4 views only; no business rules.
- `llama_panel/data/*.json` — data over code: run parameters (`arg_specs.json`), build backends (`build_profiles.json`), known issues (`compat.json`), error hints (`diagnostics.json`). Prefer editing these files over hardcoding values.
- Avoid machine- or user-specific constants. If a heuristic needed a measured value, make it a documented default with an override (see `services/estimate.py` for the pattern).

## Tests

- Add a test under `tests/` for every service/platform change. Tests must not require a display, network, or a real llama.cpp checkout.
- `tests/gguf_util.py` can generate minimal GGUF files (metadata, tensors, shards) for model-scanning tests.
- Run `make test` and `make lint` before opening a PR.

## Commits and pull requests

- Keep commits focused; explain the *why* in the commit message.
- Update `CHANGELOG.md` under `[Unreleased]` for user-visible changes.
- Update README / `docs/` when behavior, parameters, or packaging changes.
- PRs should pass CI (ruff + pytest on Linux, Windows and macOS).

## Reporting bugs

Use the issue template and include:

- panel version (`llama-panel --version` or the About dialog), distro/desktop, GPU and driver/backend versions (ROCm / CUDA / Vulkan / Metal),
- llama.cpp commit (shown on the Versions page) and how the binary was built,
- relevant lines from the panel's log (`~/.local/state/llama-panel/logs/`) with any API keys removed.

## Security

Please do not open public issues for security problems — see [SECURITY.md](SECURITY.md).
