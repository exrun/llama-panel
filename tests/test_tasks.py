from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

from llama_panel.services import tasks
from llama_panel.services.tasks import Cancelled, Job, capture, decode_output, run_command


def _pid_alive(pid: int) -> bool:
    if os.name == "nt":
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        kernel32.WaitForSingleObject.restype = ctypes.c_uint32
        kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        handle = kernel32.OpenProcess(0x1000 | 0x00100000, False, int(pid))
        if not handle:
            return False
        try:
            return kernel32.WaitForSingleObject(handle, 0) == 0x102  # WAIT_TIMEOUT
        finally:
            kernel32.CloseHandle(handle)
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8", errors="ignore") as handle:
            state = handle.read().split(") ", 1)[-1].split()[0]
        if state == "Z":
            return False
    except OSError:
        pass
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def test_job_default_log_path_and_disk_write(tmp_path):
    job = Job("build", "默认落盘")
    assert job.log_path is not None
    path = Path(job.log_path)
    assert path.parent == tmp_path / "state" / "logs"
    assert path.name.startswith("job-")
    assert "build" in path.name and path.suffix == ".log"
    other = Job("build", "另一个任务")
    assert other.log_path != job.log_path
    job.add_line("第一行")
    job.add_line("第二行\n第三行")
    assert path.read_text(encoding="utf-8") == "第一行\n第二行\n第三行\n"


def test_job_log_persists_all_lines_beyond_memory_limit(tmp_path):
    path = tmp_path / "job-full.log"
    job = Job("build", "大日志", log_lines=50, log_path=path)
    for index in range(200):
        job.add_line(f"line-{index}")
    assert len(job.log) == 50
    assert job.log[0] == "line-150"
    assert job.log[-1] == "line-199"
    disk_lines = path.read_text(encoding="utf-8").splitlines()
    assert len(disk_lines) == 200
    assert disk_lines[0] == "line-0"
    assert disk_lines[-1] == "line-199"


def test_job_log_persists_more_than_4000_lines(tmp_path):
    path = tmp_path / "job-large.log"
    job = Job("build", "超过四千行", log_path=path)
    total = 4100
    for index in range(total):
        job.add_line(f"L{index:05d}")
    assert len(job.log) == 4000
    disk_lines = path.read_text(encoding="utf-8").splitlines()
    assert len(disk_lines) == total
    assert disk_lines[0] == "L00000"
    assert disk_lines[-1] == "L04099"
    assert job.full_log().splitlines() == disk_lines


def test_job_log_path_failure_degrades_safely(tmp_path):
    blocked = tmp_path / "blocked"
    blocked.write_text("not a directory", encoding="utf-8")
    job = Job("build", "坏目录", log_path=blocked / "job.log")
    job.add_line("still in memory")
    job.add_line("second line")
    assert "still in memory" in job.log
    assert "second line" in job.log
    assert job.log_error


def test_decode_output_utf8_locale_gbk_and_replace(monkeypatch):
    assert decode_output(None) == ""
    assert decode_output("") == ""
    assert decode_output(b"plain ascii") == "plain ascii"
    monkeypatch.setattr(tasks.locale, "getpreferredencoding", lambda *_a, **_k: "ascii")
    # Strict UTF-8 wins regardless of locale.
    assert decode_output("中文 UTF-8".encode()) == "中文 UTF-8"
    # Preferred codec fails on these bytes, so GBK fallback is used.
    assert decode_output("中文路径".encode("gbk")) == "中文路径"
    # Invalid for every strict codec -> replacement instead of raising.
    decoded = decode_output(b"\x81")
    assert "\ufffd" in decoded


def test_decode_output_prefers_locale_before_gbk(monkeypatch):
    monkeypatch.setattr(tasks.locale, "getpreferredencoding", lambda *_a, **_k: "cp1252")
    assert decode_output(b"caf\xe9") == "café"


def test_run_command_streams_output_and_disk_job_log(tmp_path):
    job = Job("build", "流式输出", log_path=tmp_path / "stream.log")
    seen: list[str] = []
    script = "import sys\nprint('[1/2]')\nprint('[2/2]')\nsys.exit(0)\n"
    rc = run_command(
        job,
        [sys.executable, "-c", script],
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        on_line=seen.append,
    )
    assert rc == 0
    assert seen == ["[1/2]", "[2/2]"]
    assert "[1/2]" in job.log and "[2/2]" in job.log
    disk_text = (tmp_path / "stream.log").read_text(encoding="utf-8")
    assert "[1/2]" in disk_text and "[2/2]" in disk_text
    assert job.proc is None


def test_capture_decodes_utf8_stdout_stderr_and_exit_code():
    script = (
        "import sys\n"
        "sys.stdout.buffer.write('中文out\\n'.encode('utf-8'))\n"
        "sys.stdout.buffer.flush()\n"
        "sys.stderr.buffer.write('错误err\\n'.encode('utf-8'))\n"
        "sys.stderr.buffer.flush()\n"
        "sys.exit(3)\n"
    )
    rc, output = capture([sys.executable, "-c", script], timeout=20)
    assert rc == 3
    assert "中文out" in output
    assert "错误err" in output


def test_capture_timeout_kills_process_tree(tmp_path):
    pid_file = tmp_path / "grandchild.pid"
    script = (
        "import subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
        f"open({str(pid_file)!r}, 'w', encoding='utf-8').write(str(child.pid))\n"
        "time.sleep(30)\n"
    )
    started = time.monotonic()
    rc, output = capture([sys.executable, "-c", script], timeout=4.0)
    elapsed = time.monotonic() - started
    assert rc == 124
    assert "超时" in output
    assert elapsed < 12.0
    assert pid_file.exists(), "子进程未能及时写入孙进程 PID"
    grandchild_pid = int(pid_file.read_text(encoding="utf-8").strip())
    deadline = time.time() + 5.0
    while time.time() < deadline and _pid_alive(grandchild_pid):
        time.sleep(0.05)
    assert not _pid_alive(grandchild_pid), "capture 超时后孙进程仍存活"


def test_run_command_cancel_kills_tree_and_does_not_hang(tmp_path):
    log_path = tmp_path / "cancel.log"
    job = Job("build", "取消测试", log_path=log_path)
    script = (
        "import subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
        "print('child started', flush=True)\n"
        "time.sleep(30)\n"
    )
    result: dict = {}

    def runner() -> None:
        try:
            result["rc"] = run_command(job, [sys.executable, "-c", script])
        except BaseException as exc:  # noqa: BLE001 - 测试记录取消异常
            result["exc"] = exc

    thread = threading.Thread(target=runner, daemon=True)
    thread.start()
    deadline = time.time() + 15.0
    while time.time() < deadline and "child started" not in list(job.log):
        time.sleep(0.05)
    assert "child started" in list(job.log), "子进程未产生初始输出"
    assert job.proc is not None
    started = time.monotonic()
    job.cancel()
    thread.join(timeout=15.0)
    elapsed = time.monotonic() - started
    assert not thread.is_alive(), "run_command 在取消后卡死"
    assert elapsed < 15.0
    assert isinstance(result.get("exc"), Cancelled)
    assert job.proc is None
    assert job.cancel_event.is_set()
    disk_text = log_path.read_text(encoding="utf-8")
    assert "child started" in disk_text
