"""运行页：当前服务状态与实时日志。"""

from __future__ import annotations

import shlex
import threading
from collections import deque
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402

from ..services import builder  # noqa: E402
from . import widgets  # noqa: E402

STATE_LABELS = {
    "starting": ("启动中", "warn"),
    "ready": ("运行中", "ok"),
    "stopping": ("停止中", "warn"),
    "stopped": ("已停止", "neutral"),
    "error": ("失败", "err"),
}


def _clear(box: Gtk.Box) -> None:
    child = box.get_first_child()
    while child is not None:
        nxt = child.get_next_sibling()
        box.remove(child)
        child = nxt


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


class RunPage(Gtk.Box):
    def __init__(self, win):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.win = win
        self._recent: deque[str] = deque(maxlen=120)
        self.body = widgets.page_box()
        self.body.set_vexpand(True)
        self.append(self.body)

        self.status_card = widgets.card()
        self.body.append(self.status_card)

        log_head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        log_head.append(widgets.label("日志", "heading"))
        log_head.append(widgets.spacer())
        log_head.append(widgets.dim("自动滚动"))
        self.autoscroll = Gtk.Switch(active=True, valign=Gtk.Align.CENTER)
        log_head.append(self.autoscroll)
        log_head.append(widgets.button("清空", css="flat", on_click=self._clear_log))
        self.body.append(log_head)

        self.log_view = Gtk.TextView(editable=False, cursor_visible=False)
        self.log_view.set_monospace(True)
        self.log_view.add_css_class("log-view")
        self.buffer = self.log_view.get_buffer()
        scroller = Gtk.ScrolledWindow()
        scroller.set_child(self.log_view)
        scroller.set_vexpand(True)
        scroller.set_min_content_height(320)
        self.body.append(scroller)

        GLib.timeout_add_seconds(1, self._tick)
        self.refresh()

    # -- 状态卡 -------------------------------------------------------
    def refresh(self) -> None:
        _clear(self.status_card)
        self.uptime_label = None
        server = self.win.server
        if server is None:
            self._empty_card()
            return
        if server.state in ("stopped", "error") and not server.alive:
            self._inactive_card(server)
            return
        if server.state == "error":
            # 进程仍在但健康检查超时等情况：按“失败”展示，同时允许停止
            self._inactive_card(server)
            return
        self._active_card(server)

    def _empty_card(self) -> None:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.append(widgets.label("没有运行中的服务", "title-3"))
        box.append(widgets.dim("去「预设」页选择一个预设，点「启动」。日志会实时显示在下面。"))
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        row.append(
            widgets.button(
                "选择预设",
                icon="document-edit-symbolic",
                on_click=lambda: self.win.stack.set_visible_child_name("presets"),
            )
        )
        if self.win.server_preset:
            row.append(
                widgets.button(
                    "重新启动上次的服务",
                    icon="media-playback-start-symbolic",
                    css="suggested-action",
                    on_click=self._restart,
                )
            )
        box.append(row)
        self.status_card.append(box)

    def _inactive_card(self, server) -> None:
        preset = self.win.server_preset or {}
        failed = server.state == "error"
        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        head.append(widgets.label(preset.get("name", "服务"), "title-3"))
        head.append(widgets.pill("启动失败" if failed else "已停止", "err" if failed else "neutral"))
        head.append(widgets.spacer())
        if server.alive:
            head.append(
                widgets.button(
                    "停止",
                    icon="media-playback-stop-symbolic",
                    css="destructive-action",
                    on_click=self._stop,
                )
            )
        elif preset:
            head.append(
                widgets.button(
                    "重新启动",
                    icon="media-playback-start-symbolic",
                    css="suggested-action",
                    on_click=self._restart,
                )
            )
        head.append(
            widgets.button(
                icon="edit-copy-symbolic",
                css="flat",
                tooltip="复制完整命令",
                on_click=self._copy,
            )
        )
        self.status_card.append(head)

        info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        model = preset.get("model", "")
        if model:
            info.append(widgets.dim(f"模型：{Path(model).name}"))
        address = server.url or f"http://127.0.0.1:{server.port}"
        info.append(widgets.dim(f"上次地址：{address} · 运行时长：{_duration(server.uptime)}"))
        info.append(widgets.dim(f"日志：{server.log_path}"))
        if failed and server.detail:
            info.append(widgets.label(server.detail, "error", wrap=True))
        if failed:
            for hint in builder.diagnose(list(self._recent)):
                info.append(widgets.label("提示：" + hint, "warning", wrap=True))
        self.status_card.append(info)

    def _active_card(self, server) -> None:
        preset = self.win.server_preset or {}
        params = preset.get("params") or {}
        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        head.append(widgets.label(preset.get("name", "服务"), "title-3"))
        text, kind = STATE_LABELS.get(server.state, (server.state, "neutral"))
        head.append(widgets.pill(text, kind))
        head.append(widgets.spacer())
        if server.state in ("starting", "ready"):
            head.append(
                widgets.button(
                    "停止",
                    icon="media-playback-stop-symbolic",
                    css="destructive-action",
                    on_click=self._stop,
                )
            )
        else:
            stopping = widgets.button("正在停止…", icon="media-playback-stop-symbolic")
            stopping.set_sensitive(False)
            head.append(stopping)
        if server.state == "ready" and server.url:
            head.append(
                widgets.button(
                    "打开 Web UI",
                    icon="web-browser-symbolic",
                    css="suggested-action",
                    on_click=self._open,
                )
            )
        head.append(
            widgets.button(
                icon="edit-copy-symbolic",
                css="flat",
                tooltip="复制完整命令",
                on_click=self._copy,
            )
        )
        self.status_card.append(head)

        info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        model = preset.get("model", "")
        if model:
            info.append(widgets.dim(f"模型：{Path(model).name}"))
        address = server.url or f"http://{params.get('host', '127.0.0.1')}:{server.port}"
        info.append(widgets.dim(f"地址：{address}"))
        pid = server.proc.pid if server.proc else "-"
        info.append(widgets.dim(f"PID：{pid} · 日志：{server.log_path}"))
        self.uptime_label = widgets.dim("运行时长：-")
        info.append(self.uptime_label)
        self.status_card.append(info)
        self._update_uptime()

    def _update_uptime(self) -> None:
        server = self.win.server
        label = getattr(self, "uptime_label", None)
        if server is None or label is None or not server.active:
            return
        label.set_text("运行时长：" + _duration(server.uptime))

    def _tick(self) -> bool:
        if self.get_root() is None:
            return False
        self._update_uptime()
        return True

    # -- 日志 ---------------------------------------------------------
    def append_log(self, text: str) -> None:
        if not text.strip():
            return
        self._recent.append(text)
        self.buffer.insert(self.buffer.get_end_iter(), text + "\n")
        limit = int(self.win.cfg.settings.get("log_lines", 5000))
        lines = self.buffer.get_line_count()
        if lines > limit + 200:
            start = self.buffer.get_start_iter()
            end = start.copy()
            end.forward_lines(lines - limit)
            self.buffer.delete(start, end)
        if self.autoscroll.get_active():
            self.buffer.place_cursor(self.buffer.get_end_iter())
            self.log_view.scroll_mark_onscreen(self.buffer.get_insert())

    def _clear_log(self) -> None:
        self.buffer.set_text("")

    def reset_log(self) -> None:
        """每次启动新服务时清空日志，避免上一次运行的输出混进来。"""
        self._recent.clear()
        self.buffer.set_text("")

    # -- 操作 ---------------------------------------------------------
    def _restart(self) -> None:
        preset = self.win.server_preset
        if preset:
            self.win.start_server(preset)

    def _stop(self) -> None:
        server = self.win.server
        if not server or server.state == "stopping" or not server.alive:
            # 进程已经退出或正在停止：只刷新界面，不再起线程
            self.refresh()
            return
        self.win.toast("正在停止服务…")
        threading.Thread(target=self._stop_worker, args=(server,), daemon=True).start()

    def _stop_worker(self, server) -> None:
        server.stop()
        GLib.idle_add(self.win.on_server_stopped)

    def _open(self) -> None:
        server = self.win.server
        if server and server.url:
            try:
                Gio.AppInfo.launch_default_for_uri(server.url, None)
            except Exception as exc:  # noqa: BLE001
                self.win.toast(f"打不开浏览器：{exc}")

    def _copy(self) -> None:
        server = self.win.server
        if not server:
            return
        text = shlex.join(server.argv)
        display = Gdk.Display.get_default()
        if display:
            display.get_clipboard().set(text)
            self.win.toast("命令已复制")
