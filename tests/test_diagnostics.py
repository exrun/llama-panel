from __future__ import annotations

import json
import os
import zipfile
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from llama_panel.services import diagnostics  # noqa: E402
from llama_panel.services.tasks import Job  # noqa: E402


def test_redact_masks_proxy_env_assignments_and_bearer():
    text = (
        "proxy=http://alice:pw123@10.0.0.1:8080/path\n"
        "HF_TOKEN=hf_SUPERSECRET\n"
        'export API_KEY="sk-secret-value"\n'
        "DB_PASSWORD: hunter2\n"
        '{"client_secret": "topsecret"}\n'
        "Authorization: Bearer TokenValue123\n"
        "X-API-Key: header-secret\n"
    )
    masked = diagnostics.redact(text)
    for secret in (
        "alice",
        "pw123",
        "hf_SUPERSECRET",
        "sk-secret-value",
        "hunter2",
        "topsecret",
        "TokenValue123",
        "header-secret",
    ):
        assert secret not in masked
    assert "10.0.0.1:8080" in masked
    assert "HF_TOKEN" in masked
    assert "Authorization: Bearer ***" in masked
    assert "***" in masked


def test_redact_env_dict():
    env = {
        "HF_TOKEN": "hf_SUPERSECRET",
        "GITHUB_TOKEN": "ghp_SUPERSECRET",
        "API_KEY": "key-secret",
        "DB_PASSWORD": "pw-secret",
        "HTTP_PROXY": "http://alice:pw123@proxy:8080",
        "PATH": "/usr/bin",
        "NORMAL": "visible",
    }
    masked = diagnostics.redact_env(env)
    assert masked["HF_TOKEN"] == "***"
    assert masked["GITHUB_TOKEN"] == "***"
    assert masked["API_KEY"] == "***"
    assert masked["DB_PASSWORD"] == "***"
    assert "alice" not in masked["HTTP_PROXY"]
    assert "pw123" not in masked["HTTP_PROXY"]
    assert "proxy:8080" in masked["HTTP_PROXY"]
    assert masked["PATH"] == "/usr/bin"
    assert masked["NORMAL"] == "visible"


def test_build_repro_command_quotes_paths_and_redacts_env(tmp_path):
    repo_path = str(tmp_path / "中文 路径" / "llama.cpp")
    build_dir = str(tmp_path / "构建 dir" / "build out")
    profile = {
        "name": "HIP 配置",
        "backend": "hip",
        "generator": "Ninja",
        "jobs": 6,
        "env": {
            "HF_TOKEN": "hf_SUPERSECRET",
            "HTTP_PROXY": "http://alice:pw123@proxy:8080",
            "NORMAL": "1",
        },
    }
    variables = {"GGML_CUDA": "ON", "CMAKE_PREFIX_PATH": "C:\\Program Files\\custom prefix"}
    text = diagnostics.build_repro_command(profile, variables, repo_path, build_dir)
    assert f'"{repo_path}"' in text
    assert f'"{build_dir}"' in text
    assert "cmake -S" in text
    assert "cmake --build" in text
    assert "--parallel 6" in text
    assert "-DGGML_CUDA=ON" in text
    assert '"-DCMAKE_PREFIX_PATH=C:\\Program Files\\custom prefix"' in text
    assert "HF_TOKEN" in text and "NORMAL" in text
    for secret in ("hf_SUPERSECRET", "alice", "pw123"):
        assert secret not in text
    assert "***" in text


def test_build_repro_command_visual_studio_generator(tmp_path):
    profile = {"generator": "Visual Studio 17 2022", "jobs": 4, "env": {}}
    text = diagnostics.build_repro_command(profile, {}, str(tmp_path / "repo"), str(tmp_path / "build"))
    assert '-G "Visual Studio 17 2022"' in text
    assert "-A x64" in text
    assert "cmake --build" in text
    assert "--config Release" in text


def test_diagnostic_bundle_contents_and_redaction(tmp_path):
    job = Job("build", "诊断包测试", log_path=tmp_path / "jobs" / "job.log")
    job.add_line("configure log line")
    job.add_line("Authorization: Bearer LogToken123")
    cmake_cache = (
        "CMAKE_PROXY:STRING=http://cmakeuser:cmakepass@proxy:8080\nCMAKE_BUILD_TYPE:STRING=Release\n"
    )
    environment = {
        "platform": "windows",
        "env": {"OPENAI_API_KEY": "sk-env-secret", "HF_TOKEN": "hf_SUPERSECRET", "PATH": "C:/bin"},
        "proxy": "http://bob:pw123@proxy:8080",
    }
    tools = {
        "cmake": {"path": "C:/CMake/bin/cmake.exe", "version": "3.31.0", "env": {"SECRET": "tool-secret"}}
    }
    profile = {
        "name": "CPU 配置",
        "generator": "Ninja",
        "jobs": 4,
        "env": {"HF_TOKEN": "hf_SUPERSECRET", "HTTP_PROXY": "http://profileuser:profilepass@proxy:8080"},
    }
    build_vars = {"GGML_CUDA": "ON", "HF_TOKEN": "hf_var_secret"}
    dest = tmp_path / "bundle" / "diagnostics.zip"
    result = diagnostics.build_diagnostic_bundle(
        dest,
        job=job,
        environment=environment,
        tools=tools,
        profile=profile,
        build_vars=build_vars,
        repo_path=str(tmp_path / "repo path"),
        build_dir=str(tmp_path / "build dir"),
        cmake_cache=cmake_cache,
    )
    assert result == dest and dest.is_file()
    with zipfile.ZipFile(dest) as archive:
        names = set(archive.namelist())
        assert {
            "job.log",
            "repro_command.txt",
            "environment.json",
            "tools.json",
            "profile.json",
            "build_vars.json",
            "CMakeCache.txt",
            "manifest.json",
        } <= names
        contents = {name: archive.read(name).decode("utf-8") for name in names}
    assert "configure log line" in contents["job.log"]
    assert "cmake -S" in contents["repro_command.txt"]
    assert "cmake --build" in contents["repro_command.txt"]
    assert "--parallel 4" in contents["repro_command.txt"]
    env_json = json.loads(contents["environment.json"])
    assert env_json["env"]["OPENAI_API_KEY"] == "***"
    assert env_json["env"]["HF_TOKEN"] == "***"
    assert env_json["env"]["PATH"] == "C:/bin"
    assert "bob" not in contents["environment.json"]
    assert "pw123" not in contents["environment.json"]
    tools_json = json.loads(contents["tools.json"])
    assert tools_json["cmake"]["env"]["SECRET"] == "***"
    profile_json = json.loads(contents["profile.json"])
    assert profile_json["env"]["HF_TOKEN"] == "***"
    vars_json = json.loads(contents["build_vars.json"])
    assert vars_json["HF_TOKEN"] == "***" and vars_json["GGML_CUDA"] == "ON"
    manifest = json.loads(contents["manifest.json"])
    assert manifest["redacted"] is True
    assert {item["name"] for item in manifest["files"]} <= names
    combined = "\n".join(contents.values())
    for secret in (
        "LogToken123",
        "sk-env-secret",
        "hf_SUPERSECRET",
        "tool-secret",
        "hf_var_secret",
        "bob",
        "pw123",
        "cmakeuser",
        "s3cr3tpass",
        "profileuser",
        "profilepass",
    ):
        assert secret not in combined


def test_diagnostic_bundle_accepts_log_path(tmp_path):
    log_path = tmp_path / "persisted.log"
    log_path.write_text("通过 log_path 传入的日志\n", encoding="utf-8")
    dest = tmp_path / "from-path.zip"
    diagnostics.build_diagnostic_bundle(dest, log_path=log_path, environment={"platform": "linux"})
    with zipfile.ZipFile(dest) as archive:
        assert "通过 log_path 传入的日志" in archive.read("job.log").decode("utf-8")
        assert json.loads(archive.read("environment.json").decode("utf-8")) == {"platform": "linux"}


def test_diagnostic_bundle_size_limits(tmp_path):
    log_text = "日志行内容\n" * 5000
    cache_text = "CACHE_LINE=value\n" * 5000
    dest = tmp_path / "limited.zip"
    result = diagnostics.build_diagnostic_bundle(
        dest,
        log_text=log_text,
        cmake_cache=cache_text,
        profile={"name": "p"},
        build_vars={"A": "1"},
        max_file_bytes=600,
        max_total_bytes=1800,
    )
    assert result == dest and dest.is_file()
    with zipfile.ZipFile(dest) as archive:
        infos = archive.infolist()
        total = sum(info.file_size for info in infos)
        assert total <= 1800
        for info in infos:
            if info.filename != "manifest.json":
                assert info.file_size <= 600
        log_data = archive.read("job.log")
        assert len(log_data) <= 600
        assert "已截断" in log_data.decode("utf-8")


def test_log_dialog_buttons_copy_save_and_open_folder(tmp_path, monkeypatch):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication, QPushButton

    from llama_panel.ui_qt import dialogs

    app = QApplication.instance() or QApplication([])
    job = Job("build", "日志", log_path=tmp_path / "logs" / "job.log")
    job.add_line("alpha")
    job.add_line("beta")
    dialog = dialogs.LogDialog(None, "任务日志", list(job.log), job=job)
    buttons = {button.text(): button for button in dialog.findChildren(QPushButton)}
    assert {"复制全部", "另存为", "打开日志目录", "关闭"} <= set(buttons)

    app.clipboard().setText("")
    buttons["复制全部"].click()
    assert app.clipboard().text() == "alpha\nbeta"

    save_target = tmp_path / "exported.log"
    monkeypatch.setattr(
        dialogs.QFileDialog,
        "getSaveFileName",
        staticmethod(lambda *args, **kwargs: (str(save_target), "日志文件 (*.log)")),
    )
    buttons["另存为"].click()
    assert save_target.read_text(encoding="utf-8") == "alpha\nbeta"

    opened: list[str] = []
    monkeypatch.setattr(
        dialogs.QDesktopServices,
        "openUrl",
        staticmethod(lambda url: opened.append(url.toLocalFile()) or True),
    )
    buttons["打开日志目录"].click()
    assert opened and Path(opened[0]) == tmp_path / "logs"

    old_dialog = dialogs.LogDialog(None, "旧调用", ["x"])
    old_buttons = {button.text() for button in old_dialog.findChildren(QPushButton)}
    assert {"复制全部", "另存为", "关闭"} <= old_buttons
    assert "打开日志目录" not in old_buttons

    # 旧调用签名与新增可选 job 参数都兼容，不会阻塞测试。
    monkeypatch.setattr(dialogs.LogDialog, "exec", lambda self: 0)
    assert dialogs.log_dialog(None, "任务日志", ["x"]) is None
    assert dialogs.log_dialog(None, "任务日志", ["x"], job=job) is None
    dialog.deleteLater()
    old_dialog.deleteLater()
    app.processEvents()
