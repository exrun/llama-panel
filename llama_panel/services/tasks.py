"""后台任务队列：同一时刻只跑一个任务，日志落盘并带缓冲，支持取消整个进程树。"""

from __future__ import annotations

import locale
import os
import queue
import shlex
import subprocess
import threading
import time
import traceback
import uuid
from collections import deque
from pathlib import Path

from ..platform import current as current_platform
from . import config


class Cancelled(Exception):
    pass


def _safe_kind(kind: str) -> str:
    text = "".join(ch if (ch.isalnum() or ch in "-_") else "-" for ch in str(kind or "task"))
    return text.strip("-_")[:32] or "task"


def _default_log_path(kind: str) -> Path | None:
    try:
        name = (
            f"job-{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}-"
            f"{_safe_kind(kind)}-{uuid.uuid4().hex[:6]}.log"
        )
        return config.logs_dir() / name
    except Exception:  # noqa: BLE001 - 日志落盘失败不能影响任务本身
        return None


def decode_output(data: bytes | bytearray | str | None) -> str:
    """把子进程原始输出解码为字符串：UTF-8 严格优先，然后本地代码页 / GBK，最后替换。"""
    if data is None:
        return ""
    if isinstance(data, str):
        return data
    raw = bytes(data)
    if not raw:
        return ""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        pass
    preferred = ""
    try:
        preferred = locale.getpreferredencoding(False) or ""
    except Exception:  # noqa: BLE001 - 某些冻结环境下 locale 可能不可用
        preferred = ""
    seen = {"utf-8", "utf8", "utf_8"}
    candidates: list[str] = []
    for encoding in (preferred, "gbk", "cp936"):
        if not encoding:
            continue
        key = encoding.lower().replace("_", "-")
        if key in seen:
            continue
        seen.add(key)
        candidates.append(encoding)
    for encoding in candidates:
        try:
            return raw.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    fallback = preferred or "utf-8"
    try:
        return raw.decode(fallback, errors="replace")
    except LookupError:
        return raw.decode("utf-8", errors="replace")


class Job:
    def __init__(
        self,
        kind: str,
        title: str,
        log_lines: int = 4000,
        log_path: Path | str | None = None,
    ):
        self.kind = kind
        self.title = title
        self.status = "queued"  # queued|running|ok|failed|cancelled
        self.progress = -1.0
        self.log: deque[str] = deque(maxlen=log_lines)
        if log_path is None:
            self.log_path: Path | None = _default_log_path(kind)
        elif log_path == "" or log_path is False:
            self.log_path = None
        else:
            self.log_path = Path(log_path)
        self.log_error = ""
        self._log_enabled = self.log_path is not None
        self._io_lock = threading.Lock()
        if self._log_enabled and self.log_path is not None:
            try:
                self.log_path.parent.mkdir(parents=True, exist_ok=True)
            except (OSError, ValueError) as exc:
                self._log_enabled = False
                self.log_error = f"{type(exc).__name__}: {exc}"
        self.started_at = 0.0
        self.ended_at = 0.0
        self.error = ""
        self.result: dict = {}
        self.cancel_event = threading.Event()
        self.proc: subprocess.Popen | None = None

    @property
    def running(self) -> bool:
        return self.status == "running"

    @property
    def cancelled(self) -> bool:
        return self.cancel_event.is_set()

    def add_line(self, text: str) -> None:
        raw_lines = (text or "").splitlines() or [""]
        lines = [line.rstrip() for line in raw_lines]
        with self._io_lock:
            for line in lines:
                self.log.append(line)
            if not self._log_enabled or self.log_path is None:
                return
            try:
                with open(self.log_path, "a", encoding="utf-8", errors="replace", newline="\n") as handle:
                    for line in lines:
                        handle.write(line + "\n")
            except (OSError, UnicodeError, ValueError) as exc:
                self._log_enabled = False
                if not self.log_error:
                    self.log_error = f"{type(exc).__name__}: {exc}"

    def cancel(self) -> None:
        self.cancel_event.set()
        proc = self.proc
        if proc is None or proc.poll() is not None:
            return
        try:
            current_platform().signal_process(proc, "kill")
        except Exception:  # noqa: BLE001 - 取消路径尽量不抛异常
            try:
                proc.kill()
            except OSError:
                pass

    def tail(self, count: int = 40) -> list[str]:
        with self._io_lock:
            items = list(self.log)
        return items[-count:]

    def full_log(self) -> str:
        """完整日志文本：优先读取落盘文件（不截断），否则退回内存缓冲。"""
        path = self.log_path
        if path is not None:
            try:
                if path.is_file():
                    return path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                pass
        with self._io_lock:
            return "\n".join(self.log)


class TaskCenter:
    def __init__(self, on_change=None):
        self.on_change = on_change
        self._queue: queue.Queue = queue.Queue()
        self.current: Job | None = None
        self.history: list[Job] = []
        self._lock = threading.Lock()
        threading.Thread(target=self._worker, daemon=True).start()

    def _notify(self) -> None:
        if self.on_change:
            try:
                self.on_change()
            except Exception:
                pass

    def submit(self, job: Job, fn) -> Job:
        self._queue.put((job, fn))
        self._notify()
        return job

    def cancel(self, job: Job | None = None) -> None:
        target = job or self.current
        if target:
            target.cancel()

    def _worker(self) -> None:
        while True:
            job, fn = self._queue.get()
            if job.cancelled:
                job.status = "cancelled"
                continue
            with self._lock:
                self.current = job
            job.status = "running"
            job.started_at = time.time()
            self._notify()
            try:
                fn(job)
            except Cancelled:
                job.status = "cancelled"
            except Exception as exc:  # noqa: BLE001 - 需要把任何失败呈现给 UI
                job.status = "failed"
                job.error = f"{type(exc).__name__}: {exc}"
                job.add_line(traceback.format_exc())
            else:
                if job.status == "running":
                    job.status = "ok"
            finally:
                job.ended_at = time.time()
                job.proc = None
                job.progress = 1.0 if job.status == "ok" else job.progress
                with self._lock:
                    self.current = None
                self.history.append(job)
                if len(self.history) > 40:
                    del self.history[0]
                self._notify()


def _signal_kill(proc: subprocess.Popen) -> None:
    try:
        current_platform().signal_process(proc, "kill")
    except Exception:  # noqa: BLE001 - best effort
        pass


def _kill_process_tree(proc: subprocess.Popen, wait: float = 3.0) -> None:
    if proc is None:
        return
    if proc.poll() is None:
        _signal_kill(proc)
    try:
        proc.wait(timeout=wait)
    except subprocess.TimeoutExpired:
        _signal_kill(proc)
        try:
            proc.kill()
        except OSError:
            pass
        try:
            proc.wait(timeout=1.0)
        except (subprocess.TimeoutExpired, OSError):
            pass
    except OSError:
        pass


def _pump_stream(stream, out_queue: queue.Queue) -> None:
    try:
        while True:
            chunk = stream.readline()
            if not chunk:
                break
            out_queue.put(("line", chunk))
    except (OSError, ValueError):
        pass
    finally:
        try:
            out_queue.put(("eof", b""))
        except Exception:  # noqa: BLE001
            pass


def run_command(
    job: Job,
    cmd: list[str],
    cwd: str | None = None,
    env: dict | None = None,
    on_line=None,
    stdin_text: str | None = None,
) -> int:
    """流式执行命令；按字节读取并解码输出，取消时杀掉整个进程树。"""
    job.add_line("$ " + shlex.join(cmd))
    if job.cancel_event.is_set():
        raise Cancelled()
    platform = current_platform()
    stdin_pipe = subprocess.PIPE if stdin_text is not None else None
    proc = subprocess.Popen(
        cmd,
        cwd=cwd,
        env=env,
        stdin=stdin_pipe,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        **platform.popen_kwargs(),
    )
    job.proc = proc
    reader: threading.Thread | None = None
    out_queue: queue.Queue = queue.Queue()
    cancelled = False
    try:
        platform.adopt_process(proc)
        if stdin_text is not None and proc.stdin is not None:
            try:
                proc.stdin.write(stdin_text.encode("utf-8", errors="replace"))
                proc.stdin.close()
            except (AttributeError, OSError, ValueError):
                pass
        assert proc.stdout is not None
        reader = threading.Thread(
            target=_pump_stream,
            args=(proc.stdout, out_queue),
            name=f"job-{job.kind}-reader",
            daemon=True,
        )
        reader.start()
        last_output = time.monotonic()
        while True:
            if job.cancel_event.is_set():
                cancelled = True
                break
            try:
                kind, payload = out_queue.get(timeout=0.1)
            except queue.Empty:
                # 子进程退出后，若孙进程仍持有管道写端，不要无限等待 EOF。
                if proc.poll() is not None and time.monotonic() - last_output >= 0.5:
                    break
                continue
            if kind == "eof":
                break
            last_output = time.monotonic()
            line = decode_output(payload).rstrip("\r\n")
            job.add_line(line)
            if on_line:
                on_line(line)
        if cancelled:
            _kill_process_tree(proc)
        else:
            while proc.poll() is None:
                if job.cancel_event.is_set():
                    cancelled = True
                    _kill_process_tree(proc)
                    break
                time.sleep(0.05)
        rc = proc.poll()
        if rc is None:
            rc = proc.wait()
    except BaseException:
        _kill_process_tree(proc)
        raise
    finally:
        job.proc = None
        if reader is not None:
            reader.join(timeout=1.0 if cancelled else 0.2)
            if not reader.is_alive() and proc.stdout is not None:
                try:
                    proc.stdout.close()
                except (OSError, ValueError):
                    pass
    if cancelled or job.cancel_event.is_set():
        raise Cancelled()
    return rc if rc is not None else 1


def capture(cmd: list[str], cwd: str | None = None, env: dict | None = None, timeout: float = 30):
    platform = current_platform()
    kwargs = dict(platform.run_kwargs())
    if os.name != "nt":
        # 让 POSIX 上的 signal_process("kill") 能安全地按进程组清理，而不是命中我们自己的进程组。
        kwargs.setdefault("start_new_session", True)
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=cwd,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            **kwargs,
        )
    except FileNotFoundError:
        return 127, f"未找到命令：{cmd[0]}"
    except OSError as exc:
        return 126, str(exc)
    try:
        out, err = proc.communicate(timeout=timeout)
        return proc.returncode, decode_output(out or b"") + decode_output(err or b"")
    except subprocess.TimeoutExpired:
        _kill_process_tree(proc)
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except (OSError, ValueError):
                    pass
        return 124, f"超时：{' '.join(cmd)}"
    except BaseException:
        _kill_process_tree(proc)
        raise
