"""应用入口。"""

from __future__ import annotations

import sys
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from . import __app_id__, __version__  # noqa: E402
from .platform import current as current_platform  # noqa: E402
from .services import detect  # noqa: E402
from .services.config import Config  # noqa: E402
from .ui import selftest  # noqa: E402
from .ui.window import MainWindow  # noqa: E402


class Application(Adw.Application):
    def __init__(self, cfg: Config, initial_page: str | None = None, start_preset: str | None = None):
        super().__init__(application_id=__app_id__, flags=Gio.ApplicationFlags.FLAGS_NONE)
        self.cfg = cfg
        self.info: dict = {}
        self.window: MainWindow | None = None
        self.initial_page = initial_page
        self.start_preset = start_preset
        self._started = False
        self.connect("startup", self._on_startup)
        self.connect("activate", self._on_activate)

    def _on_startup(self, _app) -> None:
        GLib.set_prgname("llama-panel")
        GLib.set_application_name("llama.cpp 面板")
        selftest.check()
        provider = Gtk.CssProvider()
        css_path = Path(__file__).parent / "ui" / "app.css"
        provider.load_from_path(str(css_path))
        display = Gdk.Display.get_default()
        if display is not None:
            Gtk.StyleContext.add_provider_for_display(
                display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )
        self.info = detect.detect()
        scheme = self.cfg.settings.get("theme", "system")
        manager = Adw.StyleManager.get_default()
        manager.set_color_scheme(
            {
                "light": Adw.ColorScheme.FORCE_LIGHT,
                "dark": Adw.ColorScheme.FORCE_DARK,
            }.get(scheme, Adw.ColorScheme.DEFAULT)
        )
        current_platform().register_signals(GLib, self._on_signal)

    def _on_signal(self, *_args) -> bool:
        # 终端 Ctrl-C / kill 时也走正常关闭流程，确保子进程 llama-server 被停掉。
        if self.window is not None:
            self.window.close()
        else:
            self.quit()
        return True

    def _on_activate(self, _app) -> None:
        if self.window is None:
            self.window = MainWindow(self)
        self.window.present()
        if self.initial_page and self.initial_page in self.window.pages:
            self.window.stack.set_visible_child_name(self.initial_page)
        if self.start_preset and not self._started:
            self._started = True
            GLib.idle_add(self._start_preset)
        for warning in self.cfg.warnings:
            self.window.toast(warning)
        self.cfg.warnings.clear()

    def _start_preset(self) -> bool:
        wanted = self.start_preset or ""
        for preset in self.cfg.presets:
            if preset.get("id") == wanted or preset.get("name") == wanted:
                if self.window:
                    self.window.start_server(preset)
                return False
        if self.window:
            self.window.toast(f"找不到预设：{wanted}")
        return False


def main(argv: list[str] | None = None) -> int:
    args = list(argv if argv is not None else sys.argv)
    if "--version" in args:
        print(f"llama-panel {__version__}")
        return 0
    page = None
    start = None
    for flag in ("--page", "--start"):
        if flag in args:
            index = args.index(flag)
            if index + 1 < len(args):
                if flag == "--page":
                    page = args[index + 1]
                else:
                    start = args[index + 1]
                del args[index : index + 2]
    cfg = Config()
    app = Application(cfg, initial_page=page, start_preset=start)
    return app.run(args)
