"""主窗口。"""

from __future__ import annotations

import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gio, GLib, Gtk, Pango  # noqa: E402

from .. import __repo_url__, __version__  # noqa: E402
from ..services import config, detect, runtime  # noqa: E402
from ..services import installs as installs_service  # noqa: E402
from ..services import models as models_service  # noqa: E402
from ..services import presets as presets_service  # noqa: E402
from ..services.tasks import Job, TaskCenter  # noqa: E402
from . import dialogs  # noqa: E402
from .installs import InstallsPage  # noqa: E402
from .models import ModelsPage  # noqa: E402
from .presets import PresetsPage  # noqa: E402
from .repos import ReposPage  # noqa: E402
from .run import RunPage  # noqa: E402


class MainWindow(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="llama.cpp 面板")
        self.cfg = app.cfg
        self.info = app.info
        self.server: runtime.Server | None = None
        self.server_preset: dict | None = None
        self._banner_job = None
        self._destroyed = False

        self.set_default_size(1220, 800)
        self.set_size_request(1000, 660)

        self.tasks = TaskCenter()
        self.tasks.on_change = lambda: GLib.idle_add(self._sync_tasks)

        self.toast_overlay = Adw.ToastOverlay()
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.toast_overlay.set_child(root)
        self.set_content(self.toast_overlay)

        self.header = Adw.HeaderBar()
        self.title_widget = Adw.WindowTitle(title="llama.cpp 面板", subtitle=self._subtitle())
        self.header.set_title_widget(self.title_widget)
        menu = Gio.Menu()
        menu.append("重新检测硬件", "win.redetect")
        menu.append("打开配置目录", "win.opendir")
        menu.append("关于", "win.about")
        menu_button = Gtk.MenuButton(icon_name="open-menu-symbolic", tooltip_text="菜单")
        menu_button.set_menu_model(menu)
        self.header.pack_end(menu_button)
        root.append(self.header)

        body = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        body.set_vexpand(True)
        self.stack = Gtk.Stack()
        self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.stack.set_transition_duration(120)
        self.stack.set_hexpand(True)
        self.sidebar = Gtk.StackSidebar(stack=self.stack)
        self.sidebar.set_size_request(200, -1)
        body.append(self.sidebar)
        body.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))
        body.append(self.stack)
        root.append(body)

        self.pages: dict[str, Gtk.Widget] = {}
        for key, title, factory in (
            ("installs", "版本", InstallsPage),
            ("repos", "仓库", ReposPage),
            ("models", "模型", ModelsPage),
            ("presets", "预设", PresetsPage),
            ("run", "运行", RunPage),
        ):
            page = factory(self)
            self.pages[key] = page
            self.stack.add_titled(page, key, title)

        self.banner = Gtk.Revealer()
        self.banner.set_transition_type(Gtk.RevealerTransitionType.SLIDE_UP)
        banner_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        banner_box.set_margin_top(8)
        banner_box.set_margin_bottom(8)
        banner_box.set_margin_start(14)
        banner_box.set_margin_end(14)
        self.banner_spinner = Gtk.Spinner()
        banner_box.append(self.banner_spinner)
        self.banner_label = Gtk.Label(xalign=0.0, hexpand=True)
        self.banner_label.set_ellipsize(Pango.EllipsizeMode.END)
        banner_box.append(self.banner_label)
        self.banner_progress = Gtk.ProgressBar()
        self.banner_progress.set_size_request(220, -1)
        self.banner_progress.set_valign(Gtk.Align.CENTER)
        banner_box.append(self.banner_progress)
        self.banner_log = Gtk.Button(label="日志")
        self.banner_log.add_css_class("flat")
        self.banner_log.connect("clicked", lambda *_: self._show_task_log())
        banner_box.append(self.banner_log)
        self.banner_cancel = Gtk.Button(label="取消")
        self.banner_cancel.add_css_class("flat")
        self.banner_cancel.connect("clicked", lambda *_: self.tasks.cancel())
        banner_box.append(self.banner_cancel)
        self.banner.set_child(banner_box)
        root.append(self.banner)

        self._install_actions()
        self.connect("close-request", self._on_close)
        self.connect("destroy", lambda *_: setattr(self, "_destroyed", True))
        GLib.timeout_add(300, self._task_tick)

        last_preset = self.cfg.settings.get("last_preset")
        if last_preset and self.cfg.get("presets", last_preset):
            self.pages["presets"].current_id = last_preset
            self.pages["presets"].refresh()
        if any(source.get("enabled", True) for source in self.cfg.sources) and models_service.index_stale():
            GLib.timeout_add(700, self._auto_rescan_models)

    # -- 模型索引自动升级 ---------------------------------------------
    def _auto_rescan_models(self) -> bool:
        job = Job("scan", "刷新模型索引")

        def work(j: Job) -> None:
            j.add_line("模型索引格式已更新，重新扫描以识别 MTP / DFlash 支持…")
            found = models_service.scan_all(self.cfg)
            j.add_line(f"找到 {len(found)} 个模型")
            GLib.idle_add(self._after_auto_scan)

        self.tasks.submit(job, work)
        return False

    def _after_auto_scan(self) -> bool:
        self.pages["models"].refresh()
        self.pages["presets"].refresh_models()
        self.toast("模型索引已刷新，可在预设页配置投机解码")
        return False

    # -- 基础 ---------------------------------------------------------
    def _subtitle(self) -> str:
        info = self.info or {}
        parts = []
        gpu = next((g for g in info.get("gpus", []) if g.get("arch")), None)
        if gpu:
            parts.append(gpu["arch"])
        rocm = (info.get("rocm") or {}).get("version")
        if rocm:
            parts.append(f"ROCm {rocm}")
        if (info.get("vulkan") or {}).get("available"):
            parts.append("Vulkan")
        return " · ".join(parts) or "未检测到加速设备"

    def toast(self, text: str) -> None:
        self.toast_overlay.add_toast(Adw.Toast(title=text))

    def refresh_all(self) -> None:
        for page in self.pages.values():
            refresh = getattr(page, "refresh", None)
            if refresh:
                refresh()

    def _install_actions(self) -> None:
        for name, callback in (
            ("redetect", self._redetect),
            ("opendir", self._open_config),
            ("about", self._about),
        ):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", lambda *_args, cb=callback: cb())
            self.add_action(action)

    # -- 菜单 ---------------------------------------------------------
    def _redetect(self) -> None:
        self.info = detect.detect(force=True)
        self.title_widget.set_subtitle(self._subtitle())
        self.toast("已重新检测：" + self._subtitle())

    def _open_config(self) -> None:
        path = config.config_dir()
        path.mkdir(parents=True, exist_ok=True)
        try:
            Gio.AppInfo.launch_default_for_uri(path.as_uri(), None)
        except Exception as exc:  # noqa: BLE001
            self.toast(f"打不开配置目录：{exc}")

    def _about(self) -> None:
        dialog = Gtk.AboutDialog(transient_for=self, modal=True)
        dialog.set_program_name("llama.cpp 面板")
        dialog.set_version(__version__)
        dialog.set_comments(
            "管理 llama.cpp 的仓库、构建、模型与运行参数。\n"
            "编译产物与配置都保存在当前用户目录下。\n"
            "本项目与 ggml-org/llama.cpp 无隶属关系。"
        )
        dialog.set_website(__repo_url__)
        dialog.set_license_type(Gtk.License.MIT_X11)
        dialog.set_authors(["llama-panel contributors"])
        dialog.present()

    # -- 任务条 -------------------------------------------------------
    def _task_tick(self) -> bool:
        if self._destroyed:
            return False
        self._sync_tasks()
        return True

    def _sync_tasks(self) -> None:
        if self._destroyed:
            return
        job = self.tasks.current
        if job is None and self.tasks.history:
            last = self.tasks.history[-1]
            if time.time() - last.ended_at < 8:
                job = last
        if job is None:
            if self.banner.get_reveal_child():
                self.banner.set_reveal_child(False)
            return

        self._banner_job = job
        if not self.banner.get_reveal_child():
            self.banner.set_reveal_child(True)

        running = job.status == "running"
        if running:
            self.banner_spinner.start()
        else:
            self.banner_spinner.stop()

        text = job.title
        if running and job.progress >= 0:
            text = f"{job.title} · {job.progress * 100:.0f}%"
        elif job.status == "ok":
            text = f"完成 · {job.title}"
        elif job.status == "failed":
            text = f"失败 · {job.title}"
            if job.error:
                text += f"（{job.error.splitlines()[0]}）"
        elif job.status == "cancelled":
            text = f"已取消 · {job.title}"
        self.banner_label.set_text(text)

        if job.progress >= 0:
            self.banner_progress.set_fraction(min(1.0, max(0.0, job.progress)))
        else:
            self.banner_progress.pulse()
        self.banner_cancel.set_visible(running)

    def _show_task_log(self) -> None:
        job = self._banner_job
        if not job:
            return
        dialogs.log_dialog(self, f"任务日志 · {job.title}", list(job.log))

    # -- 服务 ---------------------------------------------------------
    def start_server(self, preset: dict) -> None:
        install = self.cfg.get("installs", preset.get("install_id"))
        problems = presets_service.validate(preset, install)
        if problems:
            dialogs.alert(self, "还不能启动", "\n".join(problems), "warning")
            return
        if self.server and self.server.alive:
            if self.server.state == "stopping":
                dialogs.alert(self, "服务正在停止", "等它完全退出（一两秒）后再启动。", "info")
            else:
                dialogs.alert(self, "已有服务在运行", "先停止当前服务，再启动新的。", "warning")
            return

        params = preset.setdefault("params", {})
        port = int(params.get("port", 9931))
        if not runtime.is_port_free(port):
            new_port = runtime.next_free_port(port)

            def switch() -> None:
                params["port"] = new_port
                self.cfg.save()
                self.start_server(preset)

            dialogs.confirm(
                self,
                f"端口 {port} 被占用",
                f"改用一个空闲端口 {new_port} 启动？",
                switch,
                accept_label=f"改用 {new_port}",
            )
            return

        binary = installs_service.bin_path(install, preset.get("mode", "server"))
        if binary is None:
            dialogs.alert(self, "找不到可执行文件", install.get("path", ""), "error")
            return

        argv = [str(binary), *presets_service.build_argv(preset, install)]
        env = presets_service.env_for(preset, install)
        log_name = f"{config.slugify(preset.get('name', 'server'))}-{time.strftime('%Y%m%d-%H%M%S')}.log"
        log_path = config.logs_dir() / log_name
        server = runtime.Server(
            argv=argv,
            cwd=str(binary.parent),
            env=env,
            port=port,
            host=str(params.get("host", "127.0.0.1")),
            log_path=str(log_path),
            on_line=lambda line: GLib.idle_add(self.pages["run"].append_log, line),
            on_state=lambda state: GLib.idle_add(self._server_state, state),
            api_key=str(params.get("api_key", "") or ""),
        )
        self.server = server
        self.server_preset = preset
        self.pages["run"].reset_log()
        self.pages["run"].refresh()
        if not server.start():
            self.toast("启动失败，查看运行页日志")
            return
        self.cfg.settings["last_preset"] = preset.get("id")
        self.cfg.save()
        self.stack.set_visible_child_name("run")
        self.toast("正在启动服务…")

    def on_server_stopped(self) -> None:
        self.pages["run"].refresh()
        self.toast("服务已停止")

    def _server_state(self, server: runtime.Server) -> None:
        if self.server is not server:
            return
        self.pages["run"].refresh()
        if server.state == "ready":
            self.toast(f"服务已就绪：{server.url}")
        elif server.state == "error":
            self.toast("服务启动失败，查看「运行」页日志")

    def _on_close(self, *_args) -> bool:
        if self.server and self.server.alive:
            self.server.stop(grace=4.0)
        return False
