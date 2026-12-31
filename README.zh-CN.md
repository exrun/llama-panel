# llama-panel

[English](README.md) · [![CI](https://github.com/exrun/llama-panel/actions/workflows/ci.yml/badge.svg)](https://github.com/exrun/llama-panel/actions/workflows/ci.yml) · [MIT](LICENSE)

跨平台（Qt 6 / PySide6）的 **llama.cpp** 桌面管理面板，支持 Linux 与 Windows：仓库、构建配置、可运行版本、本地模型与启动预设，并内置 `llama-server` 进程托管。

> 本项目与 [ggml-org/llama.cpp](https://github.com/ggml-org/llama.cpp) 没有隶属关系。

![预设页](docs/screenshots/presets.png)

## 功能

- **环境检查**：启动时及「环境」页自动检测 Git、CMake、C/C++ 编译器和 GPU 工具链，并实际验证每个环境是否可用（运行 `--version`、检查 CMake Modules、`cl.exe`/MSVC 头文件、`nvcc`、`glslc`、`hipcc`）。每个组件展示安装状态——*已就绪*、*未安装*、*不完整/不可用* 或 *不适用*——以及可用性检测结果：未安装项显示下载大小与「一键安装」；不完整或不可用的安装（例如 CMake 解压中断）会标记为「不完整」并提供「清理并重装」（先清理残余文件与下载缓存再完整重装）。面板自己安装的 CMake/MinGit 可「删除」回到未安装状态；在面板外删除工具后点「重新检测」即可更新状态。ROCm / HIP SDK 会扫描所有已安装版本（含 `C:\Program Files\AMD\ROCm\<版本>`、`/opt/rocm-*`），并**按显卡 gfx 架构给出该装哪个 ROCm 版本的建议**（例如 RDNA4 RX 9000 需 ROCm 6.4+、gfx1030 在 Windows 仅支持到 HIP SDK 6.x；Polaris 官方不支持 ROCm 5.x+，但检测到含 gfx803 内核的 ROCm 5.7 社区/定制版时会自动启用 gfx803 兼容构建），已装版本不匹配显卡时会标记为不兼容。
- **仓库**：点击「下载官方仓库」自动浅克隆最新 [ggml-org/llama.cpp](https://github.com/ggml-org/llama.cpp) 到 `~/llama.cpp` 并添加到面板；也可以注册已有 git 仓库。获取更新后显示领先 / 落后 / 分叉与未提交修改；支持快进、切换 tag/commit 并锁定、回滚。
- **构建**：按硬件生成构建配置（ROCm/HIP、Vulkan、CUDA、CPU，macOS 为 Metal），一键「编译并安装」，流式日志、可取消、失败时给出诊断提示。若缺少编译工具（Git、CMake、MSVC Build Tools、CUDA Toolkit、Vulkan SDK 等），会先提示确认并自动安装，安装完成后自动继续编译。Windows 上自动使用 Visual Studio 生成器、`--config Release` 与探测到的 CUDA 架构。
- **版本**：每次构建安装为独立版本目录（`bin/` + 动态库），也可以导入现成的二进制目录（例如下载的 Vulkan 预编译包）。
- **模型**：添加多个模型目录（LM Studio、Hugging Face 缓存或普通目录）；扫描 `.gguf`，读取元数据与张量表（量化、架构、上下文、层数、分片、mmproj、MTP 头、DFlash 草稿），并按预设估算显存/内存占用。
- **预设**：版本 + 模型 + 运行参数一起保存，实时预览命令。自动识别模型支持的投机解码器（MTP / DFlash），只显示对应参数。
- **运行**：面板内启动/停止 `llama-server`，实时日志，`/health` 就绪检测，一键打开内置 Web UI；停止后可直接「重新启动」。

| 仓库 | 环境 | 运行 |
|---|---|---|
| ![仓库页](docs/screenshots/repos.png) | ![环境页](docs/screenshots/environment.png) | ![运行页](docs/screenshots/run.png) |

## 平台支持

| 平台 | 状态 |
|---|---|
| Linux（Debian/Ubuntu 22.04+、Arch） | **支持**：`.deb`（自包含 bundle）、可移植压缩包、`PKGBUILD`、源码安装 |
| Windows 10/11 x64 | **支持**：便携 `.zip` 与 Inno Setup 安装器（自包含，无需安装 Python） |
| macOS（Intel / Apple Silicon） | 尚未打包：使用同一套 Qt UI，服务层已有 `darwin` 适配器与 Metal 构建配置 |

预编译包自带 Python 与 Qt，无需额外安装运行时。从源码构建 llama.cpp 所需的工具（`git`、`cmake`、C/C++ 编译器、CUDA Toolkit、Vulkan SDK、Xcode Command Line Tools 等）可以直接在面板的「环境」页安装，或在编译提示缺失时自动安装；需要管理员权限时会弹出系统授权窗口（Windows UAC、Linux polkit/`pkexec` 或 `sudo`、macOS 安装提示）。

从源码运行需要 Python ≥ 3.10 与 `PySide6-Essentials`（`pip install PySide6-Essentials`）。

## 安装

### Windows

从 [Releases](https://github.com/exrun/llama-panel/releases) 下载：

- `llama-panel-<版本>-windows-x64-setup.exe`：安装版（按用户安装，可选桌面快捷方式）；
- `llama-panel-<版本>-windows-x64.zip`：便携版，解压后运行 `llama-panel.exe`。

目前未做代码签名，首次运行可能被 SmartScreen 提示，选择「仍要运行」即可。

### Debian / Ubuntu

```bash
sudo apt install ./llama-panel_<版本>_amd64.deb
llama-panel
```

### Linux 压缩包

```bash
tar -xzf llama-panel-<版本>-linux-x86_64.tar.gz
./llama-panel/llama-panel
```

bundle 需要常见的 X11/GL 运行库（Ubuntu/Debian 上为 `libxcb-cursor0 libxkbcommon-x11-0 libgl1 libegl1 libfontconfig1 libdbus-1-3`），`.deb` 已声明这些依赖。

### Arch Linux

`packaging/linux/arch/PKGBUILD` 从源码安装，依赖 `python` 与 `pyside6`：

```bash
cd packaging/linux/arch && makepkg -si
```

### 从源码运行（各支持平台）

```bash
python3 -m pip install PySide6-Essentials
make run            # 或 make install（安装到 ~/.local）/ make uninstall
```

## 使用

1. **仓库** → 「下载官方仓库」→ 确认后自动浅克隆最新 `llama.cpp` 到 `~/llama.cpp` 并添加到面板，同时按检测到的后端生成构建配置；若缺少 Git 会先提示自动安装。已有仓库仍可用「添加仓库」。
2. 在某个构建配置上点「编译并安装」。如果缺少 Git / CMake / MSVC Build Tools / CUDA Toolkit / Vulkan SDK，面板会列出缺失项与下载大小，确认后自动下载安装，安装完成自动继续编译，产物会出现在 **版本** 页。
3. **环境**：随时查看硬件与所有工具链状态（Git、CMake、编译器、CUDA、Vulkan、ROCm），可单独安装缺失项或「一键安装缺失的基础工具」；在面板外安装了工具后点「重新检测」即可。面板启动时会检查环境：缺少基础工具时提示打开环境页，检测到 GPU 但缺少对应后端工具时也会提示（可勾选以后不再提示）。
4. **模型** → 「添加模型来源」→ 选择含 `.gguf` 的目录并扫描（元数据、分片、mmproj、配对的 DFlash / MTP 草稿）。
5. **预设** → 「新建预设」→ 选择版本、模型和参数；投机解码区域会随所选模型变化。
6. **运行** → 「启动」，`/health` 就绪后可打开 Web UI；停止后点「重新启动」再次拉起同一预设。

### 自动安装工具链

| 工具 | Windows | Linux | macOS |
|---|---|---|---|
| Git | 下载便携版 MinGit 到面板数据目录（无需管理员） | `apt-get` / `dnf` / `pacman` / `zypper` | Xcode Command Line Tools |
| CMake | GitHub 官方便携版 zip（无需管理员） | GitHub 官方便携版 tar.gz（无需管理员） | GitHub 官方 universal 包（无需管理员） |
| C/C++ 编译器 | Visual Studio 2022 Build Tools（VCTools 工作负载 + Windows SDK，UAC） | `build-essential` / `base-devel` / `gcc gcc-c++ make` | Xcode Command Line Tools |
| CUDA Toolkit | `winget` 包 `Nvidia.CUDA`（UAC） | Ubuntu/Debian 配置 NVIDIA CUDA 官方源（失败回退发行版 `nvidia-cuda-toolkit`），Arch 安装 `cuda`，Fedora 配置官方源 | — |
| Vulkan SDK | 从 LunarG 官方下载安装包（带进度与 SHA256 校验）静默安装（UAC，约 280 MB） | apt 安装 `libvulkan-dev vulkan-tools shaderc/glslc`，pacman 安装 `vulkan-* shaderc` | 手动安装（macOS 原生用 Metal） |
| ROCm / HIP | 手动安装 HIP SDK | Arch `rocm-hip-sdk`；其它发行版手动 | — |

自动安装的工具会放在系统标准位置或面板数据目录的 `tools/` 下，下载包缓存在 `cache/downloads/`。面板会自动刷新 Windows 注册表 PATH 与常见安装目录，因此即使用 `winget install cmake` 安装时面板已经打开，也会在重新检测或点击编译时识别到。

**国内下载优化**：每次从 GitHub 下载前，面板会并发测速所有可用线路——国内 GitHub 镜像（ghproxy.net、gh-proxy.com、ghfast.top 等）、检测到的系统代理（环境变量、Windows 注册表代理、macOS `scutil --proxy`、GNOME `gsettings`）和直连——然后选择最快的可用线路下载。若下载中途失败会自动切换到次快线路重试。GitHub 版本信息查询同样走测速选择，API 全部不可达时使用内置回退版本信息。

**下载进度**：下载时任务横幅实时显示百分比，日志大约每 5%（或每 2 秒）输出已下载/总大小、当前速度和预计剩余时间。无法显示百分比的阶段（例如 winget 下载安装 CUDA Toolkit）会显示动态进度条、横幅中的已等待时间，并且每 15 秒输出一条等待提示，避免看起来像卡死。

安装前会显示预估大小：CMake 约 60 MB、MinGit 约 50 MB、Vulkan SDK 约 280 MB、CUDA 约 3–4 GB、MSVC Build Tools 约 4–8 GB。安装需要联网；取消管理员授权会安全中止。

## 数据位置

| 平台 | 配置 | 版本 / 缓存 | 日志 |
|---|---|---|---|
| Linux | `~/.config/llama-panel/` | `~/.local/share/llama-panel/`、`~/.cache/llama-panel/` | `~/.local/state/llama-panel/logs/` |
| Windows | `%APPDATA%\llama-panel\` | `%LOCALAPPDATA%\llama-panel\` | `%LOCALAPPDATA%\llama-panel\state\logs\` |
| macOS | `~/Library/Application Support/llama-panel/` | `~/Library/Caches/llama-panel/` | `~/Library/Logs/llama-panel/` |

可用 `LLAMA_PANEL_CONFIG_DIR`、`LLAMA_PANEL_DATA_DIR`、`LLAMA_PANEL_STATE_DIR`、`LLAMA_PANEL_CACHE_DIR` 覆盖（测试与便携使用）。

## 工作机制

### 构建后端

后端定义在 `llama_panel/data/build_profiles.json`（标签、支持的系统、CMake 变量模板），`builder.py` 负责渲染（如 `GPU_TARGETS=${arch}`）、选择生成器（Ninja、Unix Makefiles、经 `vswhere` 探测的 Visual Studio + `-A x64`）并处理多配置产物目录（`bin/Release/`）。

- **HIP**：用 `rocminfo` 探测 gfx 架构；`GGML_HIP_MMQ_MFMA` 只对 CDNA 架构（gfx908/gfx90a/gfx94x/gfx950）开启，Vega/RDNA 关闭。若显卡为 gfx803（如 RX 580 / RX 590）且已装 ROCm 5.x SDK 的 rocBLAS 含 gfx803 内核，面板自动启用 gfx803 兼容模式，直接构建当前 llama.cpp 版本（无需切回旧 tag）：在社区 ROCm 5.7 上，Windows 会改用 ROCm clang 17 + Ninja、兼容 MSVC STL（如 `C:\Tools\MSSTL-14.40` 或 `LLAMA_PANEL_MSSTL_DIR`）、关闭 AVX2/FMA/Flash Attention 等兼容参数，通过缓存目录中的影子 HIP CMake 包通过 ROCm 6.3 版本检查，并使用随包分发的 `llama-panel-hip-launcher` 启动器把奇数 8 字节内核参数槽补齐到 16 字节，以规避 ROCm 5.7 Windows 运行时崩溃。打包版无需外部 Python；源码运行时会回退到经实测可用的 Python 3.10+。Ninja 已纳入环境页并可一键安装。
- **Vulkan**：需要 `glslc`、Vulkan 头文件与 loader。
- **CUDA**：检测到 `nvcc` 时提供；按第一块 GPU 的 compute capability 设置 `CMAKE_CUDA_ARCHITECTURES`。
- **Metal**：macOS 上提供。
- **CPU**：始终可用。

构建目录留在仓库下的 `build-panel-*`（llama.cpp 的 `.gitignore` 已忽略）；成功后复制到 `installs/`，删除构建目录不影响已安装版本。

### 投机解码

扫描 GGUF 时按 llama.cpp `common_speculative_types_from_gguf` 的规则判定：

| 情况 | 判定依据 | 预设生成的参数 |
|---|---|---|
| MTP（主模型内置） | 主模型含张量 `blk.<block_count-1>.nextn.eh_proj.weight` | `--spec-type draft-mtp` |
| MTP（配套草稿） | 同来源 `mtp-*.gguf`，架构相同、有 nextn 张量但没有 `blk.0.*` | `--spec-type draft-mtp -md <草稿>` |
| DFlash | 同来源 `dflash-*.gguf`，`general.architecture == "dflash"` | `--spec-type draft-dflash -md <草稿>` |

通用参数：`--spec-draft-n-max`、`--spec-draft-n-min`、`--spec-draft-backend-sampling`、`--spec-draft-type-k/v`；DFlash 额外显示 `--spec-draft-p-min`、`--spec-draft-sampling`、`--spec-draft-ngl`。

### 数据驱动的参数与已知问题

- `llama_panel/data/arg_specs.json`：全部运行参数（字段、flag、类型、默认值、分组、显示条件），界面按表生成；启动前对照所选版本的 `--help` 校验长参数。
- `llama_panel/data/compat.json`：已知问题组合（按后端等条件匹配），在预设页提示并在启动前确认。
- `llama_panel/data/diagnostics.json`：构建/运行错误模式到提示的映射。

当前已知问题见 [docs/known-issues.md](docs/known-issues.md)。

## 开发

```bash
python3 -m pip install PySide6-Essentials pytest ruff pyinstaller
make test                 # pytest（Qt 使用 offscreen 平台，无需显示器）
make lint                 # ruff check + format --check
make run
make bundle               # PyInstaller onedir -> dist/llama-panel/
make tarball              # dist/llama-panel-<版本>-linux-x86_64.tar.gz
make deb                  # dist/llama-panel_<版本>_amd64.deb
```

无头 UI 冒烟（用 Qt offscreen 把每个页面渲染成 PNG）：

```bash
QT_QPA_PLATFORM=offscreen python3 -m llama_panel --selftest --out /tmp/lp-selftest
```

Windows 构建（在仓库根目录的 PowerShell 中，需 Python 3.12 + `PySide6-Essentials` + `pyinstaller`）：

```powershell
pwsh packaging\windows\build.ps1
# 可选安装包：ISCC.exe packaging\windows\llama-panel.iss
```

手动测试建议用临时目录：

```bash
LLAMA_PANEL_CONFIG_DIR=/tmp/lp/config LLAMA_PANEL_DATA_DIR=/tmp/lp/data \
LLAMA_PANEL_STATE_DIR=/tmp/lp/state LLAMA_PANEL_CACHE_DIR=/tmp/lp/cache make run
```

架构说明见 [docs/architecture.md](docs/architecture.md)，贡献指南见 [CONTRIBUTING.md](CONTRIBUTING.md)。

## 路线图

- **v0.1**：Linux GTK 版本（仍可通过 `v0.1.0` tag 获取）。
- **v0.2**（当前）：Qt 6（PySide6）统一 UI；Windows 便携 zip + Inno Setup 安装器；Windows 服务层补齐（无控制台弹窗、Job Object、UTF-8 管道、MSVC/CUDA 构建）；启动环境检查 + Windows/Linux/macOS 工具链自动安装；一键下载官方 llama.cpp 仓库；CI 增加 offscreen UI 测试。
- 后续：macOS 打包（同一套 Qt UI）、界面国际化（中/英）、代码签名、更多构建选项。

## 许可证

[MIT](LICENSE) © llama-panel contributors。
