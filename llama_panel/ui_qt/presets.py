"""Presets page: version + model + run parameters, with speculative-decoding awareness."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QHBoxLayout,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QProgressBar,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..services import estimate, installs, models
from ..services import presets as presets_service
from . import dialogs, widgets


class PresetsPage(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.cfg = win.cfg
        self.current_id: str | None = None
        self.preset: dict | None = None
        self._models: list[dict] = []
        self._model_by_path: dict[str, dict] = {}
        self._model_options: list[dict | None] = []
        self._mmproj_combo = None
        self._mmproj_paths: list[str] = []
        self._install_options: list[dict] = []
        self._spec_caps: dict = {}
        self._spec_type_options: list[tuple[str, str]] = []
        self._spec_draft_combo = None
        self._spec_draft_row = None
        self._spec_draft_paths: list[str] = []
        self._spec_rows: list[tuple[QWidget, set[str]]] = []
        self._compat_rows: list[tuple[QWidget, dict]] = []
        self._usage_rows: dict = {}
        self._suppress = False
        self._current_item_widget: widgets.TwoLineItem | None = None
        self._title_label = None
        self._preview_view = None

        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.timeout.connect(self._flush_save)
        self._rebuild_timer = QTimer(self)
        self._rebuild_timer.setSingleShot(True)
        self._rebuild_timer.timeout.connect(self._build_editor)

        self.setObjectName("pageRoot")
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        left = QWidget()
        left.setFixedWidth(300)
        self.left_layout = QVBoxLayout(left)
        self.left_layout.setContentsMargins(16, 16, 10, 16)
        self.left_layout.setSpacing(8)
        root.addWidget(left)

        vline = QWidget()
        vline.setObjectName("vline")
        root.addWidget(vline)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        self.editor_box = QWidget()
        self.editor_box.setObjectName("scrollInner")
        self.editor_layout = QVBoxLayout(self.editor_box)
        self.editor_layout.setContentsMargins(18, 16, 18, 16)
        self.editor_layout.setSpacing(14)
        self.editor_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        scroll.setWidget(self.editor_box)
        root.addWidget(scroll, 1)

        self.left_layout.addWidget(self._build_usage_widget())
        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(widgets.heading("预设"))
        head.addStretch(1)
        head.addWidget(widgets.button("新建", "flat", self._new_preset))
        self.left_layout.addLayout(head)

        self.list_widget = QListWidget()
        self.list_widget.setObjectName("plainList")
        self.list_widget.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.list_widget.currentRowChanged.connect(self._on_row_changed)
        self.left_layout.addWidget(self.list_widget, 1)

        self.refresh()

    # -- left: usage bars ---------------------------------------------------
    def _build_usage_widget(self) -> QWidget:
        card = widgets.card(spacing=6)
        layout = card.layout()
        self._usage_rows = {}
        for key, title in (("vram", "显存占用"), ("ram", "内存占用")):
            line = QHBoxLayout()
            line.setSpacing(6)
            line.addWidget(widgets.dim(title))
            value = widgets.dim("—")
            value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            line.addWidget(value, 1)
            bar = QProgressBar()
            bar.setRange(0, 1000)
            bar.setTextVisible(False)
            bar.setFixedHeight(8)
            layout.addLayout(line)
            layout.addWidget(bar)
            self._usage_rows[key] = (value, bar)
        return card

    def _update_usage(self) -> None:
        rows = getattr(self, "_usage_rows", {})
        if not rows:
            return
        preset = getattr(self, "preset", None)
        if not preset:
            for value, bar in rows.values():
                bar.setValue(0)
                bar.setProperty("state", "")
                widgets.repolish(bar)
                value.setText("—")
                value.setToolTip("选择一个预设后显示显存 / 内存预估")
                bar.setToolTip("选择一个预设后显示显存 / 内存预估")
            return
        install = self.cfg.get("installs", preset.get("install_id"))
        model_entry = self._model_by_path.get(preset.get("model", ""))
        data = estimate.estimate_preset(preset, install, model_entry, getattr(self.win, "info", None))
        tooltip = data.get("tooltip") or data.get("reason") or ""
        for key in ("vram", "ram"):
            value, bar = rows[key]
            if not data.get("available"):
                bar.setValue(0)
                bar.setProperty("state", "")
                value.setText("—")
            else:
                item = data.get(key) or {}
                used = float(item.get("used_mib") or 0.0)
                total = float(item.get("total_mib") or 0.0)
                status = item.get("status", "ok")
                if total > 0:
                    value.setText(f"{used / 1024:.1f}/{total / 1024:.1f}G")
                else:
                    value.setText(f"{used / 1024:.1f}G")
                bar.setValue(int(float(item.get("fraction") or 0.0) * 1000))
                bar.setProperty("state", status if status in ("warn", "over") else "")
            widgets.repolish(bar)
            value.setToolTip(tooltip)
            bar.setToolTip(tooltip)

    # -- refresh ------------------------------------------------------------
    def refresh(self) -> None:
        indexed = models.load_index().get("models", [])
        self._model_by_path = {item["path"]: item for item in indexed}
        self._models = [item for item in indexed if item.get("role", "model") == "model"]
        ids = [preset["id"] for preset in self.cfg.presets]
        if self.current_id not in ids:
            self.current_id = ids[0] if ids else None
        self._fill_list()
        self._build_editor()

    def _subtitle(self, preset: dict) -> str:
        install = self.cfg.get("installs", preset.get("install_id"))
        parts = ["服务" if preset.get("mode") != "cli" else "命令行"]
        if install:
            parts.append(install.get("name", ""))
        model = preset.get("model", "")
        if model:
            parts.append(Path(model).stem)
        return " · ".join(parts)

    def _fill_list(self) -> None:
        self._suppress = True
        self.list_widget.clear()
        self._current_item_widget = None
        for preset in self.cfg.presets:
            item = QListWidgetItem()
            widget = widgets.TwoLineItem(preset.get("name", "未命名"), self._subtitle(preset))
            item.setSizeHint(widget.sizeHint())
            item.setData(Qt.ItemDataRole.UserRole, preset["id"])
            self.list_widget.addItem(item)
            self.list_widget.setItemWidget(item, widget)
            if preset["id"] == self.current_id:
                self.list_widget.setCurrentItem(item)
                self._current_item_widget = widget
        self._suppress = False

    def _on_row_changed(self, row: int) -> None:
        if self._suppress or row < 0:
            return
        item = self.list_widget.item(row)
        if item is None:
            return
        preset_id = item.data(Qt.ItemDataRole.UserRole)
        if preset_id and preset_id != self.current_id:
            self.current_id = preset_id
            self._build_editor()

    # -- editor -------------------------------------------------------------
    def _build_editor(self) -> None:
        widgets.clear_layout(self.editor_layout)
        self._compat_rows = []
        self._spec_rows = []
        self._spec_draft_combo = None
        self._spec_draft_row = None
        self._title_label = None
        self._preview_view = None
        self._mmproj_combo = None
        preset = self.cfg.get("presets", self.current_id)
        self.preset = preset
        if not preset:
            self.editor_layout.addWidget(
                widgets.empty_state(
                    "还没有预设",
                    "预设 = 版本 + 模型 + 一组运行参数，保存后可一键启动。",
                    widgets.button("新建预设", "primary", self._new_preset),
                )
            )
            self._update_usage()
            return

        header = QHBoxLayout()
        header.setSpacing(8)
        self._title_label = widgets.label(preset.get("name", "未命名"), "pageTitle")
        header.addWidget(self._title_label)
        header.addStretch(1)
        header.addWidget(widgets.button("复制命令", "flat", self._copy_command))
        header.addWidget(widgets.button("删除", "flat", self._delete_preset))
        header.addWidget(widgets.button("启动", "primary", self._start))
        self.editor_layout.addLayout(header)

        self.editor_layout.addWidget(self._basics_card(preset))

        mode = preset.get("mode", "server")
        for group in presets_service.groups():
            if group["id"] == "spec":
                card = self._build_spec_group(preset)
                if card is not None:
                    self.editor_layout.addWidget(card)
                continue
            items = [
                item for item in presets_service.specs_for_mode(mode) if item.get("group") == group["id"]
            ]
            if not items:
                continue
            self.editor_layout.addWidget(self._params_group(group, items, preset))

        self.editor_layout.addWidget(self._advanced_card(preset))
        self.editor_layout.addWidget(widgets.heading("启动命令预览"))
        self._preview_view = QPlainTextEdit()
        self._preview_view.setReadOnly(True)
        self._preview_view.setFont(widgets.mono_font())
        self._preview_view.setFixedHeight(110)
        self.editor_layout.addWidget(self._preview_view)
        self._update_compat_rows()
        self._update_usage()
        self._update_preview()

    def _basics_card(self, preset: dict) -> QWidget:
        card = widgets.card(spacing=6)
        layout = card.layout()
        row, _edit = widgets.entry_row("名称", "面板内显示的名字", preset.get("name", ""), self._set_name)
        layout.addWidget(row)

        valid_installs = [item for item in self.cfg.installs if installs.valid(item)]
        self._install_options = valid_installs
        if valid_installs:
            index = 0
            for position, item in enumerate(valid_installs):
                if item["id"] == preset.get("install_id"):
                    index = position
                    break
            if not preset.get("install_id"):
                preset["install_id"] = valid_installs[0]["id"]
            labels = [
                item.get("name", "") + (f"  ·  {item.get('backend')}" if item.get("backend") else "")
                for item in valid_installs
            ]
            row, _combo = widgets.combo_row(
                "版本", "使用哪套编译产物", labels, index, self._set_install_index, width=260
            )
            layout.addWidget(row)
        else:
            layout.addWidget(widgets.row("版本", "还没有可用版本，先去仓库页编译或导入一个"))

        mode_index = 1 if preset.get("mode") == "cli" else 0
        row, _combo = widgets.combo_row(
            "模式",
            "服务模式会启动 llama-server",
            ["服务 (llama-server)", "命令行 (llama-cli)"],
            mode_index,
            self._set_mode_index,
            width=260,
        )
        layout.addWidget(row)

        self._model_options = [None, *self._models]
        labels = ["（未选择）"]
        selected = 0
        for position, model in enumerate(self._models, start=1):
            labels.append(f"{model['name']}  ·  {model.get('quant', '')}")
            if model["path"] == preset.get("model"):
                selected = position
        row, _combo = widgets.combo_row(
            "模型", "来自「模型」页扫描结果", labels, selected, self._set_model_index, width=320
        )
        layout.addWidget(row)

        mmproj_row, self._mmproj_combo = widgets.combo_row(
            "mmproj", "多模态投影文件，通常自动带出", ["（无）"], 0, self._set_mmproj_index, width=280
        )
        layout.addWidget(mmproj_row)
        self._populate_mmproj(preset)
        return card

    def _populate_mmproj(self, preset: dict) -> None:
        if self._mmproj_combo is None:
            return
        paths: list[str] = []
        for model in self._models:
            candidate = model.get("mmproj")
            if candidate and candidate not in paths:
                paths.append(candidate)
        if preset.get("mmproj") and preset["mmproj"] not in paths:
            paths.insert(0, preset["mmproj"])
        self._mmproj_paths = paths
        self._suppress = True
        self._mmproj_combo.clear()
        self._mmproj_combo.addItems(["（无）"] + [Path(path).name for path in paths])
        index = 0
        if preset.get("mmproj") in paths:
            index = paths.index(preset["mmproj"]) + 1
        self._mmproj_combo.setCurrentIndex(index)
        self._suppress = False

    # -- speculative decoding section ---------------------------------------
    def _build_spec_group(self, preset: dict) -> QWidget | None:
        card = widgets.card(spacing=8)
        layout = card.layout()
        layout.addWidget(widgets.heading("投机解码"))
        layout.addWidget(widgets.dim("根据所选模型自动识别可用的解码器，只显示对应的参数"))
        params = preset.setdefault("params", {})
        model = self._model_by_path.get(preset.get("model", ""))
        caps = presets_service.spec_capabilities(model)
        self._spec_caps = caps

        tags = []
        if caps["mtp_builtin"]:
            layers = caps.get("nextn_layers")
            tags.append("MTP 主模型内置" + (f"（nextn {layers} 层）" if layers else ""))
        for path in caps["mtp_drafts"]:
            tags.append("MTP 草稿：" + Path(path).name)
        for path in caps["dflash_drafts"]:
            tags.append("DFlash 草稿：" + Path(path).name)
        if not caps["known"]:
            info_title = "模型未在索引中"
            info_sub = "先到「模型」页重新扫描，才能判断是否支持 MTP / DFlash。"
        elif caps["role"] != "model":
            info_title = "当前选的是草稿模型"
            info_sub = "请改选主模型；草稿模型只会在主模型下自动配对。"
        elif tags:
            info_title = "已识别可用的投机解码"
            info_sub = " · ".join(tags)
        else:
            info_title = "未检测到投机解码支持"
            info_sub = "主模型没有 nextn.eh_proj 张量，同来源里也没有配套的 DFlash / MTP 草稿模型。"
        info_widget = widgets.row(info_title, info_sub)
        info_widget.setToolTip(info_sub)
        layout.addWidget(info_widget)

        options: list[tuple[str, str]] = [("none", "关闭")]
        if caps["mtp_builtin"] or caps["mtp_drafts"]:
            if caps["mtp_builtin"] and caps["mtp_drafts"]:
                label = "MTP（内置或配套草稿）"
            elif caps["mtp_builtin"]:
                label = "MTP（主模型内置）"
            else:
                label = "MTP（MTP 草稿模型）"
            options.append(("draft-mtp", label))
        if caps["dflash_drafts"]:
            options.append(("draft-dflash", "DFlash / DFlash2（DFlash 草稿）"))

        current = str(params.get("spec_type") or "none")
        ids = [item[0] for item in options]
        if current not in ids:
            if not caps["known"] and current in presets_service.SPEC_TYPES:
                options.append((current, f"{current}（已保存，模型尚未扫描）"))
                ids.append(current)
            else:
                current = "none"
                params["spec_type"] = "none"
                params["spec_draft_model"] = ""
                ids = [item[0] for item in options]
        self._spec_type_options = options
        type_row, _combo = widgets.combo_row(
            "投机解码方式",
            "只列出当前模型可用的类型",
            [label for _, label in options],
            ids.index(current),
            self._on_spec_type_changed,
            width=260,
            enabled=len(options) > 1,
        )
        layout.addWidget(type_row)

        draft_row, self._spec_draft_combo = widgets.combo_row(
            "草稿模型",
            "MTP 可选主模型内置头；DFlash 必须指定配套草稿模型",
            ["（无）"],
            0,
            self._on_spec_draft_changed,
            width=300,
        )
        self._spec_draft_row = draft_row
        layout.addWidget(draft_row)
        self._populate_spec_draft(preset)

        for item in presets_service.specs():
            if item.get("group") != "spec":
                continue
            spec_widget = self._spec_row(item, preset)
            allowed = set((item.get("when") or {}).get("spec_type", []))
            self._spec_rows.append((spec_widget, allowed))
            layout.addWidget(spec_widget)
        self._apply_spec_visibility(preset)
        return card

    def _populate_spec_draft(self, preset: dict) -> None:
        combo = self._spec_draft_combo
        if combo is None:
            return
        params = preset.setdefault("params", {})
        spec_type = str(params.get("spec_type") or "none")
        caps = self._spec_caps or {}
        paths: list[str] = []
        labels: list[str] = []
        if spec_type == "draft-mtp":
            if caps.get("mtp_builtin"):
                layers = caps.get("nextn_layers")
                suffix = f"，nextn {layers} 层" if layers else ""
                paths.append("")
                labels.append(f"（主模型内置 MTP 头{suffix}）")
            for path in caps.get("mtp_drafts", []):
                paths.append(path)
                labels.append(Path(path).name)
        elif spec_type == "draft-dflash":
            for path in caps.get("dflash_drafts", []):
                paths.append(path)
                labels.append(Path(path).name)
        if not labels:
            stored = str(params.get("spec_draft_model") or "")
            if spec_type in presets_service.SPEC_TYPES and stored:
                paths = [stored]
                labels = [Path(stored).name or stored]
            else:
                paths = [""]
                labels = ["（无）"]
        current = str(params.get("spec_draft_model") or "")
        if current not in paths:
            current = paths[0]
            params["spec_draft_model"] = current
        self._spec_draft_paths = paths
        self._suppress = True
        combo.clear()
        combo.addItems(labels)
        combo.setCurrentIndex(paths.index(current))
        self._suppress = False

    def _apply_spec_visibility(self, preset: dict) -> None:
        spec_type = str((preset.get("params") or {}).get("spec_type") or "none")
        for spec_widget, allowed in self._spec_rows:
            spec_widget.setVisible(spec_type in allowed)
        if self._spec_draft_row is not None:
            self._spec_draft_row.setVisible(spec_type in presets_service.SPEC_TYPES)

    def _on_spec_type_changed(self, index: int) -> None:
        if self._suppress or not self.preset:
            return
        options = self._spec_type_options
        if not (0 <= index < len(options)):
            return
        spec_type = options[index][0]
        params = self.preset.setdefault("params", {})
        params["spec_type"] = spec_type
        params["spec_draft_model"] = ""
        caps = self._spec_caps or {}
        if spec_type == "draft-mtp":
            if caps.get("mtp_builtin"):
                params["spec_draft_model"] = ""
            elif caps.get("mtp_drafts"):
                params["spec_draft_model"] = caps["mtp_drafts"][0]
        elif spec_type == "draft-dflash":
            drafts = caps.get("dflash_drafts", [])
            if drafts:
                params["spec_draft_model"] = drafts[0]
        self._populate_spec_draft(self.preset)
        self._apply_spec_visibility(self.preset)
        self._touch()

    def _on_spec_draft_changed(self, index: int) -> None:
        if self._suppress or not self.preset:
            return
        if 0 <= index < len(self._spec_draft_paths):
            self.preset.setdefault("params", {})["spec_draft_model"] = self._spec_draft_paths[index]
            self._touch()

    # -- generic parameter rows ---------------------------------------------
    def _params_group(self, group: dict, items: list[dict], preset: dict) -> QWidget:
        card = widgets.card(spacing=6)
        layout = card.layout()
        layout.addWidget(widgets.heading(group["title"]))
        for item in items:
            layout.addWidget(self._spec_row(item, preset))
        if group["id"] == "attention":
            install = self.cfg.get("installs", preset.get("install_id"))
            for rule in presets_service.load_compat():
                backends = rule.get("backends")
                if backends and install and install.get("backend") not in backends:
                    continue
                warn = widgets.row(
                    rule.get("title", "已知问题"),
                    rule.get("detail", ""),
                    right=widgets.pill("已知问题", "warn"),
                )
                warn.setVisible(False)
                layout.addWidget(warn)
                self._compat_rows.append((warn, rule))
        return card

    def _spec_row(self, item: dict, preset: dict) -> QWidget:
        params = preset.setdefault("params", {})
        spec_id = item["id"]
        kind = item.get("type")
        value = params.get(spec_id, item.get("default"))
        help_text = item.get("help", "")

        def store(new_value, _id=spec_id):
            preset["params"][_id] = new_value
            self._touch()

        if kind == "switch":
            spec_widget, _control = widgets.switch_row(
                item["label"], help_text, bool(value), lambda state: store(bool(state))
            )
            return spec_widget
        if kind == "int":
            number = int(value) if value not in (None, "") else int(item.get("default", 0))
            spec_widget, _control = widgets.spin_row(
                item["label"],
                help_text,
                number,
                float(item.get("min", 0)),
                float(item.get("max", 100000)),
                float(item.get("step", 1)),
                0,
                lambda new: store(int(new)),
            )
            return spec_widget
        if kind == "float":
            number = float(value) if value not in (None, "") else float(item.get("default", 0))
            digits = int(item.get("digits", 2))
            spec_widget, _control = widgets.spin_row(
                item["label"],
                help_text,
                number,
                float(item.get("min", 0)),
                float(item.get("max", 10)),
                float(item.get("step", 0.05)),
                digits,
                lambda new: store(round(float(new), digits)),
            )
            return spec_widget
        if kind in ("enum", "tri"):
            options = item.get("options") or ["on", "off", "auto"]
            try:
                index = options.index(str(value))
            except ValueError:
                index = 0
            spec_widget, _control = widgets.combo_row(
                item["label"],
                help_text,
                options,
                index,
                lambda new, _opts=options: store(_opts[new]),
                width=180,
            )
            return spec_widget
        spec_widget, _control = widgets.entry_row(
            item["label"],
            help_text,
            str(value or ""),
            lambda text: store(text),
            password=bool(item.get("secret")),
        )
        return spec_widget

    def _advanced_card(self, preset: dict) -> QWidget:
        card = widgets.card(spacing=6)
        layout = card.layout()
        layout.addWidget(widgets.heading("高级"))
        row, _edit = widgets.entry_row(
            "原始参数",
            "追加到命令行末尾，例如 --no-mmap；会原样传给 llama.cpp",
            preset.get("extra_args", ""),
            self._set_extra,
            placeholder="--foo bar",
        )
        layout.addWidget(row)
        return card

    # -- edits --------------------------------------------------------------
    def _set_name(self, text: str) -> None:
        if not self.preset:
            return
        self.preset["name"] = text
        if self._title_label is not None:
            self._title_label.setText(text or "未命名")
        if self._current_item_widget is not None:
            self._current_item_widget.set_texts(text or "未命名", self._subtitle(self.preset))
            item = self.list_widget.currentItem()
            if item is not None:
                item.setSizeHint(self._current_item_widget.sizeHint())
        self._schedule_save()

    def _set_install_index(self, index: int) -> None:
        if self._suppress or not self.preset or index >= len(self._install_options):
            return
        if index < 0:
            return
        self.preset["install_id"] = self._install_options[index]["id"]
        self._touch()
        self._update_usage()

    def _set_mode_index(self, index: int) -> None:
        if self._suppress or not self.preset:
            return
        self.preset["mode"] = "cli" if index == 1 else "server"
        self._touch()
        self._rebuild_timer.start(0)

    def _set_model_index(self, index: int) -> None:
        if self._suppress or not self.preset:
            return
        model = self._model_options[index] if index < len(self._model_options) else None
        self.preset["model"] = model["path"] if model else ""
        self.preset["mmproj"] = (model.get("mmproj") or "") if model else ""
        params = self.preset.setdefault("params", {})
        caps = presets_service.spec_capabilities(model)
        spec_type = str(params.get("spec_type") or "none")
        supported = caps["known"] or spec_type == "none"
        if supported and spec_type != "none":
            if spec_type == "draft-mtp" and not (caps["mtp_builtin"] or caps["mtp_drafts"]):
                params["spec_type"] = "none"
                params["spec_draft_model"] = ""
            elif spec_type == "draft-dflash" and not caps["dflash_drafts"]:
                params["spec_type"] = "none"
                params["spec_draft_model"] = ""
        self._schedule_save()
        self._rebuild_timer.start(0)

    def _set_mmproj_index(self, index: int) -> None:
        if self._suppress or not self.preset:
            return
        if index <= 0 or index > len(self._mmproj_paths):
            self.preset["mmproj"] = ""
        else:
            self.preset["mmproj"] = self._mmproj_paths[index - 1]
        self._touch()

    def _set_extra(self, text: str) -> None:
        if not self.preset:
            return
        self.preset["extra_args"] = text
        self._touch()

    def _touch(self) -> None:
        self._update_compat_rows()
        self._update_usage()
        self._update_preview()
        self._schedule_save()

    def _schedule_save(self) -> None:
        self._save_timer.start(500)

    def _flush_save(self) -> None:
        self.cfg.save()

    def _update_compat_rows(self) -> None:
        if not self.preset:
            return
        install = self.cfg.get("installs", self.preset.get("install_id"))
        for warn, rule in self._compat_rows:
            show = presets_service.compat_rule_matches(rule, self.preset, install)
            warn.setVisible(show)

    def _update_preview(self) -> None:
        if self._preview_view is None or not self.preset:
            return
        install = self.cfg.get("installs", self.preset.get("install_id"))
        self._preview_view.setPlainText(presets_service.command_preview(self.preset, install))

    # -- actions ------------------------------------------------------------
    def _copy_command(self) -> None:
        if not self.preset:
            return
        install = self.cfg.get("installs", self.preset.get("install_id"))
        text = presets_service.command_preview(self.preset, install)
        clipboard = QGuiApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(text)
            self.win.toast("命令已复制到剪贴板")

    def _start(self) -> None:
        if not self.preset:
            return
        install = self.cfg.get("installs", self.preset.get("install_id"))
        problems = presets_service.validate(self.preset, install)
        if problems:
            dialogs.alert(self.win, "还不能启动", "\n".join(problems), "warning")
            return
        warnings = presets_service.compat_warnings(self.preset, install)
        if warnings:
            if dialogs.confirm(
                self.win,
                "参数组合有已知问题",
                "\n\n".join(warnings) + "\n\n仍然启动吗？",
                accept_label="仍然启动",
            ):
                self._start_after_compat()
            return
        self._start_after_compat()

    def _start_after_compat(self) -> None:
        if not self.preset:
            return
        install = self.cfg.get("installs", self.preset.get("install_id"))
        unknown = presets_service.unknown_flags(self.preset, install)
        if unknown:
            if dialogs.confirm(
                self.win,
                "当前版本可能不支持这些参数",
                "、".join(unknown) + "\n\n仍然尝试启动吗？",
                accept_label="仍然启动",
            ):
                self.win.start_server(self.preset)
            return
        self.win.start_server(self.preset)

    def _new_preset(self) -> None:
        preset = presets_service.new_preset(f"预设 {len(self.cfg.presets) + 1}")
        default_install = self.cfg.default_install()
        if not default_install and self.cfg.installs:
            default_install = self.cfg.installs[0]
        if default_install:
            preset["install_id"] = default_install["id"]
        if self._models:
            main = max(self._models, key=lambda item: int(item.get("size", 0)))
            preset["model"] = main["path"]
            preset["mmproj"] = main.get("mmproj", "")
        self.cfg.insert("presets", preset)
        self.cfg.save()
        self.current_id = preset["id"]
        self.refresh()
        self.win.toast("已新建预设")

    def _delete_preset(self) -> None:
        if not self.preset:
            return
        preset = self.preset
        if not dialogs.confirm(
            self.win,
            f"删除预设「{preset.get('name')}」",
            "只会删除配置，不会删除模型或版本。",
            accept_label="删除",
            destructive=True,
        ):
            return
        self.cfg.remove("presets", preset["id"])
        self.cfg.save()
        if self.current_id == preset["id"]:
            self.current_id = self.cfg.presets[0]["id"] if self.cfg.presets else None
        self.refresh()
        self.win.toast("预设已删除")
