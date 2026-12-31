"""Qt dialogs: confirmations, alerts, folder picker, ref chooser, profile editor."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .. import __repo_url__, __version__
from ..services import builder, detect, models
from . import widgets


def alert(parent, heading: str, body: str = "", level: str = "info") -> None:
    box = QMessageBox(parent)
    box.setWindowTitle(heading)
    box.setText(heading)
    box.setInformativeText(body or "")
    icon = {
        "error": QMessageBox.Icon.Critical,
        "warning": QMessageBox.Icon.Warning,
    }.get(level, QMessageBox.Icon.Information)
    box.setIcon(icon)
    box.addButton("关闭", QMessageBox.ButtonRole.AcceptRole)
    box.exec()


def confirm(
    parent,
    heading: str,
    body: str,
    accept_label: str = "确定",
    destructive: bool = False,
) -> bool:
    box = QMessageBox(parent)
    box.setWindowTitle(heading)
    box.setText(heading)
    box.setInformativeText(body or "")
    box.setIcon(QMessageBox.Icon.Warning if destructive else QMessageBox.Icon.Question)
    accept_button = box.addButton(accept_label, QMessageBox.ButtonRole.AcceptRole)
    cancel_button = box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(cancel_button if destructive else accept_button)
    box.exec()
    return box.clickedButton() is accept_button


def pick_folder(parent, title: str) -> str | None:
    path = QFileDialog.getExistingDirectory(parent, title, str(Path.home()))
    return path or None


class LogDialog(QDialog):
    """任务日志查看器：支持复制全部、另存为、打开日志目录。"""

    def __init__(
        self,
        parent,
        title: str,
        lines: list[str] | None = None,
        width: int = 980,
        height: int = 620,
        job=None,
        log_path=None,
    ):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(width, height)
        if isinstance(lines, str):
            self.lines = lines.splitlines()
        else:
            self.lines = list(lines or [])
        path_value = log_path if log_path is not None else getattr(job, "log_path", None)
        self.log_path = Path(path_value) if path_value else None
        if not self.lines and job is not None and hasattr(job, "full_log"):
            try:
                self.lines = job.full_log().splitlines()
            except Exception:  # noqa: BLE001 - 日志读取失败时仍显示空对话框
                self.lines = []
        if not self.lines and self.log_path is not None and self.log_path.is_file():
            try:
                if self.log_path.stat().st_size <= 4 * 1024 * 1024:
                    self.lines = self.log_path.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                self.lines = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        self.view = QPlainTextEdit()
        self.view.setReadOnly(True)
        self.view.setFont(widgets.mono_font())
        self.view.setPlainText("\n".join(self.lines[-4000:]))
        layout.addWidget(self.view, 1)
        self.status_label = widgets.dim("")
        layout.addWidget(self.status_label)
        buttons = [
            widgets.button("复制全部", on_click=self._copy_all),
            widgets.button("另存为", on_click=self._save_as),
        ]
        if self.log_path is not None:
            buttons.append(widgets.button("打开日志目录", on_click=self._open_log_dir))
        row = widgets.hbox_layout(*buttons, None, widgets.button("关闭", on_click=self.accept))
        layout.addLayout(row)

    def _copy_all(self) -> None:
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(self.view.toPlainText())
        self.status_label.setText("已复制全部日志")

    def _save_as(self) -> None:
        default_name = self.log_path.name if self.log_path else "task.log"
        initial = str(self.log_path) if self.log_path else str(Path.home() / default_name)
        path, _selected = QFileDialog.getSaveFileName(
            self,
            "保存日志",
            initial,
            "日志文件 (*.log *.txt);;所有文件 (*)",
        )
        if not path:
            return
        target = Path(path)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(self.view.toPlainText(), encoding="utf-8")
        except OSError as exc:
            self.status_label.setText(f"保存失败：{exc}")
            return
        self.status_label.setText(f"已保存到 {target}")

    def _open_log_dir(self) -> None:
        if self.log_path is None:
            return
        directory = self.log_path.parent
        try:
            directory.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory)))


def log_dialog(
    parent,
    title: str,
    lines: list[str] | None = None,
    width: int = 980,
    height: int = 620,
    job=None,
    log_path=None,
    text: str | None = None,
) -> None:
    if lines is None:
        if isinstance(text, str):
            lines = text.splitlines()
        elif text is not None:
            lines = list(text)
        else:
            lines = []
    dialog = LogDialog(parent, title, lines, width=width, height=height, job=job, log_path=log_path)
    dialog.exec()


class RefDialog(QDialog):
    def __init__(self, parent, tags: list[dict]):
        super().__init__(parent)
        self.setWindowTitle("切换版本")
        self.resize(460, 220)
        self.tags = tags
        self.result_ref = ""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        layout.addWidget(QLabel("最近的 tag（按时间排序）"))
        self.combo = QComboBox()
        options = [f"{tag['name']}  ·  {tag['date']}" for tag in tags] or ["（没有 tag）"]
        self.combo.addItems(options)
        layout.addWidget(self.combo)

        layout.addWidget(QLabel("或者直接填 branch / tag / commit"))
        self.entry = QLineEdit()
        self.entry.setPlaceholderText("例如 b12518 或 9aeaa88")
        layout.addWidget(self.entry)
        layout.addStretch(1)

        buttons = QDialogButtonBox()
        cancel = buttons.addButton("取消", QDialogButtonBox.ButtonRole.RejectRole)
        ok = buttons.addButton("切换", QDialogButtonBox.ButtonRole.AcceptRole)
        cancel.clicked.connect(self.reject)
        ok.clicked.connect(self._accept)
        layout.addWidget(buttons)

    def _accept(self) -> None:
        ref = self.entry.text().strip()
        if not ref and self.tags:
            index = self.combo.currentIndex()
            if 0 <= index < len(self.tags):
                ref = self.tags[index]["name"]
        if not ref:
            return
        self.result_ref = ref
        self.accept()


class ProfileDialog(QDialog):
    """Create or edit a build profile."""

    def __init__(self, parent, repo: dict, profile: dict | None, info: dict):
        super().__init__(parent)
        self.repo = repo
        self.editing = profile is not None
        self.info = info or {}
        self.setWindowTitle("编辑构建配置" if self.editing else "新建构建配置")
        self.resize(620, 600)
        self.result_data: dict | None = None

        self.backends = list(builder.load_backends().keys())
        rocm = self.info.get("rocm") or {}
        arch = detect.amd_arch(self.info) if rocm.get("installed") else ""
        default_backend = "hip" if (rocm.get("installed") and arch) else "cpu"
        if profile is not None:
            base = dict(profile)
        else:
            base = builder.make_profile(repo, default_backend, arch, self.info)
        base.setdefault("backend", default_backend)
        base.setdefault("arch", "")
        base.setdefault("build_dir", "")
        base.setdefault("generator", "")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(8)

        self.name_edit = QLineEdit(base.get("name", ""))
        self.name_edit.textEdited.connect(self._name_edited)
        content_layout.addWidget(widgets.row("名称", "在面板里显示的名字", right=self.name_edit))

        self.backend_combo = QComboBox()
        self.backend_combo.addItems([builder.backend_label(name) for name in self.backends])
        backend = base.get("backend", "cpu")
        self.backend_combo.setCurrentIndex(self.backends.index(backend) if backend in self.backends else 0)
        self.backend_combo.currentIndexChanged.connect(self._backend_changed)
        content_layout.addWidget(widgets.row("后端", "只列出当前系统支持的后端", right=self.backend_combo))

        self.arch_edit = QLineEdit(base.get("arch", ""))
        self.arch_edit.setPlaceholderText("gfx906")
        content_layout.addWidget(widgets.row("gfx 架构", "HIP 构建必填，例如 gfx1100", right=self.arch_edit))
        self.arch_hint = widgets.dim("", wrap=True)
        content_layout.addWidget(self.arch_hint)
        self.arch_edit.textChanged.connect(self._update_arch_hint)
        self.arch_edit.textChanged.connect(self._arch_changed)

        self.dir_edit = QLineEdit(base.get("build_dir", ""))
        self.dir_edit.textEdited.connect(self._dir_edited)
        content_layout.addWidget(
            widgets.row("构建目录", "留空则使用仓库下的 build-panel-*", right=self.dir_edit)
        )

        self.jobs_spin = QSpinBox()
        self.jobs_spin.setRange(1, 128)
        self.jobs_spin.setValue(int(base.get("jobs", 16) or 16))
        content_layout.addWidget(widgets.row("构建并发", "内存不足时降到 4~8", right=self.jobs_spin))

        self.native_check = QCheckBox()
        self.native_check.setChecked(bool(base.get("native", True)))
        content_layout.addWidget(
            widgets.row("为本机 CPU 优化", "GGML_NATIVE=ON，产物不可移植到其它 CPU", right=self.native_check)
        )

        content_layout.addWidget(widgets.dim("额外 CMake 变量（每行 KEY=VALUE）"))
        self.vars_edit = QPlainTextEdit()
        self.vars_edit.setFont(widgets.mono_font())
        self.vars_edit.setPlainText(self._render_vars(base.get("cmake_vars") or {}))
        self.vars_edit.setFixedHeight(110)
        content_layout.addWidget(self.vars_edit)
        if rocm.get("installed"):
            content_layout.addWidget(
                widgets.dim(f"ROCm {rocm.get('version') or '?'} · clang {rocm.get('clang') or '未找到'}")
            )
        content_layout.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(content)
        layout.addWidget(scroll, 1)

        buttons = QDialogButtonBox()
        cancel = buttons.addButton("取消", QDialogButtonBox.ButtonRole.RejectRole)
        ok = buttons.addButton("保存", QDialogButtonBox.ButtonRole.AcceptRole)
        cancel.clicked.connect(self.reject)
        ok.clicked.connect(self._save)
        layout.addWidget(buttons)

        self.base = base
        self._backend = str(base.get("backend") or "cpu")
        self._auto_name = f"{builder.backend_label(self._backend)} {base.get('arch', '')}".strip()
        self._name_is_auto = self.name_edit.text().strip() == self._auto_name
        old_default_generator = builder.default_generator_for_backend(self._backend, self.info)
        current_generator = str(base.get("generator") or "")
        self._generator_is_auto = not current_generator or current_generator == old_default_generator
        if not current_generator:
            self.base["generator"] = old_default_generator
        base_arch = str(base.get("arch") or "") if self._backend == "hip" else ""
        base_dir = str(base.get("build_dir") or "")
        self._dir_is_auto = not base_dir or self._same_dir(
            base_dir, self._default_build_dir(self._backend, base_arch)
        )
        self._backend_changed(self.backend_combo.currentIndex())

    @staticmethod
    def _render_vars(variables: dict) -> str:
        return "\n".join(f"{key}={value}" for key, value in variables.items())

    def _parse_vars(self) -> dict:
        variables = {}
        for line in self.vars_edit.toPlainText().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key, value = key.strip(), value.strip()
            if key:
                variables[key] = value
        return variables

    def _default_build_dir(self, backend: str, arch: str) -> str:
        suffix = f"{backend}-{arch}" if arch else backend
        return str(Path(self.repo["path"]) / f"build-panel-{suffix}")

    @staticmethod
    def _same_dir(left: str, right: str) -> bool:
        def norm(value: str) -> str:
            return str(value or "").strip().strip('"').replace("\\", "/").rstrip("/").lower()

        return norm(left) == norm(right)

    def _current_backend(self) -> str:
        index = self.backend_combo.currentIndex()
        return self.backends[index] if 0 <= index < len(self.backends) else "cpu"

    def _detected_arch(self) -> str:
        try:
            return str(detect.amd_arch(self.info) or "")
        except Exception:  # noqa: BLE001 - 提示信息不应影响对话框
            return ""

    def _name_edited(self, _text: str = "") -> None:
        self._name_is_auto = False

    def _dir_edited(self, _text: str = "") -> None:
        self._dir_is_auto = False

    def _arch_changed(self, text: str) -> None:
        if not hasattr(self, "_dir_is_auto"):
            return
        if self._current_backend() == "hip" and self._dir_is_auto:
            self.dir_edit.setText(self._default_build_dir("hip", text.strip()))
        self._update_arch_hint()

    def _update_arch_hint(self, *_args) -> None:
        if not hasattr(self, "arch_hint"):
            return
        text = ""
        if self._current_backend() == "hip":
            arch = self.arch_edit.text().strip()
            detected = self._detected_arch()
            if arch and detected and arch != detected:
                text = f"提示：当前检测到的 AMD 显卡架构为 {detected}，与填写的 {arch} 不一致"
        self.arch_hint.setText(text)

    def _backend_changed(self, index: int) -> None:
        backend = self.backends[index] if 0 <= index < len(self.backends) else "cpu"
        old_backend = getattr(self, "_backend", backend)
        if backend != old_backend:
            old_arch = self.arch_edit.text().strip() if old_backend == "hip" else ""
            new_arch = self.arch_edit.text().strip() if backend == "hip" else ""
            current_dir = self.dir_edit.text().strip()
            old_default_dir = self._default_build_dir(old_backend, old_arch)
            if not current_dir or self._dir_is_auto or self._same_dir(current_dir, old_default_dir):
                self.dir_edit.setText(self._default_build_dir(backend, new_arch))
                self._dir_is_auto = True

            current_generator = str(self.base.get("generator") or "")
            old_default_generator = builder.default_generator_for_backend(old_backend, self.info)
            hip_leftover = old_backend == "hip" and backend != "hip" and current_generator == "Ninja"
            if (
                self._generator_is_auto
                or hip_leftover
                or not current_generator
                or current_generator == old_default_generator
            ):
                self.base["generator"] = builder.default_generator_for_backend(backend, self.info)
                self._generator_is_auto = True

            if self._name_is_auto:
                new_name = f"{builder.backend_label(backend)} {new_arch}".strip()
                self.name_edit.setText(new_name)
                self._auto_name = new_name
            self._backend = backend
        self.arch_edit.setEnabled(backend == "hip")
        if hasattr(self, "arch_hint"):
            self._update_arch_hint()

    def _save(self) -> None:
        name = self.name_edit.text().strip()
        if not name:
            alert(self, "名称不能为空", "给这个构建配置起个名字。", "warning")
            return
        index = self.backend_combo.currentIndex()
        backend = self.backends[index] if 0 <= index < len(self.backends) else "cpu"
        arch = self.arch_edit.text().strip() if backend == "hip" else ""
        build_dir = self.dir_edit.text().strip() or self._default_build_dir(backend, arch)
        data = dict(self.base)
        data.update(
            {
                "name": name,
                "backend": backend,
                "arch": arch,
                "build_dir": build_dir,
                "generator": str(self.base.get("generator") or ""),
                "jobs": int(self.jobs_spin.value()),
                "native": bool(self.native_check.isChecked()),
                "cmake_vars": self._parse_vars(),
                "repo_id": self.repo["id"],
            }
        )
        self.result_data = data
        self.accept()


def model_details_dialog(parent, model: dict) -> None:
    dialog = QDialog(parent)
    dialog.setWindowTitle(model.get("name", "模型"))
    dialog.resize(680, 520)
    layout = QVBoxLayout(dialog)
    layout.setContentsMargins(16, 16, 16, 16)
    drafts = model.get("drafts") or {}
    role_labels = {
        "model": "主模型",
        "dflash_draft": "DFlash 草稿模型",
        "mtp_draft": "MTP 草稿模型",
    }
    fields = [
        ("路径", model.get("path", "")),
        ("来源", model.get("source_name", "")),
        ("角色", role_labels.get(model.get("role", "model"), model.get("role", ""))),
        ("量化", model.get("quant", "")),
        ("大小", models.pretty_size(int(model.get("size", 0)))),
        ("架构", model.get("arch", "")),
        ("MTP 支持", "是" if model.get("mtp") else "否"),
        ("配套 DFlash 草稿", "\n".join(drafts.get("dflash", [])) or "无"),
        ("配套 MTP 草稿", "\n".join(drafts.get("mtp", [])) or "无"),
        ("训练上下文", str(model.get("n_ctx") or "")),
        ("层数", str(model.get("n_layers") or "")),
        ("KV 头数", str(model.get("n_heads_kv") or "")),
        ("分片", str(model.get("shards", 1))),
        ("mmproj", model.get("mmproj", "") or "无"),
    ]
    content = QWidget()
    form = QFormLayout(content)
    form.setContentsMargins(0, 0, 0, 0)
    form.setSpacing(8)
    form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
    for key, value in fields:
        value_label = widgets.dim(str(value), wrap=True, selectable=True)
        value_label.setMinimumWidth(380)
        form.addRow(widgets.dim(key), value_label)
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setWidget(content)
    layout.addWidget(scroll, 1)
    layout.addLayout(widgets.hbox_layout(None, widgets.button("关闭", on_click=dialog.accept)))
    dialog.exec()


def about_dialog(parent) -> None:
    box = QMessageBox(parent)
    box.setWindowTitle("llama.cpp 面板")
    box.setTextFormat(Qt.TextFormat.RichText)
    box.setText(f"<b>llama-panel</b> {__version__}")
    box.setInformativeText(
        "管理 llama.cpp 的仓库、构建、模型与运行参数。<br>"
        "编译产物与配置都保存在当前用户目录下。<br>"
        "本项目与 ggml-org/llama.cpp 无隶属关系。<br><br>"
        f"许可证：MIT · <a href='{__repo_url__}'>{__repo_url__}</a>"
    )
    box.setIcon(QMessageBox.Icon.Information)
    box.addButton("关闭", QMessageBox.ButtonRole.AcceptRole)
    box.exec()
