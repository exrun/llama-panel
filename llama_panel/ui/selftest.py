"""GTK 控件自检：缺控件时给出明确报错，而不是运行时崩溃。"""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gtk  # noqa: E402

REQUIRED_GTK = [
    "ApplicationWindow",
    "Box",
    "Button",
    "Dialog",
    "DropDown",
    "FileChooserNative",
    "HeaderBar",
    "Label",
    "ListBox",
    "MessageDialog",
    "Paned",
    "ProgressBar",
    "Revealer",
    "ScrolledWindow",
    "SearchEntry",
    "Separator",
    "SpinButton",
    "Spinner",
    "Stack",
    "StackSidebar",
    "Switch",
    "TextView",
    "AboutDialog",
]

REQUIRED_ADW = [
    "ApplicationWindow",
    "ActionRow",
    "ButtonContent",
    "ComboRow",
    "HeaderBar",
    "PreferencesGroup",
    "StatusPage",
    "Toast",
    "ToastOverlay",
    "WindowTitle",
]


def check() -> None:
    missing = [f"Gtk.{name}" for name in REQUIRED_GTK if not hasattr(Gtk, name)]
    missing += [f"Adw.{name}" for name in REQUIRED_ADW if not hasattr(Adw, name)]
    if missing:
        raise RuntimeError(
            "当前系统的 GTK / libadwaita 版本太旧，缺少控件：\n  "
            + "\n  ".join(missing)
            + "\n需要 GTK >= 4.6 与 libadwaita >= 1.1。"
        )
