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
        gpu = [entry for entry in entries if not entry["required"] and entry["applicable"]]
        missing_base = [entry for entry in base if not entry["ok"]]

        self.body_layout.addWidget(
            widgets.page_header(
                "环境检查",
                "检测编译 llama.cpp 所需的工具链；缺失项可以一键自动下载安装",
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
        self.body_layout.addWidget(summary_card)

        base_card = widgets.card(spacing=6)
        base_card.layout().addWidget(widgets.heading("基础编译工具"))
        base_card.layout().addWidget(
            widgets.dim("编译任意后端都需要 Git、CMake 和 C/C++ 编译器。", wrap=True)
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
        note.layout().addWidget(widgets.heading("安装说明"))
        note.layout().addWidget(
            widgets.dim(
                "• 自动安装需要联网，下载大小因工具而异（例如 CMake 约 60 MB，MSVC Build Tools 约 4–8 GB，CUDA 约 3–4 GB）。\n"
                "• Windows 安装 MSVC / CUDA / Vulkan SDK 时会弹出管理员权限确认（UAC），Linux 会弹出管理员授权窗口。\n"
                "• 工具会安装到系统标准位置或面板自己的数据目录；安装完成后会自动重新检测，无需重启面板。\n"
                "• 如果系统已通过 winget / 包管理器安装工具但面板没识别到，点「重新检测」即可。",
                wrap=True,
            )
        )
        self.body_layout.addWidget(note)

    def _missing_card(self, missing_base: list[dict]) -> QWidget:
        card = widgets.card(spacing=8)
        card.layout().addWidget(widgets.card_title("编译环境不完整"))
        names = "、".join(entry["label"] for entry in missing_base)
        card.layout().addWidget(
            widgets.label(
                f"缺少：{names}。安装后即可在「仓库」页编译 llama.cpp。",
                "warnText",
                wrap=True,
            )
        )
        if all(entry["installable"] for entry in missing_base):
            card.layout().addWidget(
                widgets.button(
                    "一键安装缺失的基础工具",
                    "primary",
                    lambda: self._install_many(missing_base),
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
        layout.addLayout(left, 1)

        if entry["ok"]:
            layout.addWidget(widgets.pill("已就绪", "ok"), 0, Qt.AlignmentFlag.AlignVCenter)
        elif not entry["applicable"]:
            layout.addWidget(widgets.pill("不适用", "neutral"), 0, Qt.AlignmentFlag.AlignVCenter)
        else:
            kind = "err" if entry["required"] else "warn"
            layout.addWidget(widgets.pill("缺失", kind), 0, Qt.AlignmentFlag.AlignVCenter)
            if entry["installable"]:
                layout.addWidget(
                    widgets.button("安装", "primary", lambda: self._install(entry)),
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

    def _show_hint(self, entry: dict) -> None:
        dialogs.alert(self.win, f"安装 {entry['label']}", entry.get("install_hint", ""), "info")

    def _redetect(self) -> None:
        self.win.redetect()
