"""Versions page: registered runnable binaries."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QHBoxLayout, QScrollArea, QVBoxLayout, QWidget

from ..services import installs
from ..services.tasks import Job
from . import dialogs, widgets

BACKEND_LABELS = {
    "hip": ("ROCm", "accent"),
    "vulkan": ("Vulkan", "neutral"),
    "cuda": ("CUDA", "accent"),
    "metal": ("Metal", "accent"),
    "cpu": ("CPU", "neutral"),
}


class InstallsPage(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.cfg = win.cfg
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
        self.body_layout.addWidget(
            widgets.page_header(
                "版本",
                f"共 {len(self.cfg.installs)} 个可运行版本 · 每个版本是一套独立的 bin + 动态库",
                [widgets.button("导入目录", on_click=self._import)],
            )
        )
        if not self.cfg.installs:
            self.body_layout.addWidget(
                widgets.empty_state(
                    "还没有版本",
                    "去「仓库」页编译一个，或者导入现成的 llama.cpp 二进制目录。",
                    widgets.button("导入目录", "primary", self._import),
                )
            )
            return
        default_id = self.cfg.settings.get("default_install")
        for install in self.cfg.installs:
            self.body_layout.addWidget(self._card(install, install.get("id") == default_id))

    def _card(self, install: dict, is_default: bool) -> QWidget:
        card = widgets.card(spacing=10)
        layout = card.layout()
        valid = installs.valid(install)

        head = QHBoxLayout()
        head.setSpacing(8)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        titles.addWidget(widgets.card_title(install.get("name", "未命名")))
        if install.get("version_line"):
            titles.addWidget(widgets.dim(install["version_line"]))
        head.addLayout(titles, 1)
        if is_default:
            head.addWidget(widgets.pill("默认", "accent"), 0, Qt.AlignmentFlag.AlignVCenter)
        text, kind = BACKEND_LABELS.get(
            install.get("backend", "cpu"), (install.get("backend", ""), "neutral")
        )
        head.addWidget(widgets.pill(text, kind), 0, Qt.AlignmentFlag.AlignVCenter)
        if install.get("kind") == "imported":
            head.addWidget(widgets.pill("导入"), 0, Qt.AlignmentFlag.AlignVCenter)
        if not valid:
            head.addWidget(widgets.pill("文件缺失", "err"), 0, Qt.AlignmentFlag.AlignVCenter)
        if not is_default:
            head.addWidget(widgets.button("设为默认", "flat", lambda: self._set_default(install)))
        head.addWidget(widgets.button("打开目录", "flat", lambda: self._open_folder(install.get("path", ""))))
        head.addWidget(widgets.button("删除", "flat", lambda: self._remove(install)))
        layout.addLayout(head)

        layout.addWidget(widgets.dim(install.get("path", ""), selectable=True))

        for device in install.get("devices") or []:
            row = QHBoxLayout()
            row.setSpacing(8)
            row.addWidget(widgets.pill(device.get("id", ""), "ok"))
            row.addWidget(widgets.dim(device.get("name", "")), 1)
            layout.addLayout(row)

        toolchain = install.get("toolchain") or {}
        parts = []
        for key, value in toolchain.items():
            if not value:
                continue
            value_text = str(value)
            if value_text.lower().startswith(key.lower()):
                value_text = value_text[len(key) :].lstrip(" :")
            parts.append(f"{key} {value_text}")
        if parts:
            layout.addWidget(widgets.dim(" · ".join(parts)))
        return card

    def _set_default(self, install: dict) -> None:
        installs.set_default(self.cfg, install["id"])
        self.refresh()
        self.win.toast(f"默认版本：{install.get('name')}")

    def _open_folder(self, path: str) -> None:
        if path:
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def _remove(self, install: dict) -> None:
        body = (
            "已安装的版本目录会被移到 .trash。"
            if install.get("managed")
            else "这是导入的目录，只会从面板移除，不会删除文件。"
        )
        if not dialogs.confirm(
            self.win,
            f"删除版本「{install.get('name')}」",
            body,
            accept_label="删除",
            destructive=True,
        ):
            return
        installs.remove(self.cfg, install)
        self.refresh()
        self.win.pages["presets"].refresh()
        self.win.toast("版本已移除")

    def _import(self) -> None:
        path = dialogs.pick_folder(self.win, "选择包含 llama-server / llama-cli 的目录")
        if not path:
            return
        job = Job("import", f"导入版本 · {Path(path).name}")

        def work(j: Job) -> None:
            j.add_line(f"探测 {path} …")
            install = installs.import_directory(self.cfg, path)
            j.add_line(f"版本：{install.get('version_line', '')}")
            for device in install.get("devices", []):
                j.add_line(f"设备：{device['id']}  {device['name']}")
            j.result["install_id"] = install["id"]

        self.win.tasks.submit(job, work)
