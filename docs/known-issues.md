# Known issues

This page lists known interoperability problems between llama.cpp builds, hardware and parameters, with workarounds. The panel shows matching entries from `llama_panel/data/compat.json` inline in the preset editor and asks for confirmation before starting.

## KV cache quantization

**Symptom**

- K and V cache both quantized to `q4_0` (`-ctk q4_0 -ctv q4_0`) can make the model produce garbled output.
- In the bundled Web UI this appears as `Stream connection lost and could not be resumed`; direct API calls return either `The model produced output that does not match the expected peg-native format` (plain chat) or `Unexpected empty grammar stack after accepting piece ...` (with tools).
- `llama-server` logs show a grammar exception while `completion` requests expose nonsense text — the generation itself is corrupted, not the parser.

**Environment observed**

- ROCm (gfx906), llama.cpp `b95d4dc` / server build 13748, Muse-Glimmer 30B Q4_K.

**Workarounds (verified on the same setup)**

| K cache | V cache | Result |
|---|---|---|
| `q4_0` | `q4_0` | broken output |
| `q4_0` | `f16` | OK |
| `f16` | `q4_0` | OK |
| `q8_0` | `q8_0` | OK |

Keep `K=q4_0` and set `V=f16`, or use `q8_0` for both. This may be specific to certain models/backends — if you hit garbled output elsewhere, check this setting first.

## `--verbosity 0` makes llama-server exit silently

`llama-server -lv 0` exits with code 1 without printing anything. The panel enforces a minimum value of 1 (default 3) and ignores stored values below 1 when building the command line.

## Unknown multimodal projector (`unknown projector type`)

A `mmproj` file newer than the installed llama.cpp build can fail to load (`load_hparams: unknown projector type ...`). The run page shows this hint. Either set `mmproj` to none in the preset (text-only) or update the llama.cpp repository and rebuild.

## Windows notes

- **SmartScreen / antivirus warnings** — release binaries are not code-signed yet, so Windows may show a SmartScreen prompt on first launch ("More info → Run anyway").
- **Stop is not graceful** — `llama-server.exe` cannot receive `CTRL_BREAK` from a windowed app without a console; the panel terminates it (`terminate()` then `taskkill /T /F`). The port is freed and the state returns to *stopped*, but llama-server does not print its shutdown log line. A Job Object additionally makes sure the child process dies if the panel crashes.
- **Building from source** — the **Environment** page (or clicking *Build & Install* on a profile) detects missing tools and offers to install them automatically: portable MinGit and CMake need no admin rights; MSVC Build Tools (`VCTools` workload + Windows SDK), CUDA Toolkit (`winget` `Nvidia.CUDA`) and Vulkan SDK (LunarG official installer, ~280 MB, SHA256-checked, downloaded with live progress) request administrator rights through UAC. The Visual Studio 2022 Build Tools install is 4–8 GB and can take 10–20 minutes. `vswhere.exe` is used to detect Visual Studio and the MSVC component; the panel then picks the CMake generator matching the installed Visual Studio version (for example *Visual Studio 17 2022* for VS 2022 or *Visual Studio 18 2026* for VS 18 Build Tools) and builds `--config Release`. Profiles whose configured Visual Studio generator is not installed are switched to an available one automatically (a stale `CMakeCache.txt` from the old generator is cleared and the switch is logged). Ninja is only used when `cl.exe` is available in `PATH` (Developer Command Prompt). For CUDA builds the panel sets both `CUDA_PATH` and the versioned `CUDA_PATH_V<major>_<minor>` variable (e.g. `CUDA_PATH_V13_5`) that MSBuild's CUDA build customizations read, so a panel started before the CUDA Toolkit was installed still finds `nvcc`/CUDA libraries.
- **Vulkan SDK on Windows** — LunarG installs the SDK under `C:\VulkanSDK\<version>` by default (not Program Files); the panel scans both locations plus `%VULKAN_SDK%`. If winget reports `0x8A15002B` (`2316632107`, package already installed/no upgrade) for CUDA, the panel continues to verify the actual installation state instead of treating it as a failure.
- **`winget` / external installs not found** — a GUI process keeps the `PATH` it started with. The panel now refreshes `PATH` from the Windows registry and also searches standard locations (`Program Files\CMake`, `Program Files\Git`, `VulkanSDK`, `NVIDIA GPU Computing Toolkit\CUDA`, panel-managed `tools\`), so tools installed with `winget install cmake` are recognized on *Re-detect* or when clicking a build. If a tool is still not found, open a new terminal, run `where cmake`, or reinstall it from the Environment page into the panel data dir.
- **Fonts / high-DPI displays** — an earlier build used pixel font sizes with fallback fonts, which could clip Chinese and Latin text on Windows scaling. The UI now selects an explicit CJK-capable family (Microsoft YaHei UI on Windows, PingFang SC on macOS, Noto CJK on Linux) and uses point sizes throughout.
- **Chinese Windows and UTF-8** — the panel forces UTF-8 for all child process pipes, so model paths with non-ASCII characters and UTF-8 logs work even with the default GBK code page. Windows builds also set `CL=/utf-8` so `cl.exe` — including the host-compiler pass nvcc runs for CUDA sources — reads UTF-8 CUDA/ggml headers as UTF-8 instead of the ANSI code page, avoiding floods of `C4819` warnings.

## Automatic toolchain installation notes

- **Administrator authorization** — Windows shows UAC for MSVC Build Tools / CUDA / Vulkan SDK; Linux uses `pkexec` when available (otherwise passwordless `sudo`, or root directly); macOS shows the Xcode Command Line Tools install dialog. Cancelling authorization aborts the installation without partially changing the build job state. Windows installers that request a reboot (exit code 3010/1641) are reported in the log; restart and retry if the tool is not detected yet.
- **Automatic installation coverage** — Git/CMake/compiler are automatic on all platforms. CUDA auto-install is supported on Windows (winget), Ubuntu/Debian (NVIDIA official repo, fallback to distro `nvidia-cuda-toolkit`), Arch and Fedora. Vulkan SDK auto-install is supported on Windows (LunarG official installer, downloaded with live progress and SHA256 verification) and Linux (apt/pacman/dnf packages); macOS Vulkan remains a manual download (Metal is the native macOS backend). ROCm is automatic on Arch (`rocm-hip-sdk`) only; other systems show a manual link.
- **Network / China connectivity** — downloads come from GitHub (CMake, MinGit), Microsoft (`vs_BuildTools.exe`), `winget`/NVIDIA and your Linux distribution mirrors. For GitHub downloads the panel speed-tests domestic mirrors (ghproxy.net, gh-proxy.com, ghfast.top, github.moeyy.xyz, gh.llkk.cc), the detected system proxy (environment variables, Windows registry proxy settings, macOS `scutil --proxy`, GNOME `gsettings`) and direct access concurrently, then downloads through the fastest working route; if it fails mid-way the next-fastest route is tried automatically. The chosen route, measured speeds, live progress (percent, size, speed, ETA) and fallbacks appear in the task log; download progress is also shown in the task banner.
- **Mirrors availability** — third-party domestic GitHub mirrors can be unreachable or rate-limited at times; unreachable mirrors are skipped quickly during the speed test and the remaining routes are used. If every route fails, configure a system proxy (or `HTTPS_PROXY`/`HTTP_PROXY`) and retry. Release metadata has a bundled fallback version so the installation UI still works when the GitHub API is unreachable.
- **Long-running Windows installers** — CUDA via `winget`, MSVC Build Tools and the Vulkan SDK installer run elevated and hidden; their phase shows an animated progress bar plus elapsed time in the banner and a heartbeat log line every 15 seconds (the Vulkan SDK installer itself is downloaded with normal percentage progress before that). A reboot may be required (exit code 3010/1641); the job log reports this.
- **Archives** — downloads are cached in the panel cache dir (`cache/downloads/`); partially downloaded `.part` files are removed on failure/cancel.
- **Partial installations** — `install_and_verify()` re-runs detection after installation. If a tool is still missing (for example a Windows installer needs a reboot), the job stops with a clear message instead of continuing into a broken build.

## GPU memory estimator is approximate

The preset page shows estimated VRAM/RAM usage. Overhead constants are empirical defaults (`FIXED_GPU_MIB`, `SPEC_EXTRA_MIB`, `CPU_COMPUTE_MIB` in `services/estimate.py`) and can be overridden with `LLAMA_PANEL_EST_GPU_OVERHEAD_MIB`, `LLAMA_PANEL_EST_SPEC_EXTRA_MIB`, `LLAMA_PANEL_EST_CPU_COMPUTE_MIB`. Always confirm with the actual numbers in llama-server's load log.
