"""模型页：模型来源与扫描结果。"""

from __future__ import annotations

from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, GLib, Gtk  # noqa: E402

from ..services import config, models  # noqa: E402
from ..services.tasks import Job  # noqa: E402
from . import dialogs, widgets  # noqa: E402


class ModelsPage(Gtk.Box):
    def __init__(self, win):
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL)
        self.win = win
        self.cfg = win.cfg
        self._rows: list[tuple[Gtk.ListBoxRow, str]] = []
        self._row_models: dict[Gtk.ListBoxRow, dict] = {}

        self.left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.left.set_size_request(330, -1)
        self.left.set_margin_top(16)
        self.left.set_margin_bottom(16)
        self.left.set_margin_start(16)
        self.left.set_margin_end(12)
        self.append(self.left)
        self.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))

        self.right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.right.set_hexpand(True)
        self.right.set_margin_top(16)
        self.right.set_margin_bottom(16)
        self.right.set_margin_start(16)
        self.right.set_margin_end(16)
        self.append(self.right)

        self.refresh()

    # -- 整体 ---------------------------------------------------------
    def refresh(self) -> None:
        self._build_left()
        self._build_right()

    def _clear(self, box: Gtk.Box) -> None:
        child = box.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            box.remove(child)
            child = nxt

    # -- 左侧：来源 ---------------------------------------------------
    def _build_left(self) -> None:
        self._clear(self.left)
        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        head.append(widgets.label("模型来源", "heading"))
        head.append(widgets.spacer())
        head.append(
            widgets.button(
                icon="list-add-symbolic",
                css="flat",
                tooltip="添加模型目录",
                on_click=self._add_source,
            )
        )
        self.left.append(head)

        listing = Gtk.ListBox()
        listing.add_css_class("boxed-list")
        listing.set_selection_mode(Gtk.SelectionMode.NONE)
        listing.set_valign(Gtk.Align.START)
        for source in self.cfg.sources:
            listing.append(self._source_row(source))
        self.left.append(widgets.scrolled(listing))

        self.left.append(
            widgets.button(
                "重新扫描全部来源",
                icon="view-refresh-symbolic",
                css="suggested-action",
                on_click=self._scan_all,
            )
        )
        index = models.load_index()
        if index.get("updated_at"):
            self.left.append(widgets.dim(f"上次扫描：{index['updated_at'][:16].replace('T', ' ')}"))

    def _source_row(self, source: dict) -> Adw.ActionRow:
        count = source.get("count", 0)
        row = Adw.ActionRow(
            title=source.get("name", "来源"),
            subtitle=f"{source.get('path', '')} · {count} 个模型",
        )
        switch = Gtk.Switch(active=bool(source.get("enabled", True)), valign=Gtk.Align.CENTER)
        switch.connect("state-set", lambda _w, state: self._toggle_source(source, state))
        row.add_suffix(switch)
        row.add_suffix(
            widgets.button(
                icon="user-trash-symbolic",
                css="flat",
                tooltip="移除来源",
                on_click=lambda: self._remove_source(source),
            )
        )
        return row

    def _toggle_source(self, source: dict, state: bool) -> bool:
        source["enabled"] = bool(state)
        self.cfg.save()
        return False

    def _remove_source(self, source: dict) -> None:
        def accept() -> None:
            self.cfg.remove("model_sources", source["id"])
            self.cfg.save()
            self.refresh()
            self.win.pages["presets"].refresh_models()

        dialogs.confirm(
            self.win,
            f"移除来源「{source.get('name')}」",
            "只从面板移除，不会删除磁盘上的模型文件。",
            accept,
            accept_label="移除",
            destructive=True,
        )

    def _add_source(self) -> None:
        dialogs.choose_folder(self.win, "选择模型目录", self._add_source_path)

    def _add_source_path(self, path: str) -> None:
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

    # -- 右侧：模型列表 -----------------------------------------------
    def _build_right(self) -> None:
        self._clear(self.right)
        index = models.load_index()
        all_models = index.get("models", [])

        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        main_count = sum(1 for item in all_models if item.get("role", "model") == "model")
        draft_count = len(all_models) - main_count
        title = f"模型（{main_count}）"
        if draft_count:
            title += f" ＋ {draft_count} 个草稿"
        head.append(widgets.label(title, "heading"))
        head.append(widgets.spacer())
        self.search = Gtk.SearchEntry()
        self.search.set_property("placeholder-text", "按名称或量化搜索")
        self.search.set_size_request(240, -1)
        self.search.connect("search-changed", lambda *_: self._apply_filter())
        head.append(self.search)
        self.right.append(head)

        if not all_models:
            status = Adw.StatusPage(
                icon_name="applications-science-symbolic",
                title="还没有模型",
                description="添加模型目录后点「重新扫描」，面板会找出目录里的 .gguf 文件。",
            )
            status.set_child(
                widgets.center(
                    widgets.button("添加模型目录", css="suggested-action", on_click=self._add_source)
                )
            )
            self.right.append(status)
            return

        listing = widgets.listbox()
        listing.set_selection_mode(Gtk.SelectionMode.SINGLE)
        listing.connect("row-activated", self._row_activated)
        self._rows = []
        for model in all_models:
            row = self._model_row(model)
            listing.append(row)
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
            self._rows.append((row, haystack))
        self.right.append(widgets.scrolled(listing))
        self._apply_filter()

    def _model_row(self, model: dict) -> Gtk.ListBoxRow:
        role = model.get("role", "model")
        drafts = model.get("drafts") or {}
        subtitle_parts = []
        if role == "dflash_draft":
            subtitle_parts.append("DFlash 草稿模型")
        elif role == "mtp_draft":
            subtitle_parts.append("MTP 草稿模型")
        subtitle_parts += [
            model.get("quant") or "未知量化",
            models.pretty_size(int(model.get("size", 0))),
        ]
        if model.get("arch"):
            subtitle_parts.append(model["arch"])
        if model.get("n_ctx"):
            subtitle_parts.append(f"ctx {models.pretty_ctx(model['n_ctx'])}")
        if model.get("shards", 1) > 1:
            subtitle_parts.append(f"{model['shards']} 个分片")
        subtitle_parts.append(model.get("source_name", ""))

        row = Adw.ActionRow(title=model.get("name", "未命名"), subtitle=" · ".join(subtitle_parts))
        if role == "dflash_draft":
            row.add_prefix(widgets.pill("DFlash 草稿", "accent"))
        elif role == "mtp_draft":
            row.add_prefix(widgets.pill("MTP 草稿", "accent"))
        else:
            if model.get("mtp"):
                row.add_prefix(widgets.pill("MTP", "ok"))
            if drafts.get("dflash"):
                row.add_prefix(widgets.pill("DFlash", "ok"))
            if model.get("mmproj"):
                row.add_prefix(widgets.pill("多模态", "ok"))
        if model.get("shards", 1) > 1:
            row.add_prefix(widgets.pill("分片", "neutral"))
        row.set_activatable(True)
        row.set_tooltip_text(model.get("path", ""))
        self._row_models[row] = model
        chevron = Gtk.Image.new_from_icon_name("go-next-symbolic")
        chevron.add_css_class("dim-label")
        row.add_suffix(chevron)
        return row

    def _apply_filter(self) -> None:
        if not hasattr(self, "search"):
            return
        needle = self.search.get_text().strip().lower()
        for row, haystack in self._rows:
            row.set_visible(not needle or needle in haystack)

    def _row_activated(self, _listing, row: Gtk.ListBoxRow) -> None:
        model = self._row_models.get(row)
        if model:
            self._details(model)

    def _details(self, model: dict) -> None:
        dialog = Gtk.Dialog(transient_for=self.win, modal=True, title=model.get("name", "模型"))
        dialog.add_button("关闭", Gtk.ResponseType.CLOSE)
        dialog.set_default_size(620, 420)
        area = dialog.get_content_area()
        area.set_margin_top(16)
        area.set_margin_bottom(16)
        area.set_margin_start(16)
        area.set_margin_end(16)

        listing = widgets.listbox()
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
        for name, value in fields:
            label = widgets.dim(value, selectable=True, wrap=True)
            label.set_max_width_chars(70)
            listing.append(widgets.row(name, "", suffix=label))
        area.append(widgets.scrolled(listing))
        dialogs.hold(dialog)
        dialog.connect("destroy", lambda widget: dialogs.release(widget))
        dialog.connect("response", lambda widget, _r: widget.destroy())
        dialog.present()

    # -- 扫描 ---------------------------------------------------------
    def _scan_all(self) -> None:
        job = Job("scan", "扫描模型")

        def work(j: Job) -> None:
            j.add_line("开始扫描…")
            found = models.scan_all(self.cfg)
            j.add_line(f"找到 {len(found)} 个模型")
            for model in found:
                j.add_line(f"  {model['name']}  [{model['quant']}]  {models.pretty_size(model['size'])}")
            GLib.idle_add(self._after_scan, found)

        self.win.tasks.submit(job, work)

    def _after_scan(self, found: list[dict]) -> None:
        self.refresh()
        self.win.pages["presets"].refresh_models()
        self.win.toast(f"扫描完成，共 {len(found)} 个模型")
