"""对话框与文件选择。"""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Gtk  # noqa: E402

# 对话框必须持有强引用：PyGObject 的局部变量在函数返回后会被回收，
# Gtk.FileChooserNative（原生对话框）会立刻消失，表现为「闪一下就没反应」。
_ACTIVE: set = set()


def hold(obj) -> None:
    if _ACTIVE is not None:
        _ACTIVE.add(obj)


def release(obj) -> None:
    # 退出时模块全局可能已被清空，忽略即可
    if _ACTIVE is not None:
        _ACTIVE.discard(obj)


def alert(parent, heading: str, body: str = "", level: str = "info") -> None:
    dialog = Gtk.MessageDialog(
        transient_for=parent,
        modal=True,
        text=heading,
        secondary_text=body or None,
    )
    if level == "error":
        dialog.set_message_type(Gtk.MessageType.ERROR)
    elif level == "warning":
        dialog.set_message_type(Gtk.MessageType.WARNING)
    dialog.add_button("关闭", Gtk.ResponseType.CLOSE)
    hold(dialog)

    def on_response(widget, _response):
        release(widget)
        widget.destroy()

    dialog.connect("response", on_response)
    dialog.connect("destroy", lambda widget: release(widget))
    dialog.present()


def confirm(
    parent,
    heading: str,
    body: str,
    on_accept,
    accept_label: str = "确定",
    destructive: bool = False,
) -> None:
    dialog = Gtk.MessageDialog(
        transient_for=parent,
        modal=True,
        text=heading,
        secondary_text=body or None,
    )
    dialog.add_button("取消", Gtk.ResponseType.CANCEL)
    dialog.add_button(accept_label, Gtk.ResponseType.OK)
    dialog.set_default_response(Gtk.ResponseType.CANCEL)
    if destructive:
        button = dialog.get_widget_for_response(Gtk.ResponseType.OK)
        if button:
            button.add_css_class("destructive-action")

    def on_response(widget, response):
        release(widget)
        widget.destroy()
        if response == Gtk.ResponseType.OK:
            on_accept()

    hold(dialog)
    dialog.connect("response", on_response)
    dialog.connect("destroy", lambda widget: release(widget))
    dialog.present()


def choose_folder(parent, title: str, on_choose, accept_label: str = "选择") -> None:
    chooser = Gtk.FileChooserNative(
        transient_for=parent,
        title=title,
        action=Gtk.FileChooserAction.SELECT_FOLDER,
        accept_label=accept_label,
        cancel_label="取消",
    )
    hold(chooser)

    def on_response(widget, response):
        file = widget.get_file() if response == Gtk.ResponseType.ACCEPT else None
        release(widget)
        widget.destroy()
        if file and file.get_path():
            on_choose(file.get_path())

    chooser.connect("response", on_response)
    chooser.show()


def log_dialog(parent, title: str, lines: list[str], width: int = 980, height: int = 620) -> None:
    window = Gtk.Window(
        transient_for=parent,
        modal=True,
        title=title,
        default_width=width,
        default_height=height,
    )
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    header = Gtk.HeaderBar()
    close = Gtk.Button(label="关闭")
    close.connect("clicked", lambda *_: window.destroy())
    header.pack_end(close)
    box.append(header)
    view = Gtk.TextView(editable=False, cursor_visible=False)
    view.add_css_class("log-view")
    view.set_monospace(True)
    view.get_buffer().set_text("\n".join(lines[-4000:]))
    scroller = Gtk.ScrolledWindow()
    scroller.set_child(view)
    scroller.set_vexpand(True)
    box.append(scroller)
    window.set_child(box)
    hold(window)
    window.connect("destroy", lambda widget: release(widget))
    window.present()


def choose_ref(parent, repo: dict, tags: list[dict], on_accept) -> None:
    dialog = Gtk.Dialog(transient_for=parent, modal=True, title="切换版本")
    dialog.add_button("取消", Gtk.ResponseType.CANCEL)
    dialog.add_button("切换", Gtk.ResponseType.OK)
    dialog.set_default_size(460, 260)

    area = dialog.get_content_area()
    area.set_spacing(10)
    area.set_margin_top(16)
    area.set_margin_bottom(16)
    area.set_margin_start(16)
    area.set_margin_end(16)

    area.append(Gtk.Label(label="最近的 tag（按时间排序）", xalign=0))
    options = [f"{tag['name']}  ·  {tag['date']}" for tag in tags] or ["（没有 tag）"]
    dropdown = Gtk.DropDown(model=Gtk.StringList.new(options))
    dropdown.set_selected(0)
    area.append(dropdown)

    area.append(Gtk.Label(label="或者直接填 branch / tag / commit", xalign=0))
    entry = Gtk.Entry(placeholder_text="例如 b12518 或 9aeaa88")
    area.append(entry)

    def on_response(widget, response):
        ref = ""
        if response == Gtk.ResponseType.OK:
            ref = entry.get_text().strip()
            if not ref and tags:
                ref = tags[dropdown.get_selected()]["name"]
        release(widget)
        widget.destroy()
        if ref:
            on_accept(ref)

    hold(dialog)
    dialog.connect("response", on_response)
    dialog.connect("destroy", lambda widget: release(widget))
    dialog.present()
