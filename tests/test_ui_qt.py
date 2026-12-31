from __future__ import annotations

import os
import shutil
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
        for key in ("installs", "repos", "environment", "models", "presets", "run"):
            win.show_page(key)
            _pump(qapp, timeout=0.1)
            assert win.stack.currentWidget() is win.pages[key]
        # offscreen render works for every page
        for key in ("repos", "environment", "models", "presets", "run"):
            win.show_page(key)
            _pump(qapp, timeout=0.1)
            pixmap = win.grab()
            assert pixmap.width() > 500 and pixmap.height() > 400
    finally:
        win.close()


def test_sidebar_items_do_not_overlap(qapp, tmp_path):
    cfg, *_ = _make_cfg(tmp_path)
    win = _make_window(qapp, cfg)
    try:
        _pump(qapp, timeout=0.1)
        sidebar = win.sidebar
        rects = [sidebar.visualItemRect(sidebar.item(i)) for i in range(sidebar.count())]
        assert len(rects) == 6
        assert all(rect.height() >= 30 for rect in rects)
        assert all(rects[i].top() >= rects[i - 1].bottom() for i in range(1, len(rects)))
    finally:
        win.close()


def test_repos_page_download_official_left_of_add(qapp, tmp_path):
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QPushButton

    cfg, *_ = _make_cfg(tmp_path)
    win = _make_window(qapp, cfg)
    try:
        win.show_page("repos")
        _pump(qapp, timeout=0.1)
        page = win.pages["repos"]
        header = page.body_layout.itemAt(0).widget()
        buttons = {button.text(): button for button in header.findChildren(QPushButton)}
        assert "下载官方仓库" in buttons
        assert "添加仓库" in buttons
        download_x = buttons["下载官方仓库"].mapTo(header, QPoint(0, 0)).x()
        add_x = buttons["添加仓库"].mapTo(header, QPoint(0, 0)).x()
        assert download_x < add_x
    finally:
        win.close()


def _card_texts(page) -> list[list[str]]:
    cards = []
    for index in range(page.body_layout.count()):
        widget = page.body_layout.itemAt(index).widget()
        if widget is not None:
            cards.append(_collect_texts(widget))
    return cards


def test_environment_page_lists_tools_and_install_buttons(qapp, tmp_path):
    cfg, *_ = _make_cfg(tmp_path)
    win = _make_window(qapp, cfg)
    try:
        win.show_page("environment")
        _pump(qapp, timeout=0.1)
        texts = _collect_texts(win.pages["environment"])
        assert "环境检查" in texts
        assert "Git" in texts
        assert "CMake" in texts
        assert "C/C++ 编译器" in texts
        assert "一键安装" in texts
        assert "未安装" in texts
    finally:
        win.close()


def test_build_prompts_for_missing_toolchain_and_continues_after_install(qapp, tmp_path, monkeypatch):
    from llama_panel.services.tasks import Job
    from llama_panel.ui_qt import repos as repos_ui

    cfg, _src, _bindir = _make_cfg(tmp_path)
    repo = {
        "id": "rp_test",
        "name": "llama.cpp",
        "path": str(tmp_path / "llama.cpp"),
        "remote": "origin",
        "branch": "master",
        "pin": None,
        "last_fetch": None,
    }
    profile = {
        "id": "pf_test",
        "name": "CPU",
        "repo_id": "rp_test",
        "backend": "cpu",
        "arch": "",
        "build_dir": str(tmp_path / "build"),
    }
    cfg.insert("repos", repo)
    cfg.insert("profiles", profile)
    win = _make_window(qapp, cfg)
    try:
        win.refresh_toolchain_info = lambda: win.info
        page = win.pages["repos"]
        missing = [
            {
                "id": "cmake",
                "label": "CMake",
                "size": "约 60 MB",
                "admin": False,
                "installable": True,
                "install_hint": "",
                "detail": "未安装",
            }
        ]
        monkeypatch.setattr(repos_ui.toolchain, "missing_for_profile", lambda p, i: missing)
        calls = []
        monkeypatch.setattr(
            repos_ui.dialogs,
            "confirm",
            lambda *args, **kwargs: calls.append((args, kwargs)) or False,
        )
        submitted = []
        monkeypatch.setattr(win.tasks, "submit", lambda job, fn: submitted.append((job, fn)))
        page._build(repo, profile)
        assert calls and calls[0][0][1] == "缺少编译工具"
        assert submitted == []

        monkeypatch.setattr(repos_ui.dialogs, "confirm", lambda *args, **kwargs: True)
        updated_info = dict(INFO)
        updated_info["disk_free_gib"] = 88
        fresh_info = dict(INFO)
        installed = []
        built = []
        monkeypatch.setattr(repos_ui.detect, "detect", lambda force=False: fresh_info)
        monkeypatch.setattr(
            repos_ui.toolchain,
            "install_and_verify",
            lambda job, ids, info: installed.append(ids) or updated_info,
        )
        monkeypatch.setattr(
            repos_ui.builder,
            "build",
            lambda job, cfg, prof, rp, info: built.append(info),
        )
        page._build(repo, profile)
        assert len(submitted) == 1
        job, fn = submitted[0]
        assert isinstance(job, Job) and job.kind == "build"
        fn(job)
        assert installed == [["cmake"]]
        assert built == [updated_info]
        assert job.result["info"] is updated_info
    finally:
        win.close()


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
def test_download_official_repo_clones_and_registers(qapp, tmp_path, monkeypatch):
    import subprocess

    from llama_panel.ui_qt import repos as repos_ui

    origin = tmp_path / "origin"
    origin.mkdir()
    (origin / "CMakeLists.txt").write_text("cmake_minimum_required(VERSION 3.14)\n", encoding="utf-8")
    (origin / "ggml").mkdir()
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "tester",
        "GIT_AUTHOR_EMAIL": "tester@example.com",
        "GIT_COMMITTER_NAME": "tester",
        "GIT_COMMITTER_EMAIL": "tester@example.com",
    }
    subprocess.run(["git", "init", "-q", "-b", "main", str(origin)], check=True, env=env)
    subprocess.run(["git", "-C", str(origin), "add", "."], check=True, env=env)
    subprocess.run(["git", "-C", str(origin), "commit", "-q", "-m", "init"], check=True, env=env)

    cfg, *_ = _make_cfg(tmp_path)
    win = _make_window(qapp, cfg)
    try:
        win.refresh_toolchain_info = lambda: win.info
        good_info = dict(INFO)
        good_info["tools"] = {
            "git": {"path": shutil.which("git") or "git", "version": ""},
            "cmake": {"path": "/usr/bin/cmake", "version": ""},
            "gcc": {"path": "/usr/bin/gcc", "version": ""},
            "g++": {"path": "/usr/bin/g++", "version": ""},
            "make": {"path": "/usr/bin/make", "version": ""},
        }
        target = tmp_path / "home" / "llama.cpp"
        monkeypatch.setattr(repos_ui.detect, "detect", lambda force=False: good_info)
        monkeypatch.setattr(repos_ui.toolchain, "missing", lambda ids, info: [])
        monkeypatch.setattr(repos_ui.gitrepo, "default_clone_path", lambda: target)
        monkeypatch.setattr(repos_ui.gitrepo, "OFFICIAL_REPO_URL", origin.as_uri())
        monkeypatch.setattr(repos_ui.dialogs, "confirm", lambda *args, **kwargs: True)
        submitted = []
        monkeypatch.setattr(win.tasks, "submit", lambda job, fn: submitted.append((job, fn)))
        win.pages["repos"]._download_official()
        assert len(submitted) == 1
        job, fn = submitted[0]
        assert job.kind == "clone"
        fn(job)
        assert (target / "CMakeLists.txt").exists()
        assert job.result["info"] is good_info
        repo_id = job.result["repo_id"]
        assert any(repo["id"] == repo_id and repo["path"] == str(target) for repo in cfg.repos)
        assert any(profile["repo_id"] == repo_id for profile in cfg.profiles)
        assert any("克隆" in line for line in job.log)
    finally:
        win.close()


def test_toolchain_job_updates_window_info(qapp, tmp_path, monkeypatch):
    from llama_panel.ui_qt import window as window_ui

    cfg, *_ = _make_cfg(tmp_path)
    win = _make_window(qapp, cfg)
    try:
        updated = dict(INFO)
        updated["disk_free_gib"] = 77
        monkeypatch.setattr(window_ui.detect, "detect", lambda force=False: updated)
        monkeypatch.setattr(
            window_ui.toolchain,
            "install_and_verify",
            lambda job, ids, info: job.add_line("installed") or updated,
        )
        job = win.install_tools(["cmake"])
        assert _pump(qapp, lambda: job.status == "ok", timeout=10)
        assert _pump(qapp, lambda: win.info is updated, timeout=5)
    finally:
        win.close()


def test_startup_environment_check_opens_environment_page(qapp, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from llama_panel.ui_qt import window as window_ui

    cfg, *_ = _make_cfg(tmp_path)
    win = _make_window(qapp, cfg)
    try:
        calls = []

        class FakeBox:
            Icon = QMessageBox.Icon
            ButtonRole = QMessageBox.ButtonRole

            def __init__(self, parent=None):
                self.buttons = {}

            def setWindowTitle(self, text):
                calls.append(("title", text))

            def setText(self, text):
                calls.append(("text", text))

            def setInformativeText(self, text):
                calls.append(("info", text))

            def setIcon(self, icon):
                pass

            def setCheckBox(self, checkbox):
                self.checkbox = checkbox

            def addButton(self, text, role):
                button = object()
                self.buttons[text] = button
                return button

            def exec(self):
                return 0

            def clickedButton(self):
                return self.buttons.get("打开环境页")

        monkeypatch.setattr(window_ui, "QMessageBox", FakeBox)
        win.show_page("installs")
        win.environment_check_on_startup()
        assert any("编译环境不完整" in str(value) for _key, value in calls)
        assert win.stack.currentWidget() is win.pages["environment"]

        # When all required tools are present the dialog is not shown.
        ready = dict(INFO)
        ready["tools"] = {
            "git": {"path": "/usr/bin/git", "version": ""},
            "cmake": {"path": "/usr/bin/cmake", "version": ""},
            "gcc": {"path": "/usr/bin/gcc", "version": ""},
            "g++": {"path": "/usr/bin/g++", "version": ""},
            "make": {"path": "/usr/bin/make", "version": ""},
        }
        win.info = ready

        def boom(*args, **kwargs):
            raise AssertionError("dialog should not be shown when tools are ready")

        monkeypatch.setattr(window_ui, "QMessageBox", boom)
        win.environment_check_on_startup()

        # Missing GPU backend tooling shows an optional prompt when base tools are ready.
        ready_gpu = dict(ready)
        ready_gpu["gpus"] = [{"vendor": "nvidia", "name": "RTX", "arch": "86"}]
        ready_gpu["cuda"] = {"installed": False, "arch": "86"}
        win.info = ready_gpu
        calls.clear()
        monkeypatch.setattr(window_ui, "QMessageBox", FakeBox)
        win.environment_check_on_startup()
        assert any("GPU 后端工具" in str(value) for _key, value in calls)
    finally:
        win.close()


def test_task_banner_shows_percent_and_indeterminate_elapsed(qapp, tmp_path):
    from llama_panel.services.tasks import Job

    cfg, *_ = _make_cfg(tmp_path)
    win = _make_window(qapp, cfg)
    try:
        job = Job("install", "安装 · CMake")
        job.status = "running"
        job.started_at = time.time() - 5
        job.progress = 0.42
        win.tasks.current = job
        win._sync_tasks()
        assert "42%" in win.banner_label.text()
        assert win.banner_progress.maximum() == 1000

        job.progress = -1.0
        win._sync_tasks()
        assert "已等待" in win.banner_label.text()
        assert win.banner_progress.maximum() == 0
    finally:
        win.tasks.current = None
        win.close()


def test_theme_uses_point_font_sizes(qapp):
    import re

    qss = theme.build_qss(theme.DARK)
    sizes = re.findall(r"font-size:\s*([^;]+);", qss)
    assert sizes
    assert all(size.strip().endswith("pt") for size in sizes)
    theme.apply_font(qapp, "windows")
    assert qapp.font().pointSizeF() == pytest.approx(10.0)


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


def test_environment_page_shows_broken_state_and_repair_action(qapp, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QPushButton

    from llama_panel.ui_qt import environment as env_ui

    cfg, *_ = _make_cfg(tmp_path)
    win = _make_window(qapp, cfg)
    try:
        broken = dict(INFO)
        broken["tools"] = {
            "git": {"path": "/usr/bin/git", "version": "git version 2.43", "ok": True},
            "cmake": {
                "path": "/opt/cmake/bin/cmake",
                "version": "",
                "ok": False,
                "error": "缺少 CMake Modules 文件（安装不完整）",
            },
            "gcc": {"path": "/usr/bin/gcc", "version": "gcc 13", "ok": True},
            "g++": {"path": "/usr/bin/g++", "version": "g++ 13", "ok": True},
            "make": {"path": "/usr/bin/make", "version": "make 4.4", "ok": True},
        }
        win.info = broken
        page = win.pages["environment"]
        page.refresh()
        texts = _collect_texts(page)
        assert "不完整" in texts
        assert "清理并重装" in texts
        assert "清理残余并完整重装" in texts
        assert any("可用性检测未通过" in text for text in texts)
        assert any("CMake Modules" in text for text in texts)
        calls = []
        monkeypatch.setattr(env_ui.dialogs, "confirm", lambda *a, **k: True)
        monkeypatch.setattr(win, "reinstall_tools", lambda ids: calls.append(ids))
        button = next(b for b in page.findChildren(QPushButton) if b.text() == "清理并重装")
        button.click()
        assert calls == [["cmake"]]
    finally:
        win.close()


def test_environment_page_delete_for_managed_tools(qapp, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QPushButton

    from llama_panel.platform import current as current_platform
    from llama_panel.ui_qt import environment as env_ui

    cfg, *_ = _make_cfg(tmp_path)
    win = _make_window(qapp, cfg)
    try:
        platform = current_platform()
        managed = platform.managed_tools_dir() / "cmake" / "bin"
        managed.mkdir(parents=True)
        exe = managed / ("cmake.exe" if platform.exe_suffix() else "cmake")
        exe.write_text("", encoding="utf-8")
        ready = dict(INFO)
        ready["tools"] = {
            "git": {"path": "/usr/bin/git", "version": "git version 2.43", "ok": True},
            "cmake": {"path": str(exe), "version": "cmake version 4.5.2", "ok": True},
            "gcc": {"path": "/usr/bin/gcc", "version": "gcc 13", "ok": True},
            "g++": {"path": "/usr/bin/g++", "version": "g++ 13", "ok": True},
            "make": {"path": "/usr/bin/make", "version": "make 4.4", "ok": True},
        }
        win.info = ready
        page = win.pages["environment"]
        page.refresh()
        texts = _collect_texts(page)
        assert "已就绪" in texts
        assert "删除" in texts
        calls = []
        monkeypatch.setattr(env_ui.dialogs, "confirm", lambda *a, **k: True)
        monkeypatch.setattr(win, "remove_tools", lambda ids: calls.append(ids))
        button = next(b for b in page.findChildren(QPushButton) if b.text() == "删除")
        button.click()
        assert calls == [["cmake"]]
    finally:
        win.close()


def test_remove_tools_job_cleans_managed_files_and_returns_to_installable(qapp, tmp_path, monkeypatch):
    from llama_panel.platform import current as current_platform
    from llama_panel.services import toolchain
    from llama_panel.ui_qt import window as window_ui

    cfg, *_ = _make_cfg(tmp_path)
    win = _make_window(qapp, cfg)
    try:
        platform = current_platform()
        managed = platform.managed_tools_dir() / "cmake"
        exe = managed / "bin" / ("cmake.exe" if platform.exe_suffix() else "cmake")
        exe.parent.mkdir(parents=True)
        exe.write_text("", encoding="utf-8")

        info_ready = dict(INFO)
        info_ready["tools"] = {
            "git": {"path": "/usr/bin/git", "version": "git version 2.43", "ok": True},
            "cmake": {"path": str(exe), "version": "cmake version 4.5.2", "ok": True},
            "gcc": {"path": "/usr/bin/gcc", "version": "gcc 13", "ok": True},
            "g++": {"path": "/usr/bin/g++", "version": "g++ 13", "ok": True},
            "make": {"path": "/usr/bin/make", "version": "make 4.4", "ok": True},
        }
        win.info = info_ready
        calls = []

        def fake_detect(force=False):
            calls.append(force)
            if managed.exists():
                return info_ready
            after = dict(INFO)
            after["tools"] = dict(info_ready["tools"])
            after["tools"].pop("cmake")
            return after

        monkeypatch.setattr(window_ui.detect, "detect", fake_detect)
        job = win.remove_tools(["cmake"])
        assert job.kind == "toolchain"
        assert _pump(qapp, lambda: job.status in ("ok", "failed"), timeout=10)
        assert job.status == "ok"
        assert not managed.exists()
        assert calls and all(calls)
        assert job.result["removed_labels"] == ["CMake"]
        # Wait for the window timer to apply the job's fresh detection result.
        assert _pump(qapp, lambda: win.info.get("tools", {}).get("cmake") is None, timeout=5)
        cmake = next(entry for entry in toolchain.status(win.info) if entry["id"] == "cmake")
        assert cmake["state"] == "missing"
        assert cmake["ok"] is False and cmake["installable"] is True
    finally:
        win.close()


def test_verify_failure_prompts_clean_reinstall(qapp, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from llama_panel.services.tasks import Job
    from llama_panel.ui_qt import window as window_ui

    cfg, *_ = _make_cfg(tmp_path)
    win = _make_window(qapp, cfg)
    try:
        calls = []

        class FakeBox:
            Icon = QMessageBox.Icon
            ButtonRole = QMessageBox.ButtonRole

            def __init__(self, parent=None):
                self.buttons = {}

            def setWindowTitle(self, text):
                calls.append(("title", text))

            def setText(self, text):
                calls.append(("text", text))

            def setInformativeText(self, text):
                calls.append(("info", text))

            def setIcon(self, icon):
                pass

            def addButton(self, text, role):
                button = object()
                self.buttons[text] = button
                return button

            def exec(self):
                return 0

            def clickedButton(self):
                return self.buttons.get("清理残余并完整重装")

        monkeypatch.setattr(window_ui, "QMessageBox", FakeBox)
        monkeypatch.setattr(window_ui.detect, "refresh_tools", lambda info: info)
        reinstall = []
        monkeypatch.setattr(win, "reinstall_tools", lambda ids: reinstall.append(ids))
        failed = [
            {
                "id": "cmake",
                "label": "CMake",
                "detail": "缺少 CMake Modules 文件（安装不完整）",
                "state": "broken",
            }
        ]
        win._prompt_repair(failed)
        assert any("环境仍不可用" in str(value) for _key, value in calls)
        assert any("缺少 CMake Modules 文件" in str(value) for _key, value in calls)
        assert reinstall == [["cmake"]]

        prompted = []
        monkeypatch.setattr(win, "_prompt_repair", lambda items: prompted.append(items))
        job = Job("toolchain", "安装 · CMake")
        job.status = "failed"
        job.error = "安装完成但环境仍不可用"
        job.result["verify_failed"] = failed
        win._seen_jobs.add(id(job))
        win._handle_job_finished(job)
        assert _pump(qapp, lambda: prompted, timeout=2)
        assert prompted and prompted[0][0]["id"] == "cmake"
    finally:
        win.close()


def test_environment_page_shows_gpu_aware_rocm_recommendation(qapp, tmp_path):
    cfg, *_ = _make_cfg(tmp_path)
    win = _make_window(qapp, cfg)
    try:
        info = dict(INFO)
        info["platform"] = "windows"
        info["gpus"] = [{"vendor": "amd", "name": "AMD Radeon RX 9070 XT", "arch": ""}]
        info["tools"] = {
            "git": {"path": "C:/git.exe", "version": "git version 2.43", "ok": True},
            "cmake": {"path": "C:/cmake.exe", "version": "cmake version 4.5.2", "ok": True},
            "msvc": {"path": "C:/cl.exe", "version": "19.51", "ok": True},
        }
        win.info = info
        page = win.pages["environment"]
        page.refresh()
        texts = _collect_texts(page)
        assert any("适配建议" in text and "6.4" in text for text in texts)
        assert any("ROCm / HIP SDK" in text for text in texts)
    finally:
        win.close()


def test_environment_page_groups_ninja_as_base_build_tool(qapp, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QPushButton

    from llama_panel.ui_qt import environment as env_ui

    cfg, *_ = _make_cfg(tmp_path)
    win = _make_window(qapp, cfg)
    try:
        info = dict(INFO)
        info["platform"] = "windows"
        info["tools"] = {
            "git": {"path": "C:/git.exe", "version": "git version 2.43", "ok": True},
            "cmake": {"path": "C:/cmake.exe", "version": "cmake version 4.5.2", "ok": True},
            "msvc": {"path": "C:/cl.exe", "version": "19.51", "ok": True},
        }
        win.info = info
        page = win.pages["environment"]
        page.refresh()
        cards = _card_texts(page)
        base_card = next(texts for texts in cards if "基础编译工具" in texts)
        gpu_card = next(texts for texts in cards if "GPU 后端工具（可选）" in texts)
        assert "Ninja" in base_card
        assert "Ninja" not in gpu_card
        assert "未安装" in base_card
        assert "一键安装" in base_card

        calls = []
        monkeypatch.setattr(env_ui.dialogs, "confirm", lambda *a, **k: True)
        monkeypatch.setattr(win, "install_tools", lambda ids: calls.append(ids))
        button = next(b for b in page.findChildren(QPushButton) if b.text() == "一键安装")
        button.click()
        assert calls == [["ninja"]]
    finally:
        win.close()


def test_environment_page_renders_incompatible_state_and_fix(qapp, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QPushButton

    from llama_panel.ui_qt import environment as env_ui

    cfg, *_ = _make_cfg(tmp_path)
    win = _make_window(qapp, cfg)
    try:
        info = dict(INFO)
        info["platform"] = "windows"
        info["gpus"] = [{"vendor": "nvidia", "name": "GeForce RTX 3060", "arch": "86"}]
        info["cuda"] = {
            "installed": True,
            "detected": True,
            "version": "13.1",
            "arch": "86",
            "nvcc": "C:/CUDA/v13.1/bin/nvcc.exe",
            "path": "C:/CUDA/v13.1",
            "error": "",
        }
        info["rocm"] = {}
        info["vulkan"] = {}
        info["tools"] = {
            "git": {"path": "C:/git.exe", "version": "git version 2.43", "ok": True},
            "cmake": {"path": "C:/cmake.exe", "version": "cmake version 4.5.2", "ok": True},
            "msvc": {
                "path": "C:/cl.exe",
                "version": "19.51",
                "ok": True,
                "install_path": "",
                "generator": "Visual Studio 18 2026",
                "generators": ["Visual Studio 18 2026"],
            },
        }
        win.info = info
        page = win.pages["environment"]
        page.refresh()
        texts = _collect_texts(page)
        assert "不兼容" in texts
        assert "查看修复方法" in texts
        assert any("13.2" in text for text in texts)

        button = next(b for b in page.findChildren(QPushButton) if b.text() == "查看修复方法")
        row_texts = _collect_texts(button.parentWidget())
        assert "CUDA Toolkit" in row_texts
        assert "不兼容" in row_texts
        assert any("13.2" in text for text in row_texts)

        alerts = []
        monkeypatch.setattr(
            env_ui.dialogs,
            "alert",
            lambda parent, heading, body="", level="info": alerts.append((heading, body, level)),
        )
        button.click()
        assert alerts and "CUDA Toolkit" in alerts[0][0]
        assert "13.2" in alerts[0][1]
        assert alerts[0][2] == "warning"
    finally:
        win.close()


def test_describe_env_entry_includes_rocm_recommendation(qapp):
    from llama_panel.ui_qt.window import MainWindow

    text = MainWindow._describe_env_entry(
        {
            "label": "ROCm / HIP SDK",
            "state": "missing",
            "recommendation": "RDNA4（RX 9070，gfx1201）需要 ROCm 6.4+，不支持 ROCm 5.7。",
        }
    )
    assert "未安装" in text
    assert "适配建议" in text and "6.4" in text

    broken = MainWindow._describe_env_entry(
        {
            "label": "ROCm / HIP SDK",
            "state": "broken",
            "missing_detail": "当前 ROCm 5.7 过旧：gfx1201 需要 ROCm 6.4 及以上",
            "recommendation": "RDNA4 需要 ROCm 6.4+",
        }
    )
    assert "不完整/不可用" in broken and "6.4" in broken and "适配建议" in broken


def test_environment_page_shows_msvc_sdk_gap_and_rocm_stl_hint(qapp, tmp_path):
    cfg, *_ = _make_cfg(tmp_path)
    win = _make_window(qapp, cfg)
    try:
        info = dict(INFO)
        info["platform"] = "windows"
        info["gpus"] = [{"vendor": "amd", "name": "AMD Radeon RX 580", "arch": "gfx803"}]
        info["rocm"] = {
            "installed": True,
            "detected": True,
            "version": "5.7.0",
            "path": "C:/AMD/ROCm/5.7",
            "hipcc": "C:/AMD/ROCm/5.7/bin/hipcc.bat",
            "clang": "C:/AMD/ROCm/5.7/bin/clang++.exe",
            "clang_major": 17,
            "supports_gfx803": True,
            "compat_stl": "",
            "error": "",
        }
        info["tools"] = {
            "git": {"path": "C:/git.exe", "version": "git version 2.43", "ok": True},
            "cmake": {"path": "C:/cmake.exe", "version": "cmake version 4.5.2", "ok": True},
            "msvc": {
                "path": "C:/VS/cl.exe",
                "version": "19.44",
                "install_path": "C:/VS",
                "ok": True,
                "link_ok": True,
                "sdk_ok": False,
                "sdk_missing": ["Lib\\10.0.26100.0\\um\\x64\\kernel32.lib"],
                "mt_ok": True,
            },
        }
        win.info = info
        page = win.pages["environment"]
        page.refresh()
        texts = _collect_texts(page)
        assert "不完整" in texts
        assert any("kernel32.lib" in text for text in texts)
        assert any("MSSTL-14.40" in text or "shim" in text for text in texts)
        assert any("ROCm / HIP SDK" in text for text in texts)
    finally:
        win.close()


def test_environment_page_warns_low_disk_space(qapp, tmp_path):
    cfg, *_ = _make_cfg(tmp_path)
    win = _make_window(qapp, cfg)
    try:
        info = dict(INFO)
        info["disk_paths"] = [
            {"kind": "home", "path": "/home/tester", "free_gib": 1.2},
            {"kind": "system", "path": "/", "free_gib": 50.0},
        ]
        info["disk"] = {
            "home": {"path": "/home/tester", "free_gib": 1.2},
            "paths": info["disk_paths"],
        }
        info["disk_free_gib"] = 1.2
        win.info = info
        page = win.pages["environment"]
        page.refresh()
        texts = _collect_texts(page)
        assert any("磁盘可用空间不足" in text and "1.2 GiB" in text for text in texts)
        assert any("用户目录" in text and "1.2 GiB" in text for text in texts)
        assert any("系统盘" in text and "50.0 GiB" in text for text in texts)
    finally:
        win.close()
