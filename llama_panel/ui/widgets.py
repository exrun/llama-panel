"""GTK 小工具：统一样式、行、卡片。"""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gtk, Pango  # noqa: E402


def label(text: str, css: str | None = None, wrap: bool = False, selectable: bool = False) -> Gtk.Label:
    widget = Gtk.Label(label=text, xalign=0.0)
    widget.set_wrap(wrap)
    if wrap:
        widget.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
    widget.set_selectable(selectable)
    if css:
        widget.add_css_class(css)
    return widget


def dim(text: str, wrap: bool = False, selectable: bool = False) -> Gtk.Label:
    return label(text, "dim-label", wrap=wrap, selectable=selectable)


def mono(text: str, selectable: bool = True, wrap: bool = True) -> Gtk.Label:
    return label(text, "mono", wrap=wrap, selectable=selectable)


def spacer() -> Gtk.Box:
    box = Gtk.Box()
    box.set_hexpand(True)
    return box


def center(widget: Gtk.Widget) -> Gtk.Widget:
    widget.set_halign(Gtk.Align.CENTER)
    return widget


def pill(text: str, kind: str = "neutral") -> Gtk.Label:
    widget = Gtk.Label(label=text)
    widget.add_css_class("pill")
    if kind:
        widget.add_css_class(kind)
    widget.set_valign(Gtk.Align.CENTER)
    return widget


def card(spacing: int = 10) -> Gtk.Box:
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=spacing)
    box.add_css_class("panel-card")
    return box


def page_box() -> Gtk.Box:
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
    box.set_margin_top(18)
    box.set_margin_bottom(18)
    box.set_margin_start(18)
    box.set_margin_end(18)
    return box


def scrolled(child: Gtk.Widget) -> Gtk.ScrolledWindow:
    window = Gtk.ScrolledWindow()
    window.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    window.set_child(child)
    window.set_vexpand(True)
    window.set_hexpand(True)
    return window


def page_header(title: str, subtitle: str = "", actions: list | None = None) -> Gtk.Box:
    box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
    text.append(label(title, "title-2"))
    if subtitle:
        text.append(dim(subtitle))
    box.append(text)
    box.append(spacer())
    for action in actions or []:
        box.append(action)
    return box


def button(
    text: str | None = None,
    icon: str | None = None,
    css: str | None = None,
    on_click=None,
    tooltip: str | None = None,
) -> Gtk.Button:
    widget = Gtk.Button()
    if text and icon:
        widget.set_child(Adw.ButtonContent(label=text, icon_name=icon))
    elif text:
        widget.set_label(text)
    elif icon:
        widget.set_icon_name(icon)
    if css:
        widget.add_css_class(css)
    if tooltip:
        widget.set_tooltip_text(tooltip)
    if on_click:
        widget.connect("clicked", lambda *_: on_click())
    widget.set_valign(Gtk.Align.CENTER)
    return widget


def row(title: str, subtitle: str = "", suffix=None, prefix=None, css: str | None = None) -> Adw.ActionRow:
    widget = Adw.ActionRow(title=title)
    if subtitle:
        widget.set_subtitle(subtitle)
    if prefix is not None:
        widget.add_prefix(prefix)
    if suffix is not None:
        widget.add_suffix(suffix)
    widget.set_activatable(False)
    if css:
        widget.add_css_class(css)
    return widget


def switch_row(title: str, subtitle: str, value: bool, on_change=None) -> tuple[Adw.ActionRow, Gtk.Switch]:
    control = Gtk.Switch(active=bool(value), valign=Gtk.Align.CENTER)
    if on_change:
        control.connect("state-set", lambda widget, state: (on_change(bool(state)), False)[1])
    container = row(title, subtitle, suffix=control)
    container.set_activatable_widget(control)
    return container, control


def entry_row(
    title: str,
    subtitle: str,
    value: str,
    on_change=None,
    placeholder: str = "",
    password: bool = False,
    width: int = 260,
) -> tuple[Adw.ActionRow, Gtk.Entry]:
    control = Gtk.Entry(text=value or "", placeholder_text=placeholder)
    control.set_valign(Gtk.Align.CENTER)
    control.set_width_chars(24)
    control.set_max_width_chars(60)
    control.set_size_request(width, -1)
    control.set_visibility(not password)
    if on_change:
        control.connect("changed", lambda widget: on_change(widget.get_text()))
    container = row(title, subtitle, suffix=control)
    return container, control


def spin_row(
    title: str,
    subtitle: str,
    value: float,
    lower: float,
    upper: float,
    step: float = 1,
    digits: int = 0,
    on_change=None,
) -> tuple[Adw.ActionRow, Gtk.SpinButton]:
    control = Gtk.SpinButton.new_with_range(lower, upper, step)
    control.set_digits(digits)
    control.set_value(value)
    control.set_valign(Gtk.Align.CENTER)
    control.set_numeric(True)
    if on_change:
        control.connect("value-changed", lambda widget: on_change(widget.get_value()))
    return row(title, subtitle, suffix=control), control


def combo_row(
    title: str,
    subtitle: str,
    options: list[str],
    index: int,
    on_change=None,
) -> tuple[Adw.ComboRow, Adw.ComboRow]:
    control = Adw.ComboRow(title=title)
    if subtitle:
        control.set_subtitle(subtitle)
    control.set_model(Gtk.StringList.new(options))
    control.set_selected(max(0, min(index, len(options) - 1)))
    if on_change:
        control.connect("notify::selected", lambda widget, _pspec: on_change(widget.get_selected()))
    return control, control


def listbox() -> Gtk.ListBox:
    widget = Gtk.ListBox()
    widget.add_css_class("boxed-list")
    widget.set_selection_mode(Gtk.SelectionMode.NONE)
    return widget


def toast_target(window) -> None:
    pass
