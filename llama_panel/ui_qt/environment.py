"""Environment check page: inspect and install compiler toolchains."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QScrollArea, QVBoxLayout, QWidget

from ..services import detect, toolchain
from . import dialogs, widgets


class EnvironmentPage(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.setObjectName("pageRoot")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        self.body = QWidget()
        self.body.setObjectName("scrollInner")
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(18, 18, 18, 18)
        self.body_layout.setSpacing(14)
        self.body_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        scroll.setWidget(self.body)
        outer.addWidget(scroll)
        self.refresh()

    def refresh(self) -> None:
        widgets.clear_layout(self.body_layout)
        entries = toolchain.status(self.win.info)
        by_id = {entry["id"]: entry for entry in entries}
        base = [by_id[key] for key in ("git", "cmake", "compiler") if key in by_id]
        ninja = by_id.get("ninja")
        if ninja is not None and (ninja.get("applicable") or ninja.get("ok")):
            base.insert(2, ninja)
        shown_ids = {entry["id"] for entry in base}
        gpu = [
            entry
            for entry in entries
            if entry["id"] not in shown_ids
            and entry["id"] != "ninja"
            and not entry["required"]
            and entry["applicable"]
        ]
        missing_base = [entry for entry in base if entry["required"] and not entry["ok"]]

        self.body_layout.addWidget(
            widgets.page_header(
                "环境检查",
                "检测并验证编译 llama.cpp 所需的工具链：未安装可一键安装，不完整或不可用可清理后完整重装",
                [widgets.button("重新检测", on_click=self._redetect)],
            )
        )

        if missing_base:
            self.body_layout.addWidget(self._missing_card(missing_base))

        summary_card = widgets.card(spacing=8)
        summary_card.layout().addWidget(widgets.card_title("本机环境"))
        for line in detect.summary_lines(self.win.info):
            label = widgets.dim(line, wrap=True, selectable=True)
            label.setMinimumWidth(420)
            summary_card.layout().addWidget(label)
        info = self.win.info or {}
        disk_entries = info.get("disk_paths") or (info.get("disk") or {}).get("paths") or []
        low_disks = []
        for item in disk_entries:
            try:
                free_gib = float(item.get("free_gib", 100))
            except (TypeError, ValueError):
                continue
            if free_gib < 3.0:
                low_disks.append((item, free_gib))
        if low_disks:
            description = "、".join(
                f"{item.get('path') or item.get('kind', '')}（{free_gib} GiB）"
                for item, free_gib in low_disks
            )
            summary_card.layout().addWidget(
                widgets.label(
                    f"磁盘可用空间不足：{description}；编译至少需要 3 GiB 可用空间。",
                    "warnText",
                    wrap=True,
                )
            )
        self.body_layout.addWidget(summary_card)

        base_card = widgets.card(spacing=6)
        base_card.layout().addWidget(widgets.heading("基础编译工具"))
        base_card.layout().addWidget(
            widgets.dim(
                "编译任意后端都需要 Git、CMake 和 C/C++ 编译器；Windows 上使用 HIP 后端还需要 Ninja 生成器。",
                wrap=True,
            )
        )
        for entry in base:
            base_card.layout().addWidget(widgets.hline())
            base_card.layout().addWidget(self._entry_row(entry))
        self.body_layout.addWidget(base_card)

        gpu_card = widgets.card(spacing=6)
        gpu_card.layout().addWidget(widgets.heading("GPU 后端工具（可选）"))
        gpu_card.layout().addWidget(
            widgets.dim(
                "检测到对应显卡时会出现 CUDA / Vulkan / ROCm 选项；只编译 CPU 版本无需安装。",
                wrap=True,
            )
        )
        if gpu:
            for entry in gpu:
                gpu_card.layout().addWidget(widgets.hline())
                gpu_card.layout().addWidget(self._entry_row(entry))
        else:
            gpu_card.layout().addWidget(widgets.dim("未检测到可加速的 GPU，暂时不需要额外工具链。"))
        self.body_layout.addWidget(gpu_card)

        note = widgets.card(spacing=6)
        note.layout().addWidget(widgets.heading("安装与验证说明"))
        note.layout().addWidget(
            widgets.dim(
                "• 面板会实际运行每个工具（如 cmake --version、ninja --version、nvcc --version、cl.exe）并检查关键文件，"
                "确认环境「已安装且可用」；目录存在但无法运行或文件不完整的安装会标记为「不完整」。\n"
                "• 未安装：点「一键安装 / 安装」自动下载配置；不完整或不可用：点「清理并重装」，面板会先清理残余文件与缓存，再完整重装并重新验证。\n"
                "• 已安装但版本/硬件组合不兼容（例如 CUDA 与当前 Visual Studio 生成器不匹配、ROCm 与显卡不匹配）"
                "会标记为「不兼容」，点「查看修复方法」按建议升级或切换版本/生成器。\n"
                "• 面板自己安装的 CMake / Ninja / MinGit 可点「删除」移除，删除后该环境回到「未安装」，可重新一键安装；"
                "系统级安装（如 MSVC、CUDA、系统 Git）请用系统卸载工具卸载后点「重新检测」，或直接「清理并重装」覆盖修复。\n"
                "• 自动安装需要联网，下载大小因工具而异（CMake 约 55–90 MB，Ninja 约 2 MB，MSVC Build Tools 约 4–8 GB，CUDA 约 3–4 GB）；"
                "Windows 安装 MSVC / CUDA / Vulkan SDK 时会弹出管理员权限确认（UAC）。\n"
                "• 工具安装完成后会自动重新检测并验证可用性；如果通过 winget / 包管理器安装后没识别到，点「重新检测」即可。",
                wrap=True,
            )
        )
        self.body_layout.addWidget(note)

    def _missing_card(self, missing_base: list[dict]) -> QWidget:
        broken = [entry for entry in missing_base if entry.get("state") == toolchain.STATE_BROKEN]
        missing = [entry for entry in missing_base if entry.get("state") != toolchain.STATE_BROKEN]
        card = widgets.card(spacing=8)
        card.layout().addWidget(widgets.card_title("编译环境不完整"))
        lines: list[str] = []
        if missing:
            lines.append("缺少（未安装）：" + "、".join(entry["label"] for entry in missing) + "。")
        for entry in broken:
            reason = (
                entry.get("missing_detail") or "；".join(entry.get("problems") or []) or "可用性检测未通过"
            )
            lines.append(f"{entry['label']}：检测到不完整或不可用的安装（{reason}）。")
        if broken:
            lines.append("建议点击「清理残余并完整重装」，面板会先清理残余文件再重新安装并验证可用性。")
        else:
            lines.append("安装后即可在「仓库」页编译 llama.cpp。")
        card.layout().addWidget(widgets.label("\n".join(lines), "warnText", wrap=True))
        if missing and all(entry["installable"] for entry in missing):
            card.layout().addWidget(
                widgets.button(
                    "一键安装缺失的基础工具",
                    "primary",
                    lambda: self._install_many(missing),
                ),
                0,
                Qt.AlignmentFlag.AlignLeft,
            )
        if broken and all(entry["installable"] for entry in broken):
            card.layout().addWidget(
                widgets.button(
                    "清理残余并完整重装",
                    "primary" if not missing else None,
                    lambda: self._reinstall_many(broken),
                ),
                0,
                Qt.AlignmentFlag.AlignLeft,
            )
        return card

    def _entry_row(self, entry: dict) -> QWidget:
        widget = QWidget()
        layout = QHBoxLayout(widget)
        layout.setContentsMargins(4, 8, 4, 8)
        layout.setSpacing(12)
        left = QVBoxLayout()
        left.setSpacing(2)
        left.addWidget(widgets.label(entry["label"], "rowTitle"))
        description = widgets.dim(entry["description"], wrap=True)
        description.setMinimumWidth(360)
        left.addWidget(description)
        detail = widgets.dim(entry["detail"], wrap=True, selectable=True)
        detail.setMinimumWidth(360)
        left.addWidget(detail)
        check = entry.get("check") or ""
        if check:
            check_label = widgets.dim(check, wrap=True)
            check_label.setMinimumWidth(360)
            left.addWidget(check_label)
        recommendation = entry.get("recommendation") or ""
        if recommendation:
            rec_label = widgets.dim(f"适配建议：{recommendation}", wrap=True)
            rec_label.setMinimumWidth(360)
            left.addWidget(rec_label)
        layout.addLayout(left, 1)

        state = entry.get("state") or ("ready" if entry["ok"] else "missing")
        if state == toolchain.STATE_READY:
            layout.addWidget(widgets.pill("已就绪", "ok"), 0, Qt.AlignmentFlag.AlignVCenter)
            if entry.get("removable"):
                layout.addWidget(
                    widgets.button(
                        "删除",
                        tooltip="删除面板管理的安装文件，删除后回到「未安装」，可重新一键安装",
                        on_click=lambda: self._remove(entry),
                    ),
                    0,
                    Qt.AlignmentFlag.AlignVCenter,
                )
        elif state == toolchain.STATE_UNAVAILABLE:
            layout.addWidget(widgets.pill("不适用", "neutral"), 0, Qt.AlignmentFlag.AlignVCenter)
        elif state == toolchain.STATE_INCOMPATIBLE:
            kind = "err" if entry["required"] else "warn"
            layout.addWidget(widgets.pill("不兼容", kind), 0, Qt.AlignmentFlag.AlignVCenter)
            layout.addWidget(
                widgets.button(
                    "查看修复方法",
                    "primary",
                    lambda: self._show_fix(entry),
                ),
                0,
                Qt.AlignmentFlag.AlignVCenter,
            )
            if entry.get("removable"):
                layout.addWidget(
                    widgets.button(
                        "删除",
                        tooltip="删除面板管理的安装文件，删除后回到「未安装」，可重新一键安装",
                        on_click=lambda: self._remove(entry),
                    ),
                    0,
                    Qt.AlignmentFlag.AlignVCenter,
                )
        elif state == toolchain.STATE_BROKEN:
            kind = "err" if entry["required"] else "warn"
            layout.addWidget(widgets.pill("不完整", kind), 0, Qt.AlignmentFlag.AlignVCenter)
            if entry["installable"]:
                layout.addWidget(
                    widgets.button("清理并重装", "primary", lambda: self._reinstall(entry)),
                    0,
                    Qt.AlignmentFlag.AlignVCenter,
                )
            elif entry.get("install_hint"):
                layout.addWidget(
                    widgets.button("如何安装", on_click=lambda: self._show_hint(entry)),
                    0,
                    Qt.AlignmentFlag.AlignVCenter,
                )
            if entry.get("removable"):
                layout.addWidget(
                    widgets.button(
                        "删除",
                        tooltip="删除面板管理的残余文件，删除后回到「未安装」",
                        on_click=lambda: self._remove(entry),
                    ),
                    0,
                    Qt.AlignmentFlag.AlignVCenter,
                )
        else:
            kind = "err" if entry["required"] else "warn"
            layout.addWidget(widgets.pill("未安装", kind), 0, Qt.AlignmentFlag.AlignVCenter)
            if entry["installable"]:
                layout.addWidget(
                    widgets.button("一键安装", "primary", lambda: self._install(entry)),
                    0,
                    Qt.AlignmentFlag.AlignVCenter,
                )
            elif entry.get("install_hint"):
                layout.addWidget(
                    widgets.button("如何安装", on_click=lambda: self._show_hint(entry)),
                    0,
                    Qt.AlignmentFlag.AlignVCenter,
                )
        return widget

    def _confirm_body(self, entries: list[dict]) -> str:
        lines = [
            f"• {entry['label']}：{entry['description']}（{entry['size']}"
            + ("，需要管理员权限）" if entry["admin"] else "，无需管理员权限）")
            for entry in entries
        ]
        body = "将自动下载并安装：\n\n" + "\n".join(lines)
        if any(entry["admin"] for entry in entries):
            body += "\n\n安装过程中系统会弹出管理员授权窗口，请点击允许/输入密码。"
        body += "\n\n安装完成后会自动重新检测环境。"
        return body

    def _install(self, entry: dict) -> None:
        title = f"安装 {entry['label']}"
        if not dialogs.confirm(self.win, title, self._confirm_body([entry]), accept_label="开始安装"):
            return
        self.win.install_tools([entry["id"]])

    def _install_many(self, entries: list[dict]) -> None:
        if not dialogs.confirm(
            self.win,
            "安装缺失的基础工具",
            self._confirm_body(entries),
            accept_label="开始安装",
        ):
            return
        self.win.install_tools([entry["id"] for entry in entries])

    def _reinstall(self, entry: dict) -> None:
        reason = entry.get("missing_detail") or "；".join(entry.get("problems") or []) or "可用性检测未通过"
        body = (
            f"{entry['label']} 当前不完整或不可用：{reason}\n\n"
            "将先清理面板管理的残余文件与下载缓存，然后完整重新安装"
            + ("（需要管理员权限）" if entry["admin"] else "（无需管理员权限）")
            + f"，预计大小 {entry['size']}。\n\n安装完成后会自动重新检测并验证环境是否可用。"
        )
        if not dialogs.confirm(
            self.win,
            f"清理并重装 {entry['label']}",
            body,
            accept_label="清理并重装",
            destructive=True,
        ):
            return
        self.win.reinstall_tools([entry["id"]])

    def _reinstall_many(self, entries: list[dict]) -> None:
        lines = [
            f"• {entry['label']}：{entry.get('missing_detail') or '可用性检测未通过'}（{entry['size']}"
            + ("，需要管理员权限）" if entry["admin"] else "，无需管理员权限）")
            for entry in entries
        ]
        body = (
            "以下环境不完整或不可用：\n\n"
            + "\n".join(lines)
            + "\n\n将先清理面板管理的残余文件与下载缓存，再完整重装并自动重新检测验证可用性。"
        )
        if not dialogs.confirm(
            self.win,
            "清理残余并完整重装",
            body,
            accept_label="清理并重装",
            destructive=True,
        ):
            return
        self.win.reinstall_tools([entry["id"] for entry in entries])

    def _remove(self, entry: dict) -> None:
        existing = [path for path in toolchain.managed_component_paths(entry["id"]) if path.exists()]
        listing = "\n".join(f"• {path}" for path in existing) or "• 面板管理的安装文件"
        body = (
            f"将从面板数据目录删除 {entry['label']} 的安装文件：\n{listing}\n\n"
            "删除后该环境会回到「未安装」状态，可随时重新一键安装。"
        )
        if not dialogs.confirm(
            self.win,
            f"删除 {entry['label']}",
            body,
            accept_label="删除",
            destructive=True,
        ):
            return
        self.win.remove_tools([entry["id"]])

    def _show_hint(self, entry: dict) -> None:
        dialogs.alert(self.win, f"安装 {entry['label']}", entry.get("install_hint", ""), "info")

    def _show_fix(self, entry: dict) -> None:
        lines = [f"{entry['label']} 当前与系统环境不兼容。"]
        reason = entry.get("missing_detail") or "；".join(entry.get("problems") or [])
        if reason:
            lines.append(f"原因：{reason}")
        recommendation = entry.get("recommendation") or ""
        fix = entry.get("fix_action") or recommendation
        if fix:
            lines.append(f"修复建议：{fix}")
        if recommendation and recommendation != fix:
            lines.append(f"适配建议：{recommendation}")
        dialogs.alert(self.win, f"{entry['label']} 不兼容", "\n\n".join(lines), "warning")

    def _redetect(self) -> None:
        self.win.redetect()
