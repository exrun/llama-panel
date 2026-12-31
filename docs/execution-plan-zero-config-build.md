# llama-panel「零配置本地编译 llama.cpp」执行方案

- 基线：`main` @ `38d7415`（2026-12-31）
- 目标：普通用户（没装 Git / CMake / Python / Ninja / MSVC / SDK / Vulkan SDK 等）只通过面板，就能在 Windows / Linux 上完成从安装面板到本地编译并跑通 llama.cpp 推理的闭环。
- 本文来源：3 个子智能体只读审计（环境/工具链、构建/打包管线、产品架构）合并；代码行号以基线提交为准，实施时以最新代码复核。

---

## 0. 直接回答：为什么环境页没有 Python 检查 / 一键安装？

不是“默认所有电脑都有可用 Python”，而是**实现遗漏与依赖边界泄漏**：

1. 面板本身是 PySide6/Python 应用，由 PyInstaller 冻结分发；历史上编译 llama.cpp 不需要外部 Python。PyInstaller 自带的只是运行时（`_internal` 里的 DLL/PYZ），没有可独立执行脚本的 `python.exe`。
2. gfx803 / ROCm 5.7 兼容构建后来引入了 `hip_legacy_compile.py` compiler launcher，它需要外部 Python 3.10+ 才能运行。这个依赖只加在了 `builder.preflight()`（点击构建、配置前）里，没有同步进入：
   - `toolchain.status()`（环境页组件只有 Git / CMake / 编译器 / CUDA / Vulkan / ROCm）；
   - `missing_for_profile()`（构建前缺失弹窗不会提示 Python）；
   - 环境页 UI / 启动检查 / 一键安装 / 清理重装；
   - README 仍声称“便携包自包含，无需 Python”。
3. 打包版从资源管理器启动时，`PATH` 中 `WindowsApps` 排在最前，`shutil.which("python")` 命中了 Microsoft Store 占位符；它退出码 9009，导致 HIP 编译 launcher 全部立即失败。`38d7415` 的“逐个候选实跑验证、跳过 stub”只是止血，结构问题仍在：**打包版仍然要求用户电脑有一个碰巧可用的外部 Python**。
4. 同样的遗漏还有 **Ninja**（Windows HIP 必需，但不在环境页/安装器）、**Windows SDK/mt.exe**、**兼容 MSSTL**、驱动/ICD、按盘符计算的磁盘空间等。

结论：这个问题不应靠“环境页加个 Python 安装按钮”解决；正确方向是**让打包版自包含、消除对外部 Python 的依赖**，并把所有后端真正需要的依赖纳入统一环境模型与预检。

---

## 1. 目标体验与验收总纲（Definition of Done）

### 1.1 目标用户流程

| 步骤 | 用户动作 | 面板自动完成 | 必须提示/授权 |
|---|---|---|---|
| 安装面板 | 运行 setup / 解压 zip / 安装 deb | 已有 per-user 安装 | 安装目录、磁盘占用 |
| 首次启动 | 点「开始」/「准备环境」 | 硬件探测（CPU/RAM/GPU/驱动/已有工具）、生成推荐后端与量化建议 | 无 |
| 准备环境 | 点一次「一键准备」 | 按后端依赖图安装缺失项；内置/面板托管项不进系统清单；每项显示大小、是否需要管理员 | 汇总确认 + UAC/polkit |
| 获取源码 | 自动或选择已有仓库 | 官方 llama.cpp 克隆/更新（走镜像/代理兜底）；已有目录直接使用 | 目录、下载大小 |
| 编译 | 点「编译并安装」 | 预检 → 配置 → 编译 → **可信验证（最小推理）** → 登记版本；失败给可读原因 + 修复/替代动作 + 诊断包 | 首次大构建前显示预估磁盘/时间；可取消 |
| 拿模型 | 点「下载示例模型」或导入本地 GGUF | 推荐小模型、下载校验、加入模型列表与预设 | 下载大小/许可提示 |
| 运行 | 点「启动」 | 自动生成预设、启动 `llama-server`、健康检查后打开入口 | 端口/局域网暴露（若开启） |

### 1.2 验收总纲（DoD）

在一台**全新 Windows 11**（没有 Git/CMake/Python/Ninja/MSVC/Vulkan SDK，PATH 只有默认 `WindowsApps` stub）和一台**全新 Ubuntu 22.04/24.04**（没有 build-essential/git/cmake/Vulkan）上：

- [ ] 仅通过 GUI、无命令行、无手工环境变量、无外部 Python/Ninja 完成：准备环境 → 获取源码 → 编译 → 验证（GPU 后端实际执行一次推理）→ 得到模型 → 启动推理；
- [ ] 用户只需要对下载大小、管理员授权、明确确认做决定，不需要理解 gfx/CUDA arch、generator、CMake 变量、PATH、Python、Ninja、ROCm 版本；
- [ ] 任何失败都能看到人话原因 + 一个修复或替代动作 + 可导出诊断包；
- [ ] 构建“成功”必须真的能跑推理；GPU 后端验证失败时标记 degraded，不设默认、不冒充成功；
- [ ] 不存在“构建成功但运行时崩溃”的静默漏检（例如 gfx803 launcher 未生效）。

---

## 2. 现状关键问题（按层汇总）

### 2.1 环境检测 / 工具链 / 环境页

- 环境页只检测 6 项：Git、CMake、编译器（MSVC / Linux cc+c+++make / Xcode CLT）、CUDA、Vulkan、ROCm；**Python 不在列**（`toolchain.py` `status()`，`ui_qt/environment.py`）。
- `missing_for_profile()` 不含 Python、Ninja、Windows SDK/mt.exe、兼容 STSTL、驱动/ICD；构建前缺失弹窗不会提示，只有构建开始后 preflight 失败。
- 隐藏依赖缺失：
  - **Ninja**：Windows HIP 必需，但无组件、无一键安装，仅在 preflight 让用户自己装；生成器选择/预检只看 `.path` 不看真实可用性。
  - **Windows SDK / `mt.exe` / `link.exe` / `rc.exe`**：MSVC 检测只跑 `cl.exe` 横幅 + `vcruntime.h`；HIP 构建才临时找 SDK bin；缺失时环境页仍绿。
  - **兼容 MSSTL**：MSSTL-14.40 / `LLAMA_PANEL_MSSTL_DIR` 仅内部探测，不展示/不安装；只读一个头文件可能误判；不搜索已装 VS 2022 的 14.3x/14.4x 头文件。
  - **GPU 驱动 / Vulkan ICD / ROCm `/dev/kfd` 权限**：只做文件存在或记录，未实际验证；Linux `toolchain.status()` 还漏掉了 `platform.vulkan()` 使用的 ICD 条件。
- 检测只做“浅验证”：多数 `--version` / 路径存在；假 exe、占位符、空壳目录可能误判 ready；MSVC 不验证 SDK/link；`nvcc/glslc/hipcc` 不实际编译；macOS Xcode CLT 只看 `xcode-select -p` 是目录。
- 状态模型缺 `incompatible`：CUDA 13.1 + VS 2026 不兼容时环境页仍可能显示“已就绪”+建议文字；ROCm 与 GPU/版本门禁兼容信息被折叠成 ready/broken。
- `platform/windows.py` 的 PATH 刷新把 `%LOCALAPPDATA%\Microsoft\WindowsApps` 放到最前，导致 `python`、`python3`、`winget` 等易命中 Store alias；`shutil.which` 只取第一个命中。
- CMake 自动安装/回退到最新 4.x；`CMAKE_POLICY_VERSION_MINIMUM=3.5` 只在 gfx803 legacy 设置，其它旧 `hip-config.cmake` / 旧 tag / ROCm 5.7 非 gfx803 会配置失败。
- 磁盘只按 `Path.home()` 所在盘 + 3 GiB 阈值；不按 repo/build/install/cache/系统盘与后端估算（MSVC/CUDA/ROCm 安装 + 构建可需 10 GB+）。
- 多版本选择缺失：ROCm 5.7 / 7.x、多个 VS 实例、CMake 版本、MSSTL、Python 路径没有 UI 选择；默认选最新可能对 gfx803 错误；`cuda_vs_integration()` 用 latest `install_path` 检查所有 generator。
- 环境页刷新依赖 120s 缓存，进入页面不主动刷新；探测串行阻塞启动；日志/诊断信息不可导出；无“按后端依赖矩阵”。
- 文档矛盾：README 声称“无需 Python”，known-issues 又要求 gfx803 有外部 Python。

### 2.2 构建链路 / gfx803 launcher

- **外部 Python 依赖**：打包版 `sys.executable == llama-panel.exe`，不会使用内置 Python；`_python_candidates()` 只扫 PATH；`_hip_legacy_assets()` 找不到 Python 时静默不设 launcher（预检只查 Python，不查脚本存在性/资产可用性）。
- **`.cmd` launcher 硬伤**：UTF-8 写、cmd 按 OEM 代码页读（中文用户名/路径会乱码）；`%*` 有引号/`% & ^ ( ) !` 二次解析与 8191 字符限制；`-I{cache}` 未加引号，含空格路径会拆参数；`.cmd` 放置于用户可写 cache，未隔离。
- **launcher 脚本本身**：`host-x86_64-unknown-linux`、`-input=nul` 硬编码（仅 Windows 场景验证过）；不展开 `@rsp`、不支持分开写的 `--offload-arch gfx803`；所有子进程无超时；无 `dev.s` 日志/补丁统计；早退分支未统一捕 `OSError`。
- **构建环境**：`env = os.environ.copy()` 继承整个宿主 PATH；用户 `profile.env` 在 UI 无编辑入口却能覆盖 PATH/CL；`profile.cmake_vars` 最后无条件覆盖，可破坏 legacy 必需的 `GGML_AVX2`、launcher、`hip_DIR`、`CMAKE_POLICY_VERSION_MINIMUM` 等托管变量。
- **生成器/缓存**：生成器切换只删 `CMakeCache.txt` 和 `CMakeFiles/`，不删 `bin/`、`lib/`、旧 `.ninja_*`、旧 VS 产物；`_artifact_dir()` 可能挑到旧的 `bin/Release`；清理失败无提示/无重试；无“清理并重建”入口；profile 对话框切后端不重算 generator/build_dir；多个 profile 可共用 build_dir。
- **失败诊断**：`diagnose()` 只看尾部日志、最多 3 条规则；缺少 CMake 4 policy、generator mismatch、mt.exe 缺失、DLL 加载失败、权限/磁盘/路径过长等规则；子进程管道强制 UTF-8 解码，中文 Windows 的 cl/MSBuild GBK 输出乱码。
- **取消/超时/进程树**：Windows `Job.cancel()` 对 `cmake.exe` 只 terminate 直接进程，不杀 ninja/clang/lld/python/cmd 树；子进程持有 stdout 写端可能让读取循环卡死，阻塞单 worker 任务队列；configure/build/launcher 无超时；Job Object 绑定整个面板而非单任务；UAC 提权进程取消不杀安装器；退出码 3010/1641 只提示重启，后续验证可能误报“仍不可用”。
- **安装非原子**：`_copy_install()` 先 `rmtree(dest)` 再复制，覆盖正在使用的旧安装；中途失败无回滚；不校验本次产物完整性/时间戳；不检查 det 运行中 server 的文件锁；symlink 在 Windows 可能失败；manifest/`cfg.save()` 失败会留孤儿目录。
- **安装产物运行环境**：manifest 不记录需在启动时 prepend 的 ROCm/CUDA/Vulkan runtime 路径；`probe` 依赖当前进程被 detect 修改过的 `os.environ`，重启/换机器可能找不到 DLL。
- **probe 不可信**：`installs.probe()` 忽略 `--version`/`--list-devices` 的返回码和超时；失败时无 `error`，backend 可静默降级为 cpu；builder 仅警告仍登记成功并可能设为默认；完全不执行推理/GPU kernel，gfx803 类型“编过但 kernel 崩”天然漏检。

### 2.3 可观测性 / UX

- `Job.log` 是 4000 行内存 deque，无完整日志落盘；`log_lines` 配置未生效；重启后面板/任务日志全丢。
- 日志对话框只读、不可复制/另存；无诊断包/复现命令；无构建环境快照（工具绝对路径/版本/关键 env/profile/commit）。
- 构建进度只对 Ninja `[N/M]` 生效，VS/MSBuild 停在 10%；无预计时间/磁盘提示；重复点击会排队同一 profile 多次。
- 错误 toast 只显示 “BuildError: 编译失败”，具体原因必须看日志；失败任务没有结构化分类与下一步动作。

### 2.4 打包 / 发布 / CI

- PyInstaller 只产出一个 GUI `console=False` 的 `llama-panel.exe`；没有独立可调用的 launcher/解释器；`build.ps1` 的 selftest 只渲染 UI 截图，不验证冻结环境中的 `DATA_DIR`、launcher、Python 或真实预检。
- Inno 版本号硬编码 `0.2.0`，与 `__version__` 双源；`build.ps1` 用 PATH 中的 `python`；zip 无 README/LICENSE/校验/签名。
- release workflow 只在 tag 触发，且不跑 pytest/ruff；Linux 构建两次 bundle；无冻结产物快速冒烟；CI 无 Windows 真实构建/launcher 冒烟；测试 `test_compat.py` 的 legacy preflight 依赖真实 `sys.executable`/PATH Python，写入真实用户 cache，掩盖冻结态问题；`tests/test_installs.py` 在 Windows 整体跳过。
- 下载校验不一致：CMake/MinGit 仅大小校验；Vulkan latest fallback 无哈希；`git clone/fetch` 不走 downloader 镜像/代理；`vs_BuildTools.exe` 直连；winget 不继承面板代理。
- 无更新检查、无自动更新、无代码签名（SmartScreen 对小白首启障碍）。

---

## 3. 关键架构决策（推荐与取舍）

### 3.1 决策 1（P0）：消除外部 Python —— 随包分发专用 launcher 可执行文件

**推荐主方案（b）：用同一份 `hip_legacy_compile.py` 打一个专用 console exe（`llama-panel-hip-launcher(.exe)`）随面板分发。**
- 打包：PyInstaller spec 增加第二个 `console=True` 的 EXE 入口（`packaging/hip_launcher_entry.py`：`sys.exit(main(sys.argv))`），与主程序包含同一个 COLLECT/`_internal`（实施前先做 10 分钟 spike 验证 PyInstaller 6 多 EXE 共享 COLLECT；不行则退化为同目录独立 onedir 子包/onefile 并评估启动开销）。
- 构建：`builder._hip_legacy_assets()` 优先解析 `Path(sys.executable).parent / "llama-panel-hip-launcher(.exe)"`；`CMAKE_CXX_COMPILER_LAUNCHER` 直接指向该 exe（不再经过 `.cmd`，避免编码/`%*`/8191 字符问题）。manifest 记录 `hip_legacy.launcher = {kind: "bundled", path, sha256}`。
- 源码运行回退：保留 Python launcher 脚本路径，但加固 `_python_candidates()`：先排除 `WindowsApps` 目录/重解析点（不执行 stub）、支持注册表 `PythonCore`/`py -0p`/常见 per-user 目录、结果缓存；只在找不到内置 launcher 时回退。
- 不把“自动安装 per-user Python”作为主路径（成本高、权限/版本/离线/网络/文档复杂，且只为一个 380 行脚本服务）；可保留为未来的可选组件。
- 备选（spike 失败时）：随包附带官方 Python **embeddable** 解释器（`python.exe` + DLL + stdlib zip + `._pth`）放 `_internal/python/`，`_python_candidates()` 优先返回它；同样不需要用户装 Python。
- 长期（P2）：C++/Rust 原生重写 launcher，去掉 PyInstaller 体积/启动开销；以现有单测作为 golden 向量。
- 同时修复 launcher 脚本硬伤：支持 `@rsp` 与 `--offload-arch gfx803` 分离写法、按平台传 host triple/bundle（不硬编码 linux/nul）、子进程超时与进程树清理、错误上下文、临时目录清理、成功时输出简短 patch 统计。

### 3.2 决策 2（P0）：Ninja 自包含/受管化

- Windows HIP 必需 Ninja；将 Ninja 作为面板内置或受管工具（优先随包/解压便携版；或 `toolchain` 组件走 downloader 下载 + SHA256 校验 + 清理重装），环境页显示为必需/可选状态，`missing_for_profile()` 覆盖 Windows HIP。
- `_default_generator()` / `_effective_generator()` 只在工具 `ok` 时选 Ninja；Windows GUI 不依赖外部 Developer Prompt 的 `cl` 判断来启用 Ninja（CMake 用 clang/ROCm 时只需 Ninja 本身；用 MSVC 时需解析 vcvars/SDK 环境，P1 可做显式 VsDevCmd 环境注入）。
- preflight 不再把 Ninja 缺失变成“请自己 winget 安装”的死路。

### 3.3 决策 3（P0）：单一事实来源的环境依赖模型 + 统一预检

- 全新 `services/deps.py`（或扩展 `toolchain.py`）定义 backend × 平台 × 条件依赖，环境页、构建前弹窗、preflight、安装器全部消费同一结果：
  - 依赖：Git、CMake（含最低版本/CMake 4 policy）、C/C++ 编译器+linker+SDK、Ninja/Make、Windows SDK/mt.exe/rc.exe、兼容 MSSTL、ROCm/HIP（含 GPU 兼容/gfx803 内核）、CUDA（含 vs nvcc/VS BuildCustomizations/驱动）、Vulkan SDK+loader+ICD、GPU 驱动、磁盘空间、环境路径。
  - 条件依赖：gfx803 legacy 的兼容 STL / 已内置 launcher；旧 tag/ROCm 5.7 的 CMake policy。
- 状态模型：`ready` / `missing`（可自动装/需手动/大小/权限）/ `broken`（含失败子项）/ `incompatible`（版本/硬件/组件组合不兼容 + `fix_action`）/ `not_needed` / `checking`；Store stub 归为 missing，不要误导“清理重装”。
- 真实可用性验证：对 `shutil.which` 只取第一个命中的问题改为多候选实跑验证（排除 WindowsApps/reparse point/stub）；Windows 检查 `link.exe`/`lib.exe`/`mt.exe`/SDK 头与库，最好用最小 `try_compile`/link smoke（可缓存）；Vulkan 真正加载 loader/枚举 ICD；GPU 驱动状态单列。
- PATH 修复：`platform/windows.py` 不再把 `WindowsApps` 放到工具搜索最前；`winget` 用绝对路径定位；保留 `%LOCALAPPDATA%\Microsoft\WindowsApps` 仅作为最后兜底或显式忽略 alias。
- 环境页 UI：顶部按后端结论（“CPU 可编译 / Vulkan 缺 2 项可一键装 / HIP 不兼容”）、依赖矩阵、每项修复动作、异步探测/刷新、可复制环境报告；启动检查覆盖所有必需项；安装后自动刷新缓存并可在用户确认后继续原构建意图。
- CMake 4 policy 通用化：不只在 gfx803 legacy 设置 `CMAKE_POLICY_VERSION_MINIMUM=3.5`；由 checkout/依赖策略检测决定，并在环境页/preflight 提示；允许选择 CMake 版本或回退 3.31 LTS（P1 可加）。

### 3.4 决策 4（P0）：显式构建环境 + profile 保护 + 缓存指纹

- 新 `build_env()`：以受控白名单构造环境（必须保留 Windows 系统变量、MSVC/Windows SDK 相关变量、代理/CA 变量、Linux 基础 PATH/system dirs），显式 prepend 已探测工具的绝对 bin 目录（CMake、编译器、Ninja、ROCm bin、SDK bin 等）；不依赖宿主 PATH 里碰巧存在的工具/stub。
- 关键环境/工具路径/版本/profile 快照写入日志与 manifest（脱敏），支持“复制复现命令”。
- 托管变量保护：legacy/后端必需变量（launcher、`hip_DIR`、`GGML_AVX2` 等、`CMAKE_POLICY_VERSION_MINIMUM`）禁止被 `profile.cmake_vars` 无声覆盖；用户可覆盖项校验并提示；`profile.env` 增加 UI 管理/白名单合并而非整体替换外 PATH。
- 缓存指纹文件：记录 generator、编译器路径/版本、关键 CMake vars、后端、arch、profile id；变化时自动清理旧缓存/旧产物（`bin/`、`lib/`、`.ninja_*`、VS 文件）并重建；清理失败要可见/重试；UI 提供“清理并重建”“清理构建缓存”。
- ProfileDialog：切换后端时重新计算默认 generator/build_dir（或阻止不兼容组合）；校验 arch 与当前 GPU；重复点击构建去重/锁 build_dir。

### 3.5 决策 5（P0）：可信验证（L3 最小推理）+ 失败语义降级

- `installs.probe()` 修复：检查返回码/超时/错误输出；与期望 backend 比对（HIP 构建不能静默变 cpu）；记录 rc/error；首次失败重试一次；超时适当放宽。
- 新增 L3 最小推理验证：
  - 随包携带或首次生成一个极小 GGUF（仓库 tests 已有 GGUF 生成工具可参考；需保证兼容当前及旧 llama.cpp 版本、许可清晰）；
  - 对 GPU 后端运行 `llama-cli -m tiny.gguf -n 1 -ngl 99`（或等价最小推理），确认返回码 0、输出非空、退出快；
  - 验证结果写入 manifest（`verified` / `verify_backend` / `verify_devices` / `verify_error`），版本列表显示“已验证/验证失败/未验证”；
  - 失败语义：构建完成但推理失败 → 标记 degraded/失败，不设为默认，UI 给修复建议与“重新验证”；提供“重新验证”按钮（已有版本可重跑）；高级设置可跳过（默认不跳）。
- 安装产物验证：确认期望可执行文件存在且为本次构建产物；检查个数/大小/时间戳；记录运行时依赖路径（ROCm/CUDA/Vulkan bin）到 manifest，启动时由 `installs.env_for()` 显式 prepend。

### 3.6 决策 6（P0）：日志持久化 + 诊断包 + 复现命令

- `Job` 日志完整落盘到 `logs_dir()`（不截断；内存仅保留预览；保留策略/清理按钮）；`log_lines` 配置生效或移除。
- 日志对话框支持复制/另存/打开日志文件夹；失败任务可一键导出诊断包 zip：完整日志、预检、工具/环境摘要（脱敏）、profile/build vars、CMakeCache、安装 manifest、复现命令。
- 子进程输出按字节读取并做编码回退（优先 UTF-8，失败回退本地代码页/OEM；MSVC/MSBuild 可设 `VSLANG=1033` 输出英文便于诊断），保留原始字节日志用于诊断。
- `diagnose()` 扩充规则（CMake policy、generator mismatch、mt.exe、DLL 加载、权限、磁盘、路径过长、Store stub/9009、RPC 等），返回命中上下文；失败卡片提供修复动作。
- 任务取消/超时：每次任务独立进程组/Job Object，取消杀整棵进程树（Windows `taskkill /T /F` 或 task-scoped job；Linux killpg）；所有子进程（configure/build/launcher/installer）有超时/心跳；避免 stdout 管道阻塞；UAC/安装器取消语义明确；退出码 3010/1641 标“需重启”，重启后自动继续检测。

### 3.7 决策 7（P0）：安装原子化与生命周期

- `_copy_install()` 改为 staging（同卷临时目录）→ 校验 → 原子替换/备份回滚；覆盖前检测目标是否被运行中的 server/文件锁占用并提示停止；不毁坏旧安装。
- 同 commit 重编使用唯一 build id/时间戳目录或在成功后原子切换；避免 slug 碰撞；`_artifact_dir()` 只选择本次构建产物（时间戳/配置匹配），避免 generator 切换后挑到旧 `bin/Release`。
- 安装/卸载清理孤儿目录（`.trash` 实际删除或提示）、失败构建中间目录清理策略、旧版本保留策略；`cfg.save()` 失败要回滚/告警；构建失败记录结构化状态与日志路径。

### 3.8 决策 8（P1/P2）：首次成功路径与生态

- P1：首次成功 checklist（环境 → 源码 → 构建 → 模型 → 启动）；模型一键下载（固定 URL+sha256+大小，走 mirror/代理，可取消/续传/离线导入）；下载完整性校验统一；代理/镜像/离线/本地安装包设置；多版本工具选择（ROCm/VS/CMake/MSSTL/Python）；更新检查；版本单一来源；签名（P2）。
- P2：预编译快速路径、自动更新、原生 launcher、高级诊断、winget/AppImage、受管 Python 可选组件（仅未来出现新 Python 需求）。

---

## 4. 分阶段执行路线图

> 每个阶段按可合并 PR 拆分；先写失败测试/冻结冒烟再改；阶段出口附验收清单。

### 阶段 0：基线与护栏（约 1.5–2 人日）

- [ ] 冻结产物冒烟基线：CI 构建 Windows zip/setup + Linux tar/deb 后运行 `--version`、`--selftest`，并验证打包内 `_internal/llama_panel/data/hip_legacy_compile.py` 等数据存在；构造“PATH 仅 System32 + WindowsApps stub、无外部 Python”的冻结测试（先红）。
- [ ] 打包 spike：验证 PyInstaller 6 第二 console EXE 与主程序共享 COLLECT 的可行性；不行则确定 embeddable Python 备选方案；记录结论。
- [ ] 解除测试对真实环境依赖：legacy preflight 测试 mock 工具/缓存路径；`test_installs.py` 增加 Windows 用例；新增 stub/假 exe/中文空格路径 fixture。
- [ ] 版本号单一来源准备：`__version__` 注入 Inno/version_info；release workflow 增加 pytest/ruff 前置。

**退出标准**：能在 CI 自动化复现“打包版无外部 Python 时 gfx803 launcher 失败”；spike 有明确结论。

### 阶段 1：P0-1 消除外部 Python + launcher 路径/健壮性（约 2.5–4 人日）

- [ ] 新增 `packaging/hip_launcher_entry.py`；spec 增加 `console=True` 的 `llama-panel-hip-launcher.exe`；`build.ps1`/release/CI 打包产物包含并冒烟。
- [ ] `builder._hip_legacy_assets()` 优先使用内置 launcher exe；`CMAKE_CXX_COMPILER_LAUNCHER` 直接指向 exe，不再生成 `.cmd`；manifest 记录 launcher 类型/路径/sha256。
- [ ] 源码运行回退路径加固：`_python_candidates()` 先排除 `WindowsApps`/reparse/stub（不先执行）、补注册表/`py -0p`/常见目录、缓存；`_python_works` 健壮（sitecustomize 警告不误杀）；找不到时 preflight 报错而不是静默降级。
- [ ] launcher 脚本加固：`@rsp` 展开、`--offload-arch` 两种写法、平台 host triple/bundle、子进程超时/进程树清理、临时目录清理、成功 patch 统计日志、错误含 source/step/arch 上下文。
- [ ] 修复 `-I` 等 flags 引号/空格路径/中文路径；相关单元测试（中文路径、空格路径、长参数、无 Python、stub、假 exe）。
- [ ] 文档修正：README 说明 gfx803 无需外部 Python；known-issues 更新实现细节。

**验收**：
- 冻结版在“PATH 无 Python、仅有 WindowsApps stub”环境构建 gfx803 成功并通过最小推理；
- 中文用户名/含空格路径构建成功；
- 源码运行且无可用 Python 时 preflight 给出清楚错误，不生成半残 launcher；
- 单测覆盖内置 launcher 解析、回退 stub 过滤、launcher 参数/退出码。

### 阶段 2：P0-2/P0-3 Ninja + 统一环境模型 + 真实验证（约 3.5–5.5 人日）

- [ ] 引入 Ninja 组件/内置管理；环境页状态；`missing_for_profile()` 覆盖 Windows HIP；`_default_generator`/`_effective_generator` 使用真实 `ok`；缺失给出一键安装/随包路径。
- [ ] 新增依赖图 `deps.py`（backend × 平台 × 条件）：环境页、启动检查、缺失弹窗、preflight 统一消费；preflight 结构化（code/level/message/fix/action）。
- [ ] 状态模型加 `incompatible`；Store stub 判 missing；WindowsApps 不再置顶 PATH；`which_all_verified` 多候选验证；PATH 变化时缓存失效。
- [ ] 真实工具校验：MSVC + Windows SDK/mt/link/头文件 + 最小链接 smoke；ROCm clang 实际执行；CUDA 驱动/`nvcc` 编译 smoke（按选择的 VS generator 查 BuildCustomizations）；Vulkan loader/ICD/`glslc` 编译最小 shader；Linux 编译器/链接 smoke；macOS `xcrun --find clang` + SDK。
- [ ] 兼容 MSSTL 纳入环境页（自动找已装 VS 14.3x/14.4x 或 `C:\Tools\MSSTL-*` / env；可一键选择/下载；显示 shim 回退状态）；磁盘按 repo/build/install/cache 多盘与 backend 估算阈值并拦截。
- [ ] CMake 4 policy 通用化（按 checkout/依赖检测），环境页/预检说明；补诊断规则。
- [ ] 环境页 UI：按后端结论、依赖矩阵、修复动作、异步刷新、可复制环境报告；启动检查覆盖全部必需项；安装后自动刷新并可选继续原构建。
- [ ] 测试：无 Python/仅 stub、Ninja 缺失、SDK/mt 缺失、STL 缺失/空壳、多 VS、假工具只打印版本、磁盘不足、状态映射、预检不变量（preflight error 必须在环境页可见）。

**验收**：
- 干净 Windows + PATH 仅 WindowsApps stub 下，环境页能说明每项状态并成功一键准备 HIP 构建依赖（内置/受管 Ninja/launcher，无需外部 Python）；
- 删除 mt.exe/伪造 cl 版本/删除 ICD 等均被识别并给修复动作；
- 环境页/预检/构建前弹窗结论一致。

### 阶段 3：P0-4/P0-6/P0-7/P0-8 构建环境、日志诊断、安装原子化、取消/编码（约 5.5–8 人日）

- [ ] `build_env()` 白名单 + 显式工具路径；保留 MSVC/SDK/系统/代理/CA 变量；构建日志与 manifest 记录环境快照；profile.env/cmake_vars 托管键保护；ProfileDialog 重新计算 generator/build_dir/arch 校验；重复构建去重/锁。
- [ ] 缓存指纹文件：generator/编译器/关键变量变化自动清旧缓存和旧 `bin/lib` 产物；清理失败可见/重试；UI “清理并重建”。
- [ ] 完整日志落盘、编码回退、诊断包 zip（脱敏）、复现命令、日志可复制/另存/打开目录；diagnose 规则扩充。
- [ ] 任务级进程树取消（Windows taskkill/Job 对象；Linux killpg）、子进程超时/心跳、stdout 管道防阻塞、UAC/polkit 取消与重试语义、3010/1641 需重启状态持久化。
- [ ] 安装原子化 staging + 校验 + 替换/回滚；检查运行中 server/文件锁；本次构建产物校验；manifest 记录 runtime 依赖路径；孤儿 `.trash`/旧 build dir 清理策略；同 commit 重编版本目录策略。

**验收**：构建日志完整可导出；取消立即结束整棵进程树且任务队列不卡；旧安装不会被失败复制破坏；切换 generator/工具链后自动清旧产物并可重建；中文 Windows 输出可读；失败复现命令可独立执行。

### 阶段 4：P0-5 可信验证 L3（约 2–2.5 人日）

- [ ] 选择/生成并随包附带极小 GGUF 烟雾模型（固定校验和、许可明确、兼容当前/旧版本；必要时首次运行生成）；实现 L3 最小推理（GPU `-ngl 99`）。
- [ ] 修复 `installs.probe()` 返回码/超时/期望 backend 校验/重试；验证结果写入 manifest；degraded 不设默认；版本列表展示与“重新验证”按钮；高级跳过验证开关。
- [ ] 测试：假 launcher/坏模型/超时 → 验证失败不设默认；GPU 后端真机矩阵（gfx803 ROCm、Vulkan、CPU）验证通过；旧版本兼容。

**验收**：故意破坏 gfx803 launcher 行为时构建验证明确失败且不设默认；正常配置下验证通过；manifest/UI 可见。

### 阶段 5：P1（约 12–18 人日，按优先级分批）

- [ ] P1-1 首次成功 checklist / onboarding（环境 → 源码 → 构建 → 模型 → 启动，5 次点击内可完成）。
- [ ] P1-2 模型下载引导：推荐小 GGUF（固定 URL+sha256+大小、走镜像/代理、进度/取消/续传、离线导入）。
- [ ] P1-3 下载完整性：所有下载项 SHA256/签名（CMake/MinGit/Ninja/MSVC/模型/更新）；固定版本清单或 GitHub digest（先实测）；缓存命中校验；镜像篡改回退。
- [ ] P1-4 网络/代理/离线/本地安装包设置；透传代理给提权进程；离线模式与本地文件选择；自定义工具目录。
- [ ] P1-5 缓存指纹/清理重建 UI 已并入阶段 3 的基础后，补“删除构建目录/回收空间”与失败恢复。
- [ ] P1-6 安装幂等/断点/意图持久化（关闭再开继续；环境页一键准备完成给下一步；需重启跨会话）。
- [ ] P1-7 更新检查 + 版本号单一来源（tag 校验、下载校验、不自动更新默认）。
- [ ] P1-8 CI 扩展：冻结产物冒烟（Win/Linux）、Linux deb 安装冒烟、`--selftest` Windows/macOS、干净 VM 脚本可选、release 前跑 pytest/ruff。
- [ ] P1-9 真机矩阵与发布 checklist：干净 Windows（CPU/Vulkan/CUDA/ROCm gfx803）、干净 Ubuntu（CPU/Vulkan/ROCm）、中文/空格路径、离线/代理、UAC/polkit 取消；记录诊断包。
- [ ] P1-10 环境探测异步/性能优化（启动不阻塞、缓存 + 后台刷新）；多版本工具选择 UI（ROCm 5.7/7.x、VS 实例、CMake、MSSTL、Python）；macOS Homebrew PATH/Linux VULKAN_SDK 等补全；Linux launcher 跨平台修正。
- [ ] P1-11 CUDA/VS 双实例 BuildCustomizations 路径修复、GPU 驱动真实检测；环境页 summary 与卡片状态一致。

### 阶段 6：P2（按反馈/成本排序）

- [ ] 原生 C++/Rust launcher（去掉 PyInstaller helper；golden tests 护航）。
- [ ] 代码签名（Windows Authenticode / SmartScreen）、macOS 公证、发布 provenance/SBOM。
- [ ] 预编译 llama.cpp 快速路径（CPU/Vulkan/CUDA）。
- [ ] 自动更新（签名校验、回滚、企业禁用开关）。
- [ ] 高级诊断/错误聚类（opt-in）、winget/AppImage/Flatpak/AUR 等渠道。
- [ ] 受管 Python 组件（仅当未来出现非 launcher Python 功能时）。

---

## 5. 测试策略（必须补齐）

### 5.1 单元测试（无需真实工具链，可离线在 Linux/Windows/macOS 跑）

- launcher：冻结态优先内置 launcher exe；源码态回退 Python；`WindowsApps` stub 不执行即跳过、无 Python 返回空；缓存失效；`.py`/JSON golden patch 测试保留并扩充（含 `s_add_u32`、跨边界 wide load）。
- 状态/预检：`toolchain._entry()` 新状态 `incompatible/missing/broken/not_needed`；依赖图与 preflight 一致性；Store stub → missing；WindowsApps PATH 顺序；SDK/mt/STL/驱动/磁盘阈值；CMake 4 policy 在 legacy 与非 legacy 均正确。
- 构建环境：白名单保留/排除表（Windows/Linux）、显式 PATH、代理/CA 透传、托管变量保护、profile env/cmake_vars 校验、缓存指纹变化触发清理。
- 日志/诊断：>4000 行不截断落盘；编码回退；脱敏（token/代理凭据不能入诊断包）；复现命令含引号/中文路径。
- 验证语义：L3 成功/失败/超时/坏模型；degraded 不设默认；重新验证；backend 不一致报错。
- 打包一致性：`__version__` 与 Inno/version_info/资产名一致；spec 数据包含 `data/*.py`（尤其 `hip_legacy_compile.py`）。

### 5.2 集成测试

- 伪工具树/假 exe：只打印版本但无法编译 → 判 broken；安装/清理/重装流程；UAC 取消/需重启（3010）。
- 伪构建：Ninja/VS 进度、取消进程树、超时、心跳、日志落盘；替换失败回滚旧安装；生成器切换自动清旧产物。
- UI offscreen：环境页依赖矩阵/状态/按钮、预检错误修复动作、日志导出、首次 checklist、重新验证、诊断包入口。
- 打包产物：在 CI 构建 zip/setup/tar/deb 并运行 `--version`/`--selftest`/launcher 冒烟/数据文件检查/无外部 Python 的 PATH 场景。

### 5.3 系统/端到端（干净环境 + 真机）

- 干净 Windows 11 VM（无 Git/CMake/Python/Ninja/MSVC/Vulkan SDK，PATH 仅 WindowsApps stub）：setup 安装 → 首启 → 一键准备 → CPU 构建 → 推理；加分：Vulkan / CUDA 真机 / ROCm 5.7 gfx803 真机。
- 干净 Ubuntu 22.04/24.04：tar/deb → 包管理器一键安装 → 构建 → 推理；root/无 pkexec/取消授权/Arch 冒烟。
- 离线/企业网络：仅本地缓存安装、镜像被阻断回退、自定义代理/CA、断网清晰提示。
- 路径/编码：中文用户名、中文/空格安装与构建路径、中文模型文件、长路径；ROCm 对非 ASCII 路径实际容忍度若失败，加 preflight 警告建议英文路径。
- 权限/资源：磁盘不足、低内存 jobs 自动下调、UAC/polkit 取消、运行中 server 占用安装目录、取消/断电恢复 `.part`/CMakeCache 残留。
- 真机矩阵：Windows CPU/Vulkan/CUDA/ROCm gfx803；Linux CPU/Vulkan/ROCm；每次涉及 launcher/ROCm/compat 改动的 release 必须 gfx803 真机验证并保存诊断包。

### 5.4 CI 要求

- PR 必备：ruff + pytest（现矩阵 + 新增用例）、Windows/Linux/macOS offscreen selftest、冻结产物快速冒烟（至少 Win/Linux）。
- Nightly/Release：三平台打包产物冒烟、deb 容器安装、README/ known-issues 文案核对；release tag 前跑全套测试（当前 release workflow 不跑测试需修）。
- GPU 真机矩阵可用手动/schedule 触发，不阻塞普通 PR。

---

## 6. 涉及模块/文件地图

- 打包/发布：`packaging/llama-panel.spec`、`packaging/entry.py`、新增 `packaging/hip_launcher_entry.py`、`packaging/windows/build.ps1`、`packaging/windows/llama-panel.iss`、`packaging/windows/version_info.txt`、`packaging/linux/build_deb.sh`、`Makefile`、`.github/workflows/ci.yml`、`release.yml`。
- 服务层：`services/builder.py`、`toolchain.py`、新增 `deps.py`（或模块化）、`installs.py`、`tasks.py`、`downloader.py`、`compat.py`、`rocm_support.py`、`detect.py`、`models.py`、新增 `diagnostics.py`、可选 `update.py`。
- 平台层：`platform/base.py`（which_all_verified/stub 过滤）、`windows.py`（PATH 顺序/SDK/VS 映射/VsDevCmd 可选）、`linux.py`、`darwin.py`。
- UI：`ui_qt/environment.py`、`window.py`、`repos.py`、`installs.py`、`models.py`、`run.py`、`dialogs.py`、`widgets.py`。
- 数据/文档：`data/diagnostics.json`、`data/hip_legacy_compile.py`、新增烟雾模型资产/生成脚本、`README*.md`、`docs/known-issues.md`、`docs/architecture.md`、本文件。
- 测试：`tests/test_builder.py`、`test_toolchain.py`、`test_ui_qt.py`、`test_hip_legacy_compile.py`、`test_downloader.py`、`test_installs.py`、`test_platform.py`、`test_compat.py`、`conftest.py`。

---

## 7. 风险与待验证 Spike（实施前先做）

1. **PyInstaller 第二 console EXE 与主程序共享 COLLECT**：需 spike 实测；不行则退化为独立 onedir 子包/onefile 或 embeddable Python 内置方案（不退回“要求用户安装 Python”）。
2. **微型 GGUF 烟雾模型**：生成/打包最小模型，验证兼容当前与旧 llama.cpp、许可清晰、推理耗时与超时阈值。
3. **GitHub API digest / 固定版本清单**：自动下载项校验策略需实测字段可用性；拿不到 digest 时使用仓库内固定 `versions.json` + SHA256 并在发布时更新。
4. **非 ASCII 路径**：ROCm clang/hipconfig 对中文/空格的容忍度需真机确认；若失败在 preflight 给出明确警告与迁移建议。
5. **构建环境白名单**：MSVC/Ninja/vcvars 依赖变量复杂，需 Windows 真机回归；Linux gcc/ld 依赖默认库路径，白名单需保留 `/usr/bin:/bin` 等；代理/CA 变量必须透传。
6. **自动安装/提权**：MSVC/CUDA/ROCm 体积大、UAC/polkit 交互、企业网络/离线、退出码 3010/1641 需逐个验证；提权子进程环境（代理）透传方案需实测。
7. **状态模型兼容**：现有 `test_toolchain.py`/`test_ui_qt.py` 依赖字段/文案，先加新状态测试再迁移旧字段。

---

## 8. 建议下一批立即任务（可直接建 issue）

1. **P0-1 launcher 去外部 Python**：spec 第二 console EXE + builder 解析 + 去掉 `.cmd` + 中文/空格路径 + 冻结无 Python 冒烟（先 spike，再实现）。
2. **P0-2 Ninja 纳入环境页/一键安装**（小、独立、立即减少断点）。
3. **P0-3 环境依赖模型与预检前移**：先接入 Ninja/Python(已内置后无需外部)/Windows SDK/mt.exe/STL，状态 `incompatible` 与 stub 过滤，PATH 顺序修复。
4. **P0-6/7 日志落盘 + 诊断包 + 原子安装**（可与 3 并行，接口约定后并行）。
5. **P0-5 L3 最小推理验证**（依赖烟雾模型 spike 结论）。
6. **P0-4 显式构建环境 + 缓存指纹/profile 保护**（风险最高，放稍后但必须做）。
