"""Main window for the Qt UI."""

from __future__ import annotations

import queue
import time

from PySide6.QtCore import QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..services import config, detect, runtime, toolchain
from ..services import installs as installs_service
from ..services import models as models_service
from ..services import presets as presets_service
from ..services.tasks import Job, TaskCenter
from . import dialogs, widgets
from .environment import EnvironmentPage
from .installs import InstallsPage
from .models import ModelsPage
from .presets import PresetsPage
from .repos import ReposPage
from .run import RunPage

PAGE_ORDER = ["installs", "repos", "environment", "models", "presets", "run"]
PAGE_TITLES = {
    "installs": "版本",
    "repos": "仓库",
    "environment": "环境",
    "models": "模型",
    "presets": "预设",
    "run": "运行",
}


class MainWindow(QMainWindow):
    def __init__(self, app, cfg: config.Config, info: dict):
        super().__init__()
        self.app = app
        self.cfg = cfg
        self.info = info
        self.server: runtime.Server | None = None
        self.server_preset: dict | None = None
        self.tasks = TaskCenter()
        self._run_events: queue.Queue = queue.Queue()
        self._last_server_state: str | None = None
        self._seen_jobs: set[int] = set()
        self._banner_job = None
        self._toast_token = 0

        self.setWindowTitle("llama.cpp 面板")
        self.resize(1220, 800)
        self.setMinimumSize(1000, 660)

        central = QWidget()
        central.setObjectName("mainRoot")
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self.setCentralWidget(central)

        # header bar
        header = QWidget()
        header.setObjectName("headerBar")
        head_layout = QHBoxLayout(header)
        head_layout.setContentsMargins(14, 8, 10, 8)
        head_layout.setSpacing(8)
        title_box = QVBoxLayout()
        title_box.setSpacing(0)
        title = QLabel("llama.cpp 面板")
        title.setObjectName("headerTitle")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.subtitle_label = widgets.dim(self._subtitle())
        self.subtitle_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title_box.addWidget(title)
        title_box.addWidget(self.subtitle_label)
        head_layout.addStretch(1)
        head_layout.addLayout(title_box)
        head_layout.addStretch(1)
        menu = QMenu(self)
        action_env = menu.addAction("环境检查")
        action_env.triggered.connect(lambda: self.show_page("environment"))
        action_redetect = menu.addAction("重新检测硬件与工具链")
        action_redetect.triggered.connect(self.redetect)
        action_config = menu.addAction("打开配置目录")
        action_config.triggered.connect(self._open_config)
        menu.addSeparator()
        action_about = menu.addAction("关于")
        action_about.triggered.connect(lambda: dialogs.about_dialog(self))
        menu_button = widgets.button("≡", "menu", tooltip="菜单")
        menu_button.setMenu(menu)
        head_layout.addWidget(menu_button)
        root.addWidget(header)

        # body: sidebar + pages
        body = QWidget()
        body_layout = QHBoxLayout(body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(0)
        self.sidebar = QListWidget()
        self.sidebar.setObjectName("sidebar")
        self.sidebar.setFixedWidth(200)
        self.stack = QStackedWidget()
        item_height = max(36, self.sidebar.fontMetrics().height() + 20)
        for key in PAGE_ORDER:
            self.sidebar.addItem(PAGE_TITLES[key])
            item = self.sidebar.item(self.sidebar.count() - 1)
            item.setSizeHint(QSize(180, item_height))
        body_layout.addWidget(self.sidebar)
        self.vline = QWidget()
        self.vline.setObjectName("vline")
        body_layout.addWidget(self.vline)
        body_layout.addWidget(self.stack, 1)
        root.addWidget(body, 1)

        # pages (must be created after server attributes exist)
        self.pages: dict[str, QWidget] = {}
        factories = {
            "installs": InstallsPage,
            "repos": ReposPage,
            "environment": EnvironmentPage,
            "models": ModelsPage,
            "presets": PresetsPage,
            "run": RunPage,
        }
        for key in PAGE_ORDER:
            page = factories[key](self)
            self.pages[key] = page
            self.stack.addWidget(page)
        self.sidebar.currentRowChanged.connect(self.stack.setCurrentIndex)

        # task banner
        self.banner = QWidget()
        self.banner.setObjectName("banner")
        banner_layout = QHBoxLayout(self.banner)
        banner_layout.setContentsMargins(14, 8, 14, 8)
        banner_layout.setSpacing(10)
        self.banner_label = QLabel("")
        self.banner_label.setSizePolicy(
            self.banner_label.sizePolicy().horizontalPolicy().Expanding,
            self.banner_label.sizePolicy().verticalPolicy(),
        )
        banner_layout.addWidget(self.banner_label, 1)
        self.banner_progress = QProgressBar()
        self.banner_progress.setFixedWidth(220)
        self.banner_progress.setFixedHeight(8)
        self.banner_progress.setTextVisible(False)
        banner_layout.addWidget(self.banner_progress, 0, Qt.AlignmentFlag.AlignVCenter)
        self.banner_log = widgets.button("日志", "flat", self._show_task_log)
        banner_layout.addWidget(self.banner_log)
        self.banner_cancel = widgets.button("取消", "flat", self.tasks.cancel)
        banner_layout.addWidget(self.banner_cancel)
        self.banner.setVisible(False)
        root.addWidget(self.banner)

        # floating toast
        self.toast_label = QLabel("", self)
        self.toast_label.setObjectName("toast")
        self.toast_label.setVisible(False)
        self.toast_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        last_preset = self.cfg.settings.get("last_preset")
        if last_preset and self.cfg.get("presets", last_preset):
            presets_page = self.pages["presets"]
            presets_page.current_id = last_preset
            presets_page.refresh()

        self._timer = QTimer(self)
        self._timer.setInterval(150)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

        if any(source.get("enabled", True) for source in self.cfg.sources) and models_service.index_stale():
            QTimer.singleShot(700, self._auto_rescan_models)

    # -- basics -------------------------------------------------------------
    def _subtitle(self) -> str:
        info = self.info or {}
        parts = []
        gpu = next((g for g in info.get("gpus", []) if g.get("arch")), None)
        if gpu:
            parts.append(gpu["arch"])
        rocm = info.get("rocm") or {}
        if rocm.get("installed") and rocm.get("version"):
            parts.append(f"ROCm {rocm['version']}")
        if (info.get("vulkan") or {}).get("available"):
            parts.append("Vulkan")
        if info.get("platform") == "darwin" and info.get("gpus"):
            parts.append("Metal")
        return " · ".join(parts) or "未检测到加速设备"

    def toast(self, text: str) -> None:
        self._toast_token += 1
        token = self._toast_token
        self.toast_label.setText(text)
        self.toast_label.adjustSize()
        self._center_toast()
        self.toast_label.setVisible(True)
        self.toast_label.raise_()
        QTimer.singleShot(3000, lambda: self._hide_toast(token))

    def _hide_toast(self, token: int) -> None:
        if token == self._toast_token:
            self.toast_label.setVisible(False)

    def _center_toast(self) -> None:
        x = max(10, (self.width() - self.toast_label.width()) // 2)
        y = max(10, self.height() - self.toast_label.height() - 56)
        self.toast_label.move(x, y)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self.toast_label.isVisible():
            self._center_toast()

    def show_page(self, name: str) -> None:
        if name in PAGE_ORDER:
            self.sidebar.setCurrentRow(PAGE_ORDER.index(name))

    def refresh_pages(self) -> None:
        for page in self.pages.values():
            page.refresh()

    # -- menu actions -------------------------------------------------------
    def redetect(self) -> None:
        self.info = detect.detect(force=True)
        self.subtitle_label.setText(self._subtitle())
        self.refresh_pages()
        self.toast("已重新检测：" + self._subtitle())

    def _redetect(self) -> None:
        self.redetect()

    def refresh_toolchain_info(self) -> dict:
        """Cheap re-probe of tools/CUDA/Vulkan (picks up tools installed outside the panel)."""
        self.info = detect.refresh_tools(self.info)
        self.subtitle_label.setText(self._subtitle())
        return self.info

    def environment_check_on_startup(self) -> None:
        entries = toolchain.status(self.info)
        missing_base = [entry for entry in entries if entry["required"] and not entry["ok"]]
        optional_missing = [
            entry for entry in entries if not entry["required"] and entry["applicable"] and not entry["ok"]
        ]
        if not missing_base:
            if not optional_missing:
                return
            if self.cfg.settings.get("env_check_optional_prompt") is False:
                return
        lines: list[str] = []
        if missing_base:
            lines.append("以下基础编译工具缺失或不可用：")
            lines.extend(self._describe_env_entry(entry) for entry in missing_base)
        if optional_missing:
            if lines:
                lines.append("")
            lines.append("检测到 GPU，但以下 GPU 后端工具尚未安装或不可用（可选）：")
            lines.extend(self._describe_env_entry(entry) for entry in optional_missing)
        lines.append("")
        lines.append("可以在「环境」页查看详情并一键安装或清理后完整重装，完成后即可编译 llama.cpp。")
        box = QMessageBox(self)
        box.setWindowTitle("环境检查")
        box.setText("检测到编译环境不完整" if missing_base else "检测到 GPU 后端工具尚未安装")
        box.setInformativeText("\n".join(lines))
        box.setIcon(QMessageBox.Icon.Warning)
        silent_check = None
        if not missing_base:
            silent_check = QCheckBox("以后启动时不再提示（仍可在「环境」页查看）")
            box.setCheckBox(silent_check)
        open_button = box.addButton("打开环境页", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("稍后", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if silent_check is not None and silent_check.isChecked():
            self.cfg.settings["env_check_optional_prompt"] = False
            self.cfg.save()
        if box.clickedButton() is open_button:
            self.show_page("environment")

    @staticmethod
    def _describe_env_entry(entry: dict) -> str:
        if entry.get("state") == toolchain.STATE_BROKEN:
            reason = (
                entry.get("missing_detail") or "；".join(entry.get("problems") or []) or "可用性检测未通过"
            )
            text = f"• {entry['label']}（已发现但不完整/不可用：{reason}）"
        else:
            text = f"• {entry['label']}（未安装）"
        if entry.get("recommendation"):
            text += f"\n   适配建议：{entry['recommendation']}"
        return text

    def _labels_for(self, component_ids: list[str]) -> list[str]:
        entries = {entry["id"]: entry for entry in toolchain.status(self.info)}
        return [entries.get(component_id, {}).get("label", component_id) for component_id in component_ids]

    def install_tools(self, component_ids: list[str]) -> Job:
        labels = self._labels_for(component_ids)
        job = Job("toolchain", "安装 · " + "、".join(labels))

        def work(j: Job) -> None:
            info = detect.detect(force=True)
            info = toolchain.install_and_verify(j, component_ids, info)
            j.result["info"] = info
            j.result["installed_labels"] = labels

        self.tasks.submit(job, work)
        self.toast("已加入安装队列")
        return job

    def reinstall_tools(self, component_ids: list[str]) -> Job:
        """Clean panel-managed remnants of broken components and install them from scratch."""
        labels = self._labels_for(component_ids)
        job = Job("toolchain", "清理并重装 · " + "、".join(labels))

        def work(j: Job) -> None:
            info = detect.detect(force=True)
            info = toolchain.install_and_verify(j, component_ids, info)
            j.result["info"] = info
            j.result["installed_labels"] = labels

        self.tasks.submit(job, work)
        self.toast("已加入清理重装队列")
        return job

    def remove_tools(self, component_ids: list[str]) -> Job:
        """Delete panel-managed files of components; they return to the not-installed state."""
        labels = self._labels_for(component_ids)
        job = Job("toolchain", "删除 · " + "、".join(labels))

        def work(j: Job) -> None:
            info = detect.detect(force=True)
            for component_id in component_ids:
                toolchain.cleanup_component(component_id, j, info)
            info = detect.detect(force=True)
            j.result["info"] = info
            j.result["removed_labels"] = labels
            j.add_line("已删除：" + "、".join(labels) + "。该环境已回到「未安装」状态，可重新一键安装。")

        self.tasks.submit(job, work)
        self.toast("已加入删除队列")
        return job

    def _prompt_repair(self, failed: list[dict]) -> None:
        lines = [f"• {item['label']}：{item['detail']}" for item in failed]
        box = QMessageBox(self)
        box.setWindowTitle("环境验证未通过")
        box.setText("安装完成，但环境仍不可用")
        box.setInformativeText(
            "以下组件没有通过可用性检测：\n\n"
            + "\n".join(lines)
            + "\n\n建议清理残余文件后完整重装；若仍失败，可在「环境」页查看检测结果或查看日志。"
        )
        box.setIcon(QMessageBox.Icon.Warning)
        repair_button = box.addButton("清理残余并完整重装", QMessageBox.ButtonRole.AcceptRole)
        env_button = box.addButton("打开环境页", QMessageBox.ButtonRole.ActionRole)
        box.addButton("稍后", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is repair_button:
            self.reinstall_tools([item["id"] for item in failed])
        elif box.clickedButton() is env_button:
            self.show_page("environment")

    def _open_config(self) -> None:
        path = config.config_dir()
        path.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    # -- tasks --------------------------------------------------------------
    def _tick(self) -> None:
        self._drain_run_events()
        self._sync_tasks()
        self.pages["run"].update_uptime()

    def _sync_tasks(self) -> None:
        job = self.tasks.current
        if job is None and self.tasks.history:
            last = self.tasks.history[-1]
            if time.time() - last.ended_at < 8:
                job = last
        if job is None:
            if self.banner.isVisible():
                self.banner.setVisible(False)
        else:
            self._banner_job = job
            if not self.banner.isVisible():
                self.banner.setVisible(True)
            running = job.status == "running" or job.status == "queued"
            text = job.title
            if running and job.progress >= 0:
                text = f"{job.title} · {job.progress * 100:.0f}%"
            elif running and job.started_at:
                elapsed = int(max(0.0, time.time() - job.started_at))
                text = f"{job.title} · 进行中（已等待 {elapsed} 秒）"
            elif job.status == "ok":
                text = f"完成 · {job.title}"
            elif job.status == "failed":
                text = f"失败 · {job.title}"
                if job.error:
                    text += f"（{job.error.splitlines()[0]}）"
            elif job.status == "cancelled":
                text = f"已取消 · {job.title}"
            self.banner_label.setText(text)
            if job.progress >= 0:
                self.banner_progress.setRange(0, 1000)
                self.banner_progress.setValue(int(max(0.0, min(1.0, job.progress)) * 1000))
            else:
                self.banner_progress.setRange(0, 0)
            self.banner_cancel.setVisible(running)
            self.banner_cancel.setEnabled(running)
            self.banner_log.setEnabled(True)

        for finished in list(self.tasks.history):
            job_id = id(finished)
            if job_id in self._seen_jobs:
                continue
            self._seen_jobs.add(job_id)
            self._handle_job_finished(finished)

    def _handle_job_finished(self, job) -> None:
        info = job.result.get("info")
        if isinstance(info, dict):
            self.info = info
            self.subtitle_label.setText(self._subtitle())
        elif job.status == "failed" and job.kind == "toolchain":
            self.info = detect.refresh_tools(self.info)
            self.subtitle_label.setText(self._subtitle())
        if job.status == "ok":
            if job.kind == "toolchain":
                removed = job.result.get("removed_labels")
                labels = "、".join(job.result.get("installed_labels") or [])
                if removed:
                    self.toast(f"已删除：{'、'.join(removed)}（可重新一键安装）")
                else:
                    self.toast(f"工具链已就绪：{labels}" if labels else "工具链安装完成")
            elif job.kind == "clone":
                self.toast("官方 llama.cpp 仓库已下载")
            elif job.kind in ("build", "import") and job.result.get("install_id"):
                install = self.cfg.get("installs", job.result["install_id"])
                prefix = "编译完成" if job.kind == "build" else "已导入"
                self.toast(f"{prefix}：{install['name'] if install else job.title}")
            elif job.kind == "scan":
                self.toast(f"扫描完成，共 {job.result.get('count', 0)} 个模型")
            else:
                self.toast(f"完成 · {job.title}")
        elif job.status == "failed":
            first = job.error.splitlines()[0] if job.error else ""
            self.toast(f"失败 · {job.title}" + (f"（{first}）" if first else ""))
        elif job.status == "cancelled":
            self.toast(f"已取消 · {job.title}")
        self.refresh_pages()
        failed_verify = job.result.get("verify_failed")
        if job.status == "failed" and failed_verify:
            QTimer.singleShot(0, lambda items=list(failed_verify): self._prompt_repair(items))

    def _show_task_log(self) -> None:
        job = self._banner_job
        if job:
            dialogs.log_dialog(self, f"任务日志 · {job.title}", list(job.log), job=job)

    def _auto_rescan_models(self) -> None:
        self.pages["models"]._scan_all()

    # -- server -------------------------------------------------------------
    def start_preset_by_name(self, wanted: str) -> None:
        for preset in self.cfg.presets:
            if preset.get("id") == wanted or preset.get("name") == wanted:
                self.start_server(preset)
                return
        self.toast(f"找不到预设：{wanted}")

    def handle_command(self, command: str) -> None:
        command = (command or "").strip()
        if command.startswith("page:"):
            self.show_page(command.split(":", 1)[1])
        elif command.startswith("start:"):
            self.start_preset_by_name(command.split(":", 1)[1])
        if self.isMinimized():
            self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()

    def _drain_run_events(self) -> None:
        while True:
            try:
                kind, payload = self._run_events.get_nowait()
            except queue.Empty:
                break
            if kind == "line":
                self.pages["run"].append_log(payload)
            elif kind == "state":
                server = payload
                if server is not self.server:
                    continue
                previous = self._last_server_state
                self._last_server_state = server.state
                self.pages["run"].refresh()
                if server.state == "ready":
                    self.toast(f"服务已就绪：{server.url}")
                elif server.state == "error":
                    self.toast("服务启动失败，查看「运行」页日志")
                elif server.state == "stopped" and previous in ("starting", "ready", "stopping"):
                    self.toast("服务已停止")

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

            if dialogs.confirm(
                self,
                f"端口 {port} 被占用",
                f"改用一个空闲端口 {new_port} 启动？",
                accept_label=f"改用 {new_port}",
            ):
                switch()
            return

        binary = installs_service.bin_path(install, preset.get("mode", "server"))
        if binary is None:
            dialogs.alert(self, "找不到可执行文件", install.get("path", ""), "error")
            return

        argv = [str(binary), *presets_service.build_argv(preset, install)]
        env = presets_service.env_for(preset, install)
        log_name = f"{config.slugify(preset.get('name', 'server'))}-{time.strftime('%Y%m%d-%H%M%S')}.log"
        log_path = config.logs_dir() / log_name
        self._last_server_state = None
        server = runtime.Server(
            argv=argv,
            cwd=str(binary.parent),
            env=env,
            port=port,
            host=str(params.get("host", "127.0.0.1")),
            log_path=str(log_path),
            on_line=lambda line: self._run_events.put(("line", line)),
            on_state=lambda state: self._run_events.put(("state", state)),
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
        self.show_page("run")
        self.toast("正在启动服务…")

    # -- shutdown -----------------------------------------------------------
    def closeEvent(self, event) -> None:
        if self.server and self.server.alive:
            self.server.stop(grace=4.0)
        self._timer.stop()
        event.accept()
