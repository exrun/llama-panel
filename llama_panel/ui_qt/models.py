"""Models page: model sources and scanned models."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..services import config, models
from ..services.tasks import Job
from . import dialogs, widgets


class ModelsPage(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.cfg = win.cfg
        self._row_models: dict[int, dict] = {}
        self.setObjectName("pageRoot")

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        left = QWidget()
        left.setFixedWidth(330)
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(16, 16, 12, 16)
        left_layout.setSpacing(8)
        root.addWidget(left)

        vline = QWidget()
        vline.setObjectName("vline")
        root.addWidget(vline)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(16, 16, 16, 16)
        right_layout.setSpacing(10)
        root.addWidget(right, 1)

        self.left_layout = left_layout
        self.right_layout = right_layout
        self.refresh()

    # -- whole page ---------------------------------------------------------
    def refresh(self) -> None:
        self._build_left()
        self._build_right()

    # -- left: sources ------------------------------------------------------
    def _build_left(self) -> None:
        widgets.clear_layout(self.left_layout)
        head = QHBoxLayout()
        head.addWidget(widgets.heading("模型来源"))
        head.addStretch(1)
        head.addWidget(widgets.button("添加", "flat", self._add_source))
        self.left_layout.addLayout(head)

        listing = QWidget()
        listing_layout = QVBoxLayout(listing)
        listing_layout.setContentsMargins(0, 0, 0, 0)
        listing_layout.setSpacing(6)
        listing_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        if not self.cfg.sources:
            listing_layout.addWidget(widgets.dim("还没有模型来源目录。"))
        for source in self.cfg.sources:
            listing_layout.addWidget(self._source_card(source))
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(listing)
        self.left_layout.addWidget(scroll, 1)

        self.left_layout.addWidget(widgets.button("重新扫描全部来源", "primary", self._scan_all))
        index = models.load_index()
        if index.get("updated_at"):
            self.left_layout.addWidget(
                widgets.dim(f"上次扫描：{str(index['updated_at'])[:16].replace('T', ' ')}")
            )

    def _source_card(self, source: dict) -> QWidget:
        card = widgets.card(spacing=4)
        layout = card.layout()
        head = QHBoxLayout()
        head.setSpacing(6)
        titles = QVBoxLayout()
        titles.setSpacing(1)
        titles.addWidget(widgets.label(source.get("name", "来源"), "rowTitle"))
        titles.addWidget(
            widgets.dim(f"{source.get('path', '')} · {source.get('count', 0)} 个模型", wrap=True)
        )
        head.addLayout(titles, 1)
        enabled = QCheckBox()
        enabled.setChecked(bool(source.get("enabled", True)))
        enabled.toggled.connect(lambda state, src=source: self._toggle_source(src, state))
        head.addWidget(enabled, 0, Qt.AlignmentFlag.AlignVCenter)
        head.addWidget(
            widgets.button("删除", "flat", lambda: self._remove_source(source)),
            0,
            Qt.AlignmentFlag.AlignVCenter,
        )
        layout.addLayout(head)
        return card

    def _toggle_source(self, source: dict, state: bool) -> None:
        source["enabled"] = bool(state)
        self.cfg.save()

    def _remove_source(self, source: dict) -> None:
        if not dialogs.confirm(
            self.win,
            f"移除来源「{source.get('name')}」",
            "只从面板移除，不会删除磁盘上的模型文件。",
            accept_label="移除",
            destructive=True,
        ):
            return
        self.cfg.remove("model_sources", source["id"])
        self.cfg.save()
        self.refresh()
        self.win.pages["presets"].refresh()
        self.win.toast("来源已移除")

    def _add_source(self) -> None:
        path = dialogs.pick_folder(self.win, "选择模型目录")
        if not path:
            return
        resolved = Path(path).resolve()
        if any(Path(source["path"]).resolve() == resolved for source in self.cfg.sources):
            dialogs.alert(self.win, "已经添加过了", str(resolved), "info")
            return
        source = {
            "id": config.new_id("ms"),
            "name": resolved.name or str(resolved),
            "path": str(resolved),
            "kind": "generic",
            "enabled": True,
            "count": 0,
        }
        self.cfg.insert("model_sources", source)
        self.cfg.save()
        self.refresh()
        self.win.toast(f"已添加来源：{source['name']}，正在扫描…")
        self._scan_all()

    # -- right: models ------------------------------------------------------
    def _build_right(self) -> None:
        widgets.clear_layout(self.right_layout)
        index = models.load_index()
        all_models = index.get("models", [])
        main_count = sum(1 for item in all_models if item.get("role", "model") == "model")
        draft_count = len(all_models) - main_count
        title = f"模型（{main_count}）"
        if draft_count:
            title += f" ＋ {draft_count} 个草稿"

        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(widgets.heading(title))
        head.addStretch(1)
        self.search = QLineEdit()
        self.search.setPlaceholderText("按名称或量化搜索")
        self.search.setFixedWidth(240)
        head.addWidget(self.search)
        self.right_layout.addLayout(head)

        if not all_models:
            self.right_layout.addWidget(
                widgets.empty_state(
                    "还没有模型",
                    "添加模型目录后点「重新扫描」，面板会找出目录里的 .gguf 文件。",
                    widgets.button("添加模型目录", "primary", self._add_source),
                )
            )
            return

        self.list_widget = QListWidget()
        self.list_widget.setObjectName("plainList")
        self.list_widget.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.list_widget.itemClicked.connect(self._item_clicked)
        self._row_models = {}
        for model in all_models:
            item = QListWidgetItem()
            variant = model.get("role", "model")
            subtitle_parts = []
            if variant == "dflash_draft":
                subtitle_parts.append("DFlash 草稿模型")
            elif variant == "mtp_draft":
                subtitle_parts.append("MTP 草稿模型")
            subtitle_parts.extend(
                [
                    model.get("quant") or "未知量化",
                    models.pretty_size(int(model.get("size", 0))),
                ]
            )
            if model.get("arch"):
                subtitle_parts.append(model["arch"])
            if model.get("n_ctx"):
                subtitle_parts.append(f"ctx {models.pretty_ctx(model['n_ctx'])}")
            if model.get("shards", 1) > 1:
                subtitle_parts.append(f"{model['shards']} 个分片")
            subtitle_parts.append(model.get("source_name", ""))
            row = self._model_row_widget(model, " · ".join(subtitle_parts))
            item.setSizeHint(row.sizeHint())
            item.setData(Qt.ItemDataRole.UserRole, variant)
            haystack = " ".join(
                [
                    model.get("name", ""),
                    model.get("quant", ""),
                    model.get("display_path", ""),
                    model.get("arch", ""),
                    model.get("role", ""),
                    "mtp" if model.get("mtp") else "",
                    "dflash" if (model.get("drafts") or {}).get("dflash") else "",
                ]
            ).lower()
            item.setData(Qt.ItemDataRole.UserRole + 1, haystack)
            self.list_widget.addItem(item)
            self.list_widget.setItemWidget(item, row)
            self._row_models[id(item)] = model
        self.right_layout.addWidget(self.list_widget, 1)
        self.search.textChanged.connect(self._apply_filter)

    def _model_row_widget(self, model: dict, subtitle: str) -> QWidget:
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)
        role = model.get("role", "model")
        drafts = model.get("drafts") or {}
        pills = []
        if role == "dflash_draft":
            pills.append(widgets.pill("DFlash 草稿", "accent"))
        elif role == "mtp_draft":
            pills.append(widgets.pill("MTP 草稿", "accent"))
        else:
            if model.get("mtp"):
                pills.append(widgets.pill("MTP", "ok"))
            if drafts.get("dflash"):
                pills.append(widgets.pill("DFlash", "ok"))
            if model.get("mmproj"):
                pills.append(widgets.pill("多模态", "ok"))
        if model.get("shards", 1) > 1:
            pills.append(widgets.pill("分片", "neutral"))
        for pill in pills:
            layout.addWidget(pill, 0, Qt.AlignmentFlag.AlignVCenter)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        titles.addWidget(widgets.label(model.get("name", "未命名"), "rowTitle"))
        titles.addWidget(widgets.dim(subtitle, wrap=True))
        layout.addLayout(titles, 1)
        return row

    def _apply_filter(self, *_args) -> None:
        needle = self.search.text().strip().lower()
        for index in range(self.list_widget.count()):
            item = self.list_widget.item(index)
            haystack = item.data(Qt.ItemDataRole.UserRole + 1) or ""
            item.setHidden(bool(needle) and needle not in haystack)

    def _item_clicked(self, item: QListWidgetItem) -> None:
        model = self._row_models.get(id(item))
        if model:
            dialogs.model_details_dialog(self.win, model)

    # -- scan ---------------------------------------------------------------
    def _scan_all(self) -> None:
        job = Job("scan", "扫描模型")

        def work(j: Job) -> None:
            j.add_line("开始扫描…")
            found = models.scan_all(self.cfg)
            j.add_line(f"找到 {len(found)} 个模型")
            for model in found:
                j.add_line(f"  {model['name']}  [{model['quant']}]  {models.pretty_size(model['size'])}")
            j.result["count"] = len(found)

        self.win.tasks.submit(job, work)
