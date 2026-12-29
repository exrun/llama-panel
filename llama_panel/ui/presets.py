"""预设页：把版本、模型和运行参数组合成可启动的配置。"""

from __future__ import annotations

from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gdk, GLib, Gtk  # noqa: E402

from ..services import estimate, installs, models, presets  # noqa: E402
from . import dialogs, widgets  # noqa: E402


def _clear(box: Gtk.Box) -> None:
    child = box.get_first_child()
    while child is not None:
        nxt = child.get_next_sibling()
        box.remove(child)
        child = nxt


class PresetsPage(Gtk.Box):
    def __init__(self, win):
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL)
        self.win = win
        self.cfg = win.cfg
        self.current_id: str | None = None
        self.preset: dict | None = None
        self._models: list[dict] = []
        self._model_options: list[dict | None] = []
        self._mmproj_paths: list[str] = []
        self._row_by_id: dict[str, Adw.ActionRow] = {}
        self._save_source = 0
        self._suppress = False

        paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        paned.set_position(280)
        paned.set_wide_handle(True)
        paned.set_vexpand(True)
        paned.set_start_child(self._build_left())
        paned.set_end_child(self._build_right())
        self.append(paned)
        self.refresh()

    # -- 左侧 ---------------------------------------------------------
    def _build_left(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(16)
        box.set_margin_bottom(16)
        box.set_margin_start(16)
        box.set_margin_end(10)
        box.set_size_request(260, -1)

        box.append(self._build_usage_widget())

        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        head.append(widgets.label("预设", "heading"))
        head.append(widgets.spacer())
        head.append(
            widgets.button(
                icon="list-add-symbolic",
                css="flat",
                tooltip="新建预设",
                on_click=self._new_preset,
            )
        )
        box.append(head)

        self.listbox = Gtk.ListBox()
        self.listbox.add_css_class("boxed-list")
        self.listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.listbox.set_valign(Gtk.Align.START)
        self.listbox.connect("row-selected", self._on_row_selected)
        box.append(widgets.scrolled(self.listbox))
        return box

    def _build_usage_widget(self) -> Gtk.Widget:
        """预设页左侧的显存 / 内存预估条。"""
        wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        wrap.add_css_class("usage-box")
        self._usage_rows: dict[str, tuple[Gtk.Box, Gtk.ProgressBar, Gtk.Label]] = {}
        for key, title in (("vram", "显存占用"), ("ram", "内存占用")):
            line = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            label = widgets.label(title)
            label.add_css_class("usage-label")
            line.append(label)
            value = Gtk.Label(label="—")
            value.add_css_class("usage-value")
            value.set_hexpand(True)
            value.set_xalign(1.0)
            line.append(value)
            bar = Gtk.ProgressBar()
            bar.add_css_class("usage-bar")
            bar.set_show_text(False)
            bar.set_hexpand(True)
            wrap.append(line)
            wrap.append(bar)
            self._usage_rows[key] = (line, bar, value)
        return wrap

    def _update_usage(self) -> None:
        if not hasattr(self, "_usage_rows"):
            return
        preset = getattr(self, "preset", None)
        if not preset:
            for row, bar, value in self._usage_rows.values():
                bar.set_fraction(0.0)
                bar.remove_css_class("warn")
                bar.remove_css_class("over")
                value.set_text("—")
                for cls in ("warn", "over"):
                    value.remove_css_class(cls)
                row.set_tooltip_text("选择一个预设后显示显存 / 内存预估")
            return
        install = self.cfg.get("installs", preset.get("install_id"))
        model_entry = self._model_by_path.get(preset.get("model", ""))
        data = estimate.estimate_preset(preset, install, model_entry, getattr(self.win, "info", None))
        tooltip = data.get("tooltip") or data.get("reason") or ""
        for key in ("vram", "ram"):
            row, bar, value = self._usage_rows[key]
            if not data.get("available"):
                bar.set_fraction(0.0)
                bar.remove_css_class("warn")
                bar.remove_css_class("over")
                value.set_text("—")
                for cls in ("warn", "over"):
                    value.remove_css_class(cls)
            else:
                item = data.get(key) or {}
                used = float(item.get("used_mib") or 0.0)
                total = float(item.get("total_mib") or 0.0)
                status = item.get("status", "ok")
                if total > 0:
                    value.set_text(f"{used / 1024:.1f}/{total / 1024:.1f}G")
                else:
                    value.set_text(f"{used / 1024:.1f}G")
                bar.set_fraction(float(item.get("fraction") or 0.0))
                for cls in ("warn", "over"):
                    bar.remove_css_class(cls)
                    value.remove_css_class(cls)
                if status in ("warn", "over"):
                    bar.add_css_class(status)
                    value.add_css_class(status)
            for widget in (row, bar, value):
                widget.set_tooltip_text(tooltip)

    # -- 右侧 ---------------------------------------------------------
    def _build_right(self) -> Gtk.Widget:
        self.editor_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        return widgets.scrolled(self.editor_box)

    # -- 刷新 ---------------------------------------------------------
    def refresh(self) -> None:
        indexed = models.load_index().get("models", [])
        self._model_by_path = {item["path"]: item for item in indexed}
        # 草稿模型（dflash / mtp）不作为主模型出现在预设里
        self._models = [item for item in indexed if item.get("role", "model") == "model"]
        ids = [preset["id"] for preset in self.cfg.presets]
        if self.current_id not in ids:
            self.current_id = ids[0] if ids else None
        self._fill_list()
        self._build_editor()

    def refresh_installs(self) -> None:
        self._build_editor()

    def refresh_models(self) -> None:
        self.refresh()

    def _fill_list(self) -> None:
        self._suppress = True
        child = self.listbox.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self.listbox.remove(child)
            child = nxt
        self._row_by_id = {}
        for preset in self.cfg.presets:
            row = Adw.ActionRow(title=preset.get("name", "未命名"), subtitle=self._subtitle(preset))
            row.set_activatable(True)
            self._row_by_id[preset["id"]] = row
            self.listbox.append(row)
            if preset["id"] == self.current_id:
                self.listbox.select_row(row)
        self._suppress = False

    def _subtitle(self, preset: dict) -> str:
        install = self.cfg.get("installs", preset.get("install_id"))
        parts = ["服务" if preset.get("mode") != "cli" else "命令行"]
        if install:
            parts.append(install.get("name", ""))
        model = preset.get("model", "")
        if model:
            parts.append(Path(model).stem)
        return " · ".join(parts)

    def _on_row_selected(self, _listing, row) -> None:
        if self._suppress or row is None:
            return
        preset_id = None
        for candidate_id, candidate_row in self._row_by_id.items():
            if candidate_row is row:
                preset_id = candidate_id
                break
        if preset_id and preset_id != self.current_id:
            self.current_id = preset_id
            self._build_editor()

    # -- 编辑器 -------------------------------------------------------
    def _build_editor(self) -> None:
        _clear(self.editor_box)
        self._compat_rows = []
        preset = self.cfg.get("presets", self.current_id)
        self.preset = preset
        if not preset:
            status = Adw.StatusPage(
                icon_name="document-new-symbolic",
                title="还没有预设",
                description="预设 = 版本 + 模型 + 一组运行参数，保存后可一键启动。",
            )
            status.set_child(
                widgets.center(widgets.button("新建预设", css="suggested-action", on_click=self._new_preset))
            )
            self.editor_box.append(status)
            self._update_usage()
            return

        box = widgets.page_box()
        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        head.append(widgets.label(preset.get("name", "未命名"), "title-2"))
        head.append(widgets.spacer())
        head.append(
            widgets.button(
                "复制命令",
                icon="edit-copy-symbolic",
                css="flat",
                on_click=self._copy_command,
            )
        )
        head.append(
            widgets.button(
                icon="user-trash-symbolic",
                css="flat",
                tooltip="删除预设",
                on_click=self._delete_preset,
            )
        )
        head.append(
            widgets.button(
                "启动",
                icon="media-playback-start-symbolic",
                css="suggested-action",
                on_click=self._start,
            )
        )
        box.append(head)

        box.append(self._basics_group(preset))
        mode = preset.get("mode", "server")
        for group in presets.groups():
            if group["id"] == "spec":
                box.append(self._spec_group(preset))
                continue
            items = [item for item in presets.specs_for_mode(mode) if item.get("group") == group["id"]]
            if not items:
                continue
            pref_group = Adw.PreferencesGroup(title=group["title"])
            for item in items:
                pref_group.add(self._spec_row(item, preset))
            if group["id"] == "attention":
                install = self.cfg.get("installs", preset.get("install_id"))
                for rule in presets.load_compat():
                    backends = rule.get("backends")
                    if backends and install and install.get("backend") not in backends:
                        continue
                    warn = Adw.ActionRow(
                        title=rule.get("title", "已知问题"),
                        subtitle=rule.get("detail", ""),
                    )
                    warn.set_subtitle_lines(4)
                    warn.add_prefix(widgets.pill("已知问题", "warn"))
                    warn.set_visible(False)
                    pref_group.add(warn)
                    self._compat_rows.append((warn, rule))
            box.append(pref_group)

        extra = Adw.PreferencesGroup(title="高级")
        extra_row, _ = widgets.entry_row(
            "原始参数",
            "追加到命令行末尾，例如 --no-mmap；会原样传给 llama.cpp",
            preset.get("extra_args", ""),
            lambda text: self._set_extra(text),
            placeholder="--foo bar",
            width=340,
        )
        extra.add(extra_row)
        box.append(extra)

        box.append(widgets.label("启动命令预览", "heading"))
        self.preview_view = Gtk.TextView(editable=False, cursor_visible=False)
        self.preview_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.preview_view.add_css_class("mono")
        self.preview_view.set_top_margin(8)
        self.preview_view.set_bottom_margin(8)
        self.preview_view.set_left_margin(8)
        self.preview_view.set_right_margin(8)
        self.preview_buffer = self.preview_view.get_buffer()
        preview_scroller = Gtk.ScrolledWindow()
        preview_scroller.set_child(self.preview_view)
        preview_scroller.set_min_content_height(96)
        preview_scroller.add_css_class("preview")
        box.append(preview_scroller)

        self.editor_box.append(box)
        self._update_compat_rows()
        self._update_preview()
        self._update_usage()

    def _basics_group(self, preset: dict) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(title="基本")
        name_row, _ = widgets.entry_row(
            "名称",
            "面板内显示的名字",
            preset.get("name", ""),
            lambda text: self._set_name(text),
        )
        group.add(name_row)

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
            row, _ = widgets.combo_row("版本", "使用哪套编译产物", labels, index, self._set_install_index)
            group.add(row)
        else:
            group.add(widgets.row("版本", "还没有可用版本，先去仓库页编译或导入一个"))

        mode_index = 1 if preset.get("mode") == "cli" else 0
        row, _ = widgets.combo_row(
            "模式",
            "服务模式会启动 llama-server",
            ["服务 (llama-server)", "命令行 (llama-cli)"],
            mode_index,
            self._set_mode_index,
        )
        group.add(row)

        self._model_options = [None, *self._models]
        labels = ["（未选择）"]
        selected = 0
        for position, model in enumerate(self._models, start=1):
            labels.append(f"{model['name']}  ·  {model.get('quant', '')}")
            if model["path"] == preset.get("model"):
                selected = position
        row, _ = widgets.combo_row("模型", "来自「模型」页扫描结果", labels, selected, self._set_model_index)
        group.add(row)

        self._mmproj_combo, _ = widgets.combo_row(
            "mmproj", "多模态投影文件，通常自动带出", ["（无）"], 0, self._set_mmproj_index
        )
        group.add(self._mmproj_combo)
        self._populate_mmproj(preset)
        return group

    def _populate_mmproj(self, preset: dict) -> None:
        paths: list[str] = []
        for model in self._models:
            candidate = model.get("mmproj")
            if candidate and candidate not in paths:
                paths.append(candidate)
        if preset.get("mmproj") and preset["mmproj"] not in paths:
            paths.insert(0, preset["mmproj"])
        self._mmproj_paths = paths
        self._suppress = True
        self._mmproj_combo.set_model(Gtk.StringList.new(["（无）"] + [Path(path).name for path in paths]))
        index = 0
        if preset.get("mmproj") in paths:
            index = paths.index(preset["mmproj"]) + 1
        self._mmproj_combo.set_selected(index)
        self._suppress = False

    def _spec_row(self, item: dict, preset: dict) -> Adw.PreferencesRow:
        params = preset.setdefault("params", {})
        spec_id = item["id"]
        kind = item.get("type")
        value = params.get(spec_id, item.get("default"))
        help_text = item.get("help", "")

        def store(new_value, _id=spec_id):
            preset["params"][_id] = new_value
            self._touch()

        if kind == "switch":
            row, _control = widgets.switch_row(
                item["label"], help_text, bool(value), lambda state: store(bool(state))
            )
            return row
        if kind == "int":
            number = int(value) if value not in (None, "") else int(item.get("default", 0))
            row, _control = widgets.spin_row(
                item["label"],
                help_text,
                number,
                float(item.get("min", 0)),
                float(item.get("max", 100000)),
                float(item.get("step", 1)),
                0,
                lambda new: store(int(new)),
            )
            return row
        if kind == "float":
            number = float(value) if value not in (None, "") else float(item.get("default", 0))
            digits = int(item.get("digits", 2))
            row, _control = widgets.spin_row(
                item["label"],
                help_text,
                number,
                float(item.get("min", 0)),
                float(item.get("max", 10)),
                float(item.get("step", 0.05)),
                digits,
                lambda new: store(round(float(new), digits)),
            )
            return row
        if kind in ("enum", "tri"):
            options = item.get("options") or ["on", "off", "auto"]
            try:
                index = options.index(str(value))
            except ValueError:
                index = 0
            row, _control = widgets.combo_row(
                item["label"], help_text, options, index, lambda new: store(options[new])
            )
            return row
        row, _control = widgets.entry_row(
            item["label"],
            help_text,
            str(value or ""),
            lambda text: store(text),
            password=bool(item.get("secret")),
        )
        return row

    # -- 投机解码 -----------------------------------------------------
    def _spec_group(self, preset: dict) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(
            title="投机解码", description="根据所选模型自动识别可用的解码器，只显示对应的参数"
        )
        params = preset.setdefault("params", {})
        model = self._model_by_path.get(preset.get("model", ""))
        caps = presets.spec_capabilities(model)
        self._spec_caps = caps

        tags = []
        if caps["mtp_builtin"]:
            layers = caps.get("nextn_layers")
            tags.append("MTP 主模型内置" + (f"（nextn {layers} 层）" if layers else ""))
        for path in caps["mtp_drafts"]:
            tags.append("MTP 草稿：" + Path(path).name)
        for path in caps["dflash_drafts"]:
            variant = (self._model_by_path.get(path) or {}).get("dflash_variant")
            prefix = "DFlash2 草稿：" if variant == "dflash2" else "DFlash 草稿："
            tags.append(prefix + Path(path).name)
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
            info_sub = "主模型没有 nextn.eh_proj 张量，同来源里也没有配套的 DFlash / DFlash2 / MTP 草稿模型。"
        info_row = Adw.ActionRow(title=info_title, subtitle=info_sub)
        info_row.set_tooltip_text(info_sub)
        group.add(info_row)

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
            if not caps["known"] and current in presets.SPEC_TYPES:
                # 模型索引暂时不可用时，保留用户已保存的设置，避免静默丢失
                options.append((current, f"{current}（已保存，模型尚未扫描）"))
                ids.append(current)
            else:
                current = "none"
                params["spec_type"] = "none"
                params["spec_draft_model"] = ""
                ids = [item[0] for item in options]
        self._spec_type_options = options
        type_row, _control = widgets.combo_row(
            "投机解码方式",
            "只列出当前模型可用的类型",
            [label for _, label in options],
            ids.index(current),
            self._on_spec_type_changed,
        )
        if len(options) == 1:
            type_row.set_sensitive(False)
        group.add(type_row)

        draft_row, _draft_control = widgets.combo_row(
            "草稿模型",
            "MTP 可选主模型内置头；DFlash 必须指定配套草稿模型",
            ["（无）"],
            0,
            self._on_spec_draft_changed,
        )
        self._spec_draft_combo = draft_row
        group.add(draft_row)
        self._populate_spec_draft(preset)

        self._spec_rows = []
        for item in presets.specs():
            if item.get("group") != "spec":
                continue
            row = self._spec_row(item, preset)
            allowed = set((item.get("when") or {}).get("spec_type", []))
            self._spec_rows.append((row, allowed))
            group.add(row)
        self._apply_spec_visibility(preset)
        return group

    def _populate_spec_draft(self, preset: dict) -> None:
        params = preset.setdefault("params", {})
        spec_type = str(params.get("spec_type") or "none")
        caps = getattr(self, "_spec_caps", {}) or {}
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
            if spec_type in presets.SPEC_TYPES and stored:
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
        self._spec_draft_combo.set_model(Gtk.StringList.new(labels))
        self._spec_draft_combo.set_selected(paths.index(current))
        self._suppress = False

    def _apply_spec_visibility(self, preset: dict) -> None:
        spec_type = str((preset.get("params") or {}).get("spec_type") or "none")
        for row, allowed in getattr(self, "_spec_rows", []):
            row.set_visible(spec_type in allowed)
        combo = getattr(self, "_spec_draft_combo", None)
        if combo is not None:
            combo.set_visible(spec_type in presets.SPEC_TYPES)

    def _on_spec_type_changed(self, index: int) -> None:
        if self._suppress or not self.preset:
            return
        options = getattr(self, "_spec_type_options", [])
        if not 0 <= index < len(options):
            return
        spec_type = options[index][0]
        params = self.preset.setdefault("params", {})
        params["spec_type"] = spec_type
        params["spec_draft_model"] = ""
        caps = getattr(self, "_spec_caps", {}) or {}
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
        paths = getattr(self, "_spec_draft_paths", [])
        if 0 <= index < len(paths):
            self.preset.setdefault("params", {})["spec_draft_model"] = paths[index]
            self._touch()

    def _rebuild_after_model_change(self) -> bool:
        if self.preset:
            self._build_editor()
        return False

    # -- 修改 ---------------------------------------------------------
    def _set_name(self, text: str) -> None:
        if not self.preset:
            return
        self.preset["name"] = text
        row = self._row_by_id.get(self.preset["id"])
        if row:
            row.set_title(text or "未命名")
            row.set_subtitle(self._subtitle(self.preset))
        self._touch()

    def _set_install_index(self, index: int) -> None:
        options = getattr(self, "_install_options", [])
        if self._suppress or not self.preset or index >= len(options):
            return
        self.preset["install_id"] = options[index]["id"]
        self._touch()

    def _set_mode_index(self, index: int) -> None:
        if self._suppress or not self.preset:
            return
        self.preset["mode"] = "cli" if index == 1 else "server"
        self._touch()
        self._build_editor()

    def _set_model_index(self, index: int) -> None:
        if self._suppress or not self.preset:
            return
        model = self._model_options[index] if index < len(self._model_options) else None
        self.preset["model"] = model["path"] if model else ""
        self.preset["mmproj"] = (model.get("mmproj") or "") if model else ""
        params = self.preset.setdefault("params", {})
        caps = presets.spec_capabilities(model)
        spec_type = str(params.get("spec_type") or "none")
        supported = caps["known"] or spec_type == "none"
        if supported and spec_type != "none":
            if spec_type == "draft-mtp" and not (caps["mtp_builtin"] or caps["mtp_drafts"]):
                params["spec_type"] = "none"
                params["spec_draft_model"] = ""
            elif spec_type == "draft-dflash" and not caps["dflash_drafts"]:
                params["spec_type"] = "none"
                params["spec_draft_model"] = ""
        self._touch()
        # 投机解码区域依赖模型能力，换模型后整块重建（避开当前组合框信号）
        GLib.idle_add(self._rebuild_after_model_change)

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

    def _update_compat_rows(self) -> None:
        if not self.preset:
            return
        install = self.cfg.get("installs", self.preset.get("install_id"))
        for row, rule in getattr(self, "_compat_rows", []):
            show = presets.compat_rule_matches(rule, self.preset, install)
            if row.get_visible() != show:
                row.set_visible(show)

    def _touch(self) -> None:
        self._update_compat_rows()
        self._update_preview()
        self._update_usage()
        if self._save_source:
            GLib.source_remove(self._save_source)
        self._save_source = GLib.timeout_add(500, self._flush)

    def _flush(self) -> bool:
        self._save_source = 0
        self.cfg.save()
        return False

    def _update_preview(self) -> None:
        if not self.preset or not hasattr(self, "preview_buffer"):
            return
        install = self.cfg.get("installs", self.preset.get("install_id"))
        text = presets.command_preview(self.preset, install)
        self.preview_buffer.set_text(text)

    # -- 操作 ---------------------------------------------------------
    def _copy_command(self) -> None:
        if not self.preset:
            return
        install = self.cfg.get("installs", self.preset.get("install_id"))
        text = presets.command_preview(self.preset, install)
        display = Gdk.Display.get_default()
        if display:
            display.get_clipboard().set(text)
            self.win.toast("命令已复制到剪贴板")

    def _start(self) -> None:
        if not self.preset:
            return
        install = self.cfg.get("installs", self.preset.get("install_id"))
        problems = presets.validate(self.preset, install)
        if problems:
            dialogs.alert(self.win, "还不能启动", "\n".join(problems), "warning")
            return
        warnings = presets.compat_warnings(self.preset, install)
        if warnings:
            dialogs.confirm(
                self.win,
                "参数组合有已知问题",
                "\n\n".join(warnings) + "\n\n仍然启动吗？",
                self._start_after_compat,
                accept_label="仍然启动",
            )
            return
        self._start_after_compat()

    def _start_after_compat(self) -> None:
        if not self.preset:
            return
        install = self.cfg.get("installs", self.preset.get("install_id"))
        unknown = presets.unknown_flags(self.preset, install)
        if unknown:
            dialogs.confirm(
                self.win,
                "当前版本可能不支持这些参数",
                "、".join(unknown) + "\n\n仍然尝试启动吗？",
                lambda: self.win.start_server(self.preset),
                accept_label="仍然启动",
            )
            return
        self.win.start_server(self.preset)

    def _new_preset(self) -> None:
        preset = presets.new_preset(f"预设 {len(self.cfg.presets) + 1}")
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

        def accept() -> None:
            self.cfg.remove("presets", preset["id"])
            self.cfg.save()
            if self.current_id == preset["id"]:
                self.current_id = self.cfg.presets[0]["id"] if self.cfg.presets else None
            self.refresh()
            self.win.toast("预设已删除")

        dialogs.confirm(
            self.win,
            f"删除预设「{preset.get('name')}」",
            "只会删除配置，不会删除模型或版本。",
            accept,
            accept_label="删除",
            destructive=True,
        )
