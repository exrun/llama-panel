from __future__ import annotations

import os
import sys
import textwrap
import time
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")

from gguf_util import write_gguf  # noqa: E402

from llama_panel.services import config, models  # noqa: E402
from llama_panel.services import presets as presets_service  # noqa: E402
from llama_panel.ui_qt import theme  # noqa: E402

INFO = {
    "platform": "linux",
    "gpus": [],
    "rocm": {},
    "cuda": {},
    "vulkan": {"available": False},
    "cpu": {"model": "test", "threads": 4, "mem_gib": 16},
    "tools": {},
    "disk_free_gib": 50,
}


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    app.setStyle("Fusion")
    theme.apply_palette(app, theme.DARK)
    app.setStyleSheet(theme.build_qss(theme.DARK))
    yield app


def _pump(app, condition=None, timeout: float = 10.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        app.processEvents()
        if condition is not None and condition():
            return True
        time.sleep(0.02)
    app.processEvents()
    return condition() if condition is not None else True


def _make_cfg(tmp_path: Path):
    cfg = config.Config()
    src = tmp_path / "models"
    src.mkdir()
    write_gguf(src / "Demo-7B-Q4_K_M.gguf", block_count=2)
    write_gguf(src / "mmproj-Demo-7B-Q4_K_M.gguf", arch="clip", block_count=1)
    write_gguf(src / "dflash-Demo-7B-Q4_K_M.gguf", arch="dflash", block_count=2)
    write_gguf(
        src / "Qwen-MTP-Q4_K_M.gguf",
        arch="demoqwen",
        block_count=3,
        tensors=[
            "blk.0.attn_q.weight",
            "blk.1.attn_q.weight",
            "blk.2.nextn.eh_proj.weight",
            "output.weight",
        ],
    )
    cfg.insert(
        "model_sources",
        {"id": "ms_1", "name": "Test", "path": str(src), "enabled": True, "count": 0},
    )
    from llama_panel.platform import current as current_platform

    suffix = current_platform().exe_suffix()
    bindir = tmp_path / "install"
    bindir.mkdir()
    for name in ("llama-server", "llama-cli"):
        target = bindir / (name + suffix)
        target.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        target.chmod(0o755)
    cfg.insert(
        "installs",
        {
            "id": "in_1",
            "name": "Test install",
            "kind": "imported",
            "path": str(bindir),
            "bindir": str(bindir),
            "backend": "hip",
            "created_at": "2026-12-30T00:00:00",
            "managed": False,
        },
    )
    cfg.settings["default_install"] = "in_1"
    models.scan_all(cfg)
    preset = presets_service.new_preset("DFlash preset")
    preset["install_id"] = "in_1"
    preset["model"] = str(src / "Demo-7B-Q4_K_M.gguf")
    preset["mmproj"] = str(src / "mmproj-Demo-7B-Q4_K_M.gguf")
    preset["params"].update(
        {
            "spec_type": "draft-dflash",
            "spec_draft_model": str(src / "dflash-Demo-7B-Q4_K_M.gguf"),
            "kv_type_k": "q4_0",
            "kv_type_v": "q4_0",
            "port": 18321,
        }
    )
    cfg.insert("presets", preset)
    cfg.save()
    return cfg, src, bindir


def _make_window(qapp, cfg):
    from llama_panel.ui_qt.window import MainWindow

    win = MainWindow(None, cfg, INFO)
    win.show()
    qapp.processEvents()
    return win


def _collect_texts(widget) -> list[str]:
    from PySide6.QtWidgets import QLabel, QPushButton

    texts = []
    for child in widget.findChildren(QLabel):
        if child.text():
            texts.append(child.text())
    for child in widget.findChildren(QPushButton):
        if child.text():
            texts.append(child.text())
    return texts


def test_all_pages_render(qapp, tmp_path):
    cfg, *_ = _make_cfg(tmp_path)
    win = _make_window(qapp, cfg)
    try:
        for key in ("installs", "repos", "models", "presets", "run"):
            win.show_page(key)
            _pump(qapp, timeout=0.1)
            assert win.stack.currentWidget() is win.pages[key]
        # offscreen render works for every page
        for key in ("repos", "models", "presets", "run"):
            win.show_page(key)
            _pump(qapp, timeout=0.1)
            pixmap = win.grab()
            assert pixmap.width() > 500 and pixmap.height() > 400
    finally:
        win.close()


def test_presets_spec_section_and_preview(qapp, tmp_path):
    cfg, _src, _bindir = _make_cfg(tmp_path)
    win = _make_window(qapp, cfg)
    win.show_page("presets")
    _pump(qapp, timeout=0.1)
    try:
        page = win.pages["presets"]
        assert page.preset is not None
        labels = [label for _id, label in page._spec_type_options]
        assert any("DFlash" in label for label in labels)
        visible = [row for row, allowed in page._spec_rows if row.isVisible()]
        assert visible
        preview = page._preview_view.toPlainText()
        assert "--spec-type draft-dflash" in preview
        assert "-md " in preview
        assert "--spec-draft-p-min" in preview
        # compat rows show up for hip + q4_0/q4_0
        compat_visible = [warn for warn, _rule in page._compat_rows if warn.isVisible()]
        assert compat_visible

        # switch to "关闭"
        page._on_spec_type_changed(0)
        _pump(qapp, timeout=0.05)
        assert page.preset["params"]["spec_type"] == "none"
        preview = page._preview_view.toPlainText()
        assert "--spec-type" not in preview
        assert not any(row.isVisible() for row, _allowed in page._spec_rows)

        # switch back to DFlash -> draft model restored
        page._on_spec_type_changed(1)
        _pump(qapp, timeout=0.05)
        assert page.preset["params"]["spec_type"] == "draft-dflash"
        assert page.preset["params"]["spec_draft_model"].endswith("dflash-Demo-7B-Q4_K_M.gguf")
        assert "--spec-type draft-dflash" in page._preview_view.toPlainText()

        # switching to the MTP model resets the incompatible DFlash selection
        qwen_index = next(
            index
            for index, model in enumerate(page._model_options)
            if model and model["name"].startswith("Qwen-MTP")
        )
        page._set_model_index(qwen_index)
        _pump(qapp, timeout=0.3)
        assert page.preset["params"]["spec_type"] == "none"
        labels = [label for _id, label in page._spec_type_options]
        assert any("MTP" in label for label in labels)
        assert not any("DFlash" in label for label in labels)
    finally:
        win.close()


@pytest.mark.skipif(sys.platform == "win32", reason="fake llama-server is a POSIX shell script")
def test_run_page_start_stop_restart(qapp, tmp_path, monkeypatch):
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("no_proxy", "")
    cfg, _src, _bindir = _make_cfg(tmp_path)
    port = 18322
    fake_server = tmp_path / "fake_server.py"
    fake_server.write_text(
        textwrap.dedent(
            """
            import http.server, signal, socketserver, sys, threading

            class FastHTTPServer(http.server.ThreadingHTTPServer):
                # Skip socket.getfqdn() in server_bind(), which can stall on macOS CI.
                def server_bind(self):
                    socketserver.TCPServer.server_bind(self)
                    self.server_name = "127.0.0.1"
                    self.server_port = self.server_address[1]

            class Handler(http.server.BaseHTTPRequestHandler):
                def do_GET(self):
                    self.send_response(200 if self.path == "/health" else 404)
                    self.end_headers()
                    if self.path == "/health":
                        self.wfile.write(b'{"status":"ok"}')
                def log_message(self, *args):
                    pass

            server = FastHTTPServer(("127.0.0.1", int(sys.argv[1])), Handler)
            def stop(*_args):
                threading.Thread(target=server.shutdown, daemon=True).start()
            signal.signal(signal.SIGINT, stop)
            signal.signal(signal.SIGTERM, stop)
            print("listening", flush=True)
            server.serve_forever()
            server.server_close()
            """
        ),
        encoding="utf-8",
    )
    from llama_panel.platform import current as current_platform

    bindir = Path(cfg.installs[0]["bindir"])
    script = bindir / ("llama-server" + current_platform().exe_suffix())
    script.write_text(
        "#!/bin/sh\n"
        'port=8080\nprev=""\n'
        'for a in "$@"; do if [ "$prev" = "--port" ]; then port=$a; fi; prev=$a; done\n'
        f'exec "{sys.executable}" "{fake_server}" "$port"\n',
        encoding="utf-8",
    )
    script.chmod(0o755)
    cfg.presets[0]["params"]["port"] = port
    cfg.save()

    win = _make_window(qapp, cfg)
    try:
        preset = win.cfg.presets[0]
        win.start_server(preset)
        ready = _pump(qapp, lambda: win.server is not None and win.server.state == "ready", timeout=15)
        assert ready, (
            f"state={getattr(win.server, 'state', None)} "
            f"detail={getattr(win.server, 'detail', '')!r} "
            f"recent={list(win.pages['run']._recent)[-8:]!r}"
        )
        _pump(qapp, timeout=0.4)
        texts = _collect_texts(win.pages["run"].status_card)
        assert "运行中" in texts
        assert "停止" in texts
        assert "打开 Web UI" in texts
        assert any("listening" in line for line in win.pages["run"]._recent)

        first = win.server
        win.pages["run"]._stop()
        assert _pump(qapp, lambda: first.state == "stopped", timeout=15)
        _pump(qapp, timeout=0.4)
        texts = _collect_texts(win.pages["run"].status_card)
        assert "已停止" in texts
        assert "重新启动" in texts
        assert "停止" not in texts

        win.pages["run"]._restart()
        assert _pump(
            qapp,
            lambda: win.server is not None and win.server is not first and win.server.state == "ready",
            timeout=15,
        )
        _pump(qapp, timeout=0.4)
        texts = _collect_texts(win.pages["run"].status_card)
        assert "运行中" in texts
        assert "重新启动" not in texts
    finally:
        win.close()
        _pump(qapp, timeout=0.3)


def test_cli_arg_parsing_and_version(capsys):
    from llama_panel import __version__
    from llama_panel.app import _parse_args, main

    parsed = _parse_args(["prog", "--page", "presets", "--start", "demo", "--out", "x"])
    assert parsed["page"] == "presets"
    assert parsed["start"] == "demo"
    assert parsed["out"] == "x"
    assert _parse_args(["--version"])["version"] is True
    assert main(["--version"]) == 0
    assert f"llama-panel {__version__}" in capsys.readouterr().out
