"""Qt dialogs: confirmations, alerts, folder picker, ref chooser, profile editor."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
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


def log_dialog(parent, title: str, lines: list[str], width: int = 980, height: int = 620) -> None:
    dialog = QDialog(parent)
    dialog.setWindowTitle(title)
    dialog.resize(width, height)
    layout = QVBoxLayout(dialog)
    layout.setContentsMargins(14, 14, 14, 14)
    view = QPlainTextEdit()
    view.setReadOnly(True)
    view.setFont(widgets.mono_font())
    view.setPlainText("\n".join(lines[-4000:]))
    layout.addWidget(view, 1)
    row = widgets.hbox_layout(None, widgets.button("关闭", on_click=dialog.accept))
    layout.addLayout(row)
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
        self.info = info
        self.setWindowTitle("编辑构建配置" if self.editing else "新建构建配置")
        self.resize(620, 600)
        self.result_data: dict | None = None

        self.backends = list(builder.load_backends().keys())
        arch = detect.amd_arch(info) if info.get("rocm", {}).get("installed") else ""
        default_backend = "hip" if (info.get("rocm", {}).get("installed") and arch) else "cpu"
        base = profile or builder.make_profile(repo, default_backend, arch, info)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(8)

        self.name_edit = QLineEdit(base.get("name", ""))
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

        self.dir_edit = QLineEdit(base.get("build_dir", ""))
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
        rocm = info.get("rocm") or {}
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

    def _backend_changed(self, index: int) -> None:
        backend = self.backends[index] if 0 <= index < len(self.backends) else "cpu"
        self.arch_edit.setEnabled(backend == "hip")

    def _save(self) -> None:
        name = self.name_edit.text().strip()
        if not name:
            alert(self, "名称不能为空", "给这个构建配置起个名字。", "warning")
            return
        index = self.backend_combo.currentIndex()
        backend = self.backends[index] if 0 <= index < len(self.backends) else "cpu"
        arch = self.arch_edit.text().strip() if backend == "hip" else ""
        build_dir = self.dir_edit.text().strip() or str(
            Path(self.repo["path"]) / f"build-panel-{backend}-{arch or 'cpu'}"
        )
        data = dict(self.base)
        data.update(
            {
                "name": name,
                "backend": backend,
                "arch": arch,
                "build_dir": build_dir,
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
