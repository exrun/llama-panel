"""Run page: llama-server status card and live log."""

from __future__ import annotations

import shlex
import threading
from collections import deque
from pathlib import Path

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QPlainTextEdit, QVBoxLayout, QWidget

from ..services import builder
from . import widgets

STATE_LABELS = {
    "starting": ("启动中", "warn"),
    "ready": ("运行中", "ok"),
    "stopping": ("停止中", "warn"),
    "stopped": ("已停止", "neutral"),
    "error": ("失败", "err"),
}


def _duration(total: float) -> str:
    total = int(total)
    hours, rest = divmod(total, 3600)
    minutes, seconds = divmod(rest, 60)
    parts = []
    if hours:
        parts.append(f"{hours} 小时")
    if minutes:
        parts.append(f"{minutes} 分")
    parts.append(f"{seconds} 秒")
    return " ".join(parts)


class RunPage(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self._recent: deque[str] = deque(maxlen=120)
        self.uptime_label = None
        self.setObjectName("pageRoot")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(10)

        self.status_card = widgets.card()
        layout.addWidget(self.status_card)

        log_head = QHBoxLayout()
        log_head.setSpacing(8)
        log_head.addWidget(widgets.heading("日志"))
        log_head.addStretch(1)
        log_head.addWidget(widgets.dim("自动滚动"))
        self.autoscroll = QCheckBox()
        self.autoscroll.setChecked(True)
        log_head.addWidget(self.autoscroll)
        log_head.addWidget(widgets.button("清空", "flat", self._clear_log))
        layout.addLayout(log_head)

        self.log_view = QPlainTextEdit()
        self.log_view.setObjectName("logView")
        self.log_view.setReadOnly(True)
        self.log_view.setFont(widgets.mono_font())
        self.log_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.log_view.setMaximumBlockCount(int(self.win.cfg.settings.get("log_lines", 5000)))
        layout.addWidget(self.log_view, 1)

        self.refresh()

    # -- status card --------------------------------------------------------
    def refresh(self) -> None:
        widgets.clear_layout(self.status_card.layout())
        self.uptime_label = None
        server = self.win.server
        if server is None:
            self._add_empty_card()
            return
        if server.state in ("stopped", "error"):
            self._add_inactive_card(server)
            return
        self._add_active_card(server)

    def _add_to_card(self, layout) -> None:
        self.status_card.layout().addLayout(layout)

    def _add_empty_card(self) -> None:
        layout = QVBoxLayout()
        layout.setSpacing(8)
        layout.addWidget(widgets.label("没有运行中的服务", "cardTitle"))
        layout.addWidget(widgets.dim("去「预设」页选择一个预设，点「启动」。日志会实时显示在下面。"))
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(widgets.button("选择预设", on_click=lambda: self.win.show_page("presets")))
        if self.win.server_preset:
            row.addWidget(widgets.button("重新启动上次的服务", "primary", self._restart))
        row.addStretch(1)
        layout.addLayout(row)
        self._add_to_card(layout)

    def _add_inactive_card(self, server) -> None:
        preset = self.win.server_preset or {}
        failed = server.state == "error"
        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(widgets.label(preset.get("name", "服务"), "cardTitle"))
        head.addWidget(widgets.pill("启动失败" if failed else "已停止", "err" if failed else "neutral"))
        head.addStretch(1)
        if server.alive:
            head.addWidget(widgets.button("停止", "danger", self._stop))
        elif preset:
            head.addWidget(widgets.button("重新启动", "primary", self._restart))
        head.addWidget(widgets.button("复制命令", "flat", self._copy))
        self._add_to_card(head)

        info = QVBoxLayout()
        info.setSpacing(3)
        model = preset.get("model", "")
        if model:
            info.addWidget(widgets.dim(f"模型：{Path(model).name}"))
        address = server.url or f"http://127.0.0.1:{server.port}"
        info.addWidget(widgets.dim(f"上次地址：{address} · 运行时长：{_duration(server.uptime)}"))
        info.addWidget(widgets.dim(f"日志：{server.log_path}"))
        if failed and server.detail:
            info.addWidget(widgets.label(server.detail, "errText", wrap=True))
        if failed:
            for hint in builder.diagnose(list(self._recent)):
                info.addWidget(widgets.label("提示：" + hint, "warnText", wrap=True))
        self._add_to_card(info)

    def _add_active_card(self, server) -> None:
        preset = self.win.server_preset or {}
        params = preset.get("params") or {}
        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(widgets.label(preset.get("name", "服务"), "cardTitle"))
        text, kind = STATE_LABELS.get(server.state, (server.state, "neutral"))
        head.addWidget(widgets.pill(text, kind))
        head.addStretch(1)
        if server.state in ("starting", "ready"):
            head.addWidget(widgets.button("停止", "danger", self._stop))
        else:
            head.addWidget(widgets.button("正在停止…", enabled=False))
        if server.state == "ready" and server.url:
            head.addWidget(widgets.button("打开 Web UI", "primary", self._open))
        head.addWidget(widgets.button("复制命令", "flat", self._copy))
        self._add_to_card(head)

        info = QVBoxLayout()
        info.setSpacing(3)
        model = preset.get("model", "")
        if model:
            info.addWidget(widgets.dim(f"模型：{Path(model).name}"))
        address = server.url or f"http://{params.get('host', '127.0.0.1')}:{server.port}"
        info.addWidget(widgets.dim(f"地址：{address}"))
        pid = server.proc.pid if server.proc else "-"
        info.addWidget(widgets.dim(f"PID：{pid} · 日志：{server.log_path}"))
        self.uptime_label = widgets.dim("运行时长：-")
        info.addWidget(self.uptime_label)
        self._add_to_card(info)
        self.update_uptime()

    def update_uptime(self) -> None:
        server = self.win.server
        label = self.uptime_label
        if server is None or label is None or not server.active:
            return
        label.setText("运行时长：" + _duration(server.uptime))

    # -- log ----------------------------------------------------------------
    def append_log(self, text: str) -> None:
        if not text.strip():
            return
        self._recent.append(text)
        self.log_view.appendPlainText(text)
        if self.autoscroll.isChecked():
            bar = self.log_view.verticalScrollBar()
            bar.setValue(bar.maximum())

    def reset_log(self) -> None:
        self._recent.clear()
        self.log_view.clear()
        self.log_view.setMaximumBlockCount(int(self.win.cfg.settings.get("log_lines", 5000)))

    def _clear_log(self) -> None:
        self.log_view.clear()

    # -- actions ------------------------------------------------------------
    def _restart(self) -> None:
        preset = self.win.server_preset
        if preset:
            self.win.start_server(preset)

    def _stop(self) -> None:
        server = self.win.server
        if not server or server.state == "stopping" or not server.alive:
            self.refresh()
            return
        self.win.toast("正在停止服务…")
        threading.Thread(target=server.stop, daemon=True).start()

    def _open(self) -> None:
        server = self.win.server
        if server and server.url:
            QDesktopServices.openUrl(QUrl(server.url))

    def _copy(self) -> None:
        server = self.win.server
        if not server:
            return
        clipboard = QGuiApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(shlex.join(server.argv))
            self.win.toast("命令已复制")
