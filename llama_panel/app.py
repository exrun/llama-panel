"""Application entry point (Qt / PySide6)."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

from . import __app_id__, __version__

SINGLE_INSTANCE_NAME = "llama-panel-single"
_SINGLE_SERVER = None


def _parse_args(args: list[str]) -> dict:
    result = {"version": False, "page": None, "start": None, "selftest": False, "out": None}
    index = 0
    while index < len(args):
        arg = args[index]
        if arg == "--version":
            result["version"] = True
            index += 1
        elif arg == "--selftest":
            result["selftest"] = True
            index += 1
        elif arg in ("--page", "--start", "--out") and index + 1 < len(args):
            result[arg[2:]] = args[index + 1]
            index += 2
        else:
            index += 1
    return result


def _forward_to_existing(command: str) -> bool:
    from PySide6.QtNetwork import QLocalSocket

    socket = QLocalSocket()
    socket.connectToServer(SINGLE_INSTANCE_NAME)
    if not socket.waitForConnected(200):
        return False
    socket.write(command.encode("utf-8"))
    socket.flush()
    socket.waitForBytesWritten(500)
    socket.disconnectFromServer()
    return True


def _start_single_instance_server(win) -> object | None:
    from PySide6.QtNetwork import QLocalServer

    server = QLocalServer()
    QLocalServer.removeServer(SINGLE_INSTANCE_NAME)
    if not server.listen(SINGLE_INSTANCE_NAME):
        return None

    def on_connection() -> None:
        while server.hasPendingConnections():
            connection = server.nextPendingConnection()
            if connection.waitForReadyRead(300):
                command = bytes(connection.readAll()).decode("utf-8", "replace").strip()
                win.handle_command(command)
            connection.disconnectFromServer()

    server.newConnection.connect(on_connection)
    return server


def _run_selftest(app, win, out_dir: str | None) -> int:
    target = Path(out_dir) if out_dir else Path("selftest-out")
    target.mkdir(parents=True, exist_ok=True)
    report = {"version": __version__, "pages": []}
    for name in ("repos", "environment", "installs", "models", "presets", "run"):
        win.show_page(name)
        for _ in range(6):
            app.processEvents()
        pixmap = win.grab()
        pixmap.save(str(target / f"{name}.png"))
        report["pages"].append({"name": name, "width": pixmap.width(), "height": pixmap.height()})
    (target / "selftest.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    win.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    global _SINGLE_SERVER
    args = _parse_args(list(argv if argv is not None else sys.argv))
    if args["version"]:
        if sys.stdout is not None:
            print(f"llama-panel {__version__}")
        return 0

    from PySide6.QtCore import QTimer
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication

    from .platform import current as current_platform
    from .services import detect
    from .services.config import Config
    from .ui_qt import theme
    from .ui_qt.window import MainWindow

    qt_argv = [sys.argv[0] if sys.argv else "llama-panel"]
    app = QApplication.instance() or QApplication(qt_argv)
    app.setApplicationName("llama-panel")
    app.setApplicationDisplayName("llama.cpp 面板")
    app.setDesktopFileName(__app_id__)
    theme.apply_font(app, current_platform().key)

    if not args["selftest"]:
        command = ""
        if args["page"]:
            command = f"page:{args['page']}"
        elif args["start"]:
            command = f"start:{args['start']}"
        try:
            if _forward_to_existing(command):
                return 0
        except Exception:  # noqa: BLE001 - never fail to start because of single-instance probing
            pass

    cfg = Config()
    theme_setting = os.environ.get("LLAMA_PANEL_THEME") or cfg.settings.get("theme", "system")
    dark = theme.pick_dark(app, theme_setting)
    colors = theme.DARK if dark else theme.LIGHT
    app.setStyle("Fusion")
    theme.apply_palette(app, colors)
    app.setStyleSheet(theme.build_qss(colors))
    icon_path = Path(__file__).parent / "assets" / "icon.png"
    if icon_path.exists():
        app.setWindowIcon(QIcon(str(icon_path)))

    info = detect.detect()
    win = MainWindow(app, cfg, info)
    if not args["selftest"]:
        try:
            _SINGLE_SERVER = _start_single_instance_server(win)
        except Exception:  # noqa: BLE001
            _SINGLE_SERVER = None

    win.show()
    if args["page"]:
        win.show_page(args["page"])
    if not args["selftest"]:
        QTimer.singleShot(400, win.environment_check_on_startup)
    if args["selftest"]:
        if args["start"]:
            win.start_preset_by_name(args["start"])
            deadline = time.monotonic() + 120
            while time.monotonic() < deadline:
                app.processEvents()
                server = win.server
                if server is not None and server.state in ("ready", "error", "stopped"):
                    break
                time.sleep(0.05)
            for _ in range(20):
                app.processEvents()
                time.sleep(0.02)
        return _run_selftest(app, win, args["out"])
    if args["start"]:
        QTimer.singleShot(200, lambda: win.start_preset_by_name(args["start"] or ""))
    for warning in cfg.warnings:
        win.toast(warning)
    cfg.warnings.clear()
    return app.exec()
