"""后台任务队列：同一时刻只跑一个任务，日志带缓冲，支持取消。"""

from __future__ import annotations

import queue
import shlex
import subprocess
import threading
import time
import traceback
from collections import deque

from ..platform import current as current_platform


class Cancelled(Exception):
    pass


class Job:
    def __init__(self, kind: str, title: str, log_lines: int = 4000):
        self.kind = kind
        self.title = title
        self.status = "queued"  # queued|running|ok|failed|cancelled
        self.progress = -1.0
        self.log: deque[str] = deque(maxlen=log_lines)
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
        for line in (text or "").splitlines() or [""]:
            self.log.append(line.rstrip())

    def cancel(self) -> None:
        self.cancel_event.set()
        proc = self.proc
        if proc and proc.poll() is None:
            current_platform().signal_process(proc, "term")

    def tail(self, count: int = 40) -> list[str]:
        items = list(self.log)
        return items[-count:]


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


def run_command(
    job: Job,
    cmd: list[str],
    cwd: str | None = None,
    env: dict | None = None,
    on_line=None,
    stdin_text: str | None = None,
) -> int:
    """流式执行命令；把输出逐行写入 job.log。取消时杀掉整个进程组。"""
    job.add_line("$ " + shlex.join(cmd))
    platform = current_platform()
    proc = subprocess.Popen(
        cmd,
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        **platform.popen_kwargs(),
    )
    platform.adopt_process(proc)
    job.proc = proc
    if stdin_text is not None:
        try:
            proc.stdin.write(stdin_text)  # type: ignore[union-attr]
            proc.stdin.close()  # type: ignore[union-attr]
        except (AttributeError, OSError):
            pass
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            if job.cancel_event.is_set():
                current_platform().signal_process(proc, "term")
            job.add_line(line.rstrip("\n"))
            if on_line:
                on_line(line.rstrip("\n"))
        rc = proc.wait()
    finally:
        job.proc = None
    if job.cancel_event.is_set():
        raise Cancelled()
    return rc


def capture(cmd: list[str], cwd: str | None = None, env: dict | None = None, timeout: float = 30):
    try:
        proc = subprocess.run(
            cmd,
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            **current_platform().run_kwargs(),
        )
        return proc.returncode, (proc.stdout or "") + (proc.stderr or "")
    except FileNotFoundError:
        return 127, f"未找到命令：{cmd[0]}"
    except subprocess.TimeoutExpired:
        return 124, f"超时：{' '.join(cmd)}"
    except OSError as exc:
        return 126, str(exc)
