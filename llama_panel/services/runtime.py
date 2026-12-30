"""llama-server 进程托管：日志、健康检查、停止。"""

from __future__ import annotations

import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from ..platform import current as current_platform

HEALTH_TIMEOUT = 300.0


class Server:
    def __init__(
        self,
        argv: list[str],
        cwd: str,
        env: dict,
        port: int,
        host: str,
        log_path: str,
        on_line,
        on_state,
        api_key: str = "",
    ):
        self.argv = argv
        self.cwd = cwd
        self.env = env
        self.port = port
        self.host = host
        self.log_path = log_path
        self.on_line = on_line
        self.on_state = on_state
        self.api_key = api_key
        self.state = "starting"
        self.url = ""
        self.proc: subprocess.Popen | None = None
        self._stopping = False
        self._handle = None
        self.started_at = time.time()
        self._finished_at: float | None = None
        # Health checks go to localhost and must never be routed through an http proxy.
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    # -- 状态 ---------------------------------------------------------
    def _set_state(self, state: str, detail: str = "") -> None:
        if state in ("stopped", "error") and self._finished_at is None:
            # 冻结运行时长，避免停止后还在计时
            self._finished_at = time.time()
        if state == self.state and not detail:
            return
        if detail:
            self._detail = detail
        self.state = state
        self.on_state(self)

    @property
    def active(self) -> bool:
        """进程是否处于运行 / 启动 / 停止过程中。"""
        return self.state in ("starting", "ready", "stopping") and self.alive

    @property
    def detail(self) -> str:
        return getattr(self, "_detail", "")

    @property
    def alive(self) -> bool:
        return bool(self.proc and self.proc.poll() is None)

    @property
    def uptime(self) -> float:
        end = self._finished_at if self._finished_at is not None else time.time()
        return max(0.0, end - self.started_at)

    # -- 启动 ---------------------------------------------------------
    def start(self) -> bool:
        log_path = Path(self.log_path)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        self._handle = open(log_path, "a", encoding="utf-8", buffering=1)
        self._handle.write(f"\n===== {time.strftime('%F %T')} =====\n")
        self._handle.write("$ " + " ".join(self.argv) + "\n")
        try:
            self.proc = subprocess.Popen(
                self.argv,
                cwd=self.cwd,
                env=self.env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                **current_platform().popen_kwargs(),
            )
        except OSError as exc:
            self._set_state("error", str(exc))
            self._close_log()
            return False
        current_platform().adopt_process(self.proc)
        self._set_state("starting")
        threading.Thread(target=self._reader, daemon=True).start()
        threading.Thread(target=self._health, daemon=True).start()
        return True

    def _close_log(self) -> None:
        if self._handle:
            try:
                self._handle.close()
            except OSError:
                pass
            self._handle = None

    def _reader(self) -> None:
        assert self.proc and self.proc.stdout
        for line in self.proc.stdout:
            text = line.rstrip("\n")
            if self._handle:
                self._handle.write(text + "\n")
            self.on_line(text)
        rc = self.proc.wait()
        self._close_log()
        if self._stopping:
            self._set_state("stopped")
        elif rc == 0:
            self._set_state("stopped")
        else:
            self._set_state("error", f"进程退出，返回码 {rc}")

    def _healthy(self) -> bool:
        url = f"http://127.0.0.1:{self.port}/health"
        headers = {}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        request = urllib.request.Request(url, headers=headers)
        try:
            with self._opener.open(request, timeout=1.5) as response:
                return response.status == 200
        except urllib.error.HTTPError as exc:
            return exc.code == 200
        except Exception:  # noqa: BLE001 - 连接拒绝就是还没起来
            return False

    def _health(self) -> None:
        deadline = time.time() + HEALTH_TIMEOUT
        while time.time() < deadline:
            if not self.alive:
                return
            if self._healthy():
                display = self.host if self.host not in ("0.0.0.0", "::") else "127.0.0.1"
                self.url = f"http://{display}:{self.port}"
                self._set_state("ready")
                return
            time.sleep(1.5)
        if self.alive:
            self._set_state("error", "健康检查超时（可能仍在加载模型，看日志确认）")

    # -- 停止 ---------------------------------------------------------
    def stop(self, grace: float = 8.0) -> None:
        if not self.proc or self.proc.poll() is not None:
            self._set_state("stopped")
            return
        self._stopping = True
        self._set_state("stopping")
        self._signal("int")
        if self._wait(grace):
            self._set_state("stopped")
            return
        self._signal("term")
        if self._wait(4.0):
            self._set_state("stopped")
            return
        self._signal("kill")
        self._wait(2.0)
        self._set_state("stopped")

    def _signal(self, name: str) -> None:
        if not self.proc or self.proc.poll() is not None:
            return
        current_platform().signal_process(self.proc, name)

    def _wait(self, timeout: float) -> bool:
        if not self.proc:
            return True
        try:
            self.proc.wait(timeout=timeout)
            return True
        except subprocess.TimeoutExpired:
            return False


def is_port_free(port: int, host: str = "0.0.0.0") -> bool:
    """Check whether a port is free in a way that works on Linux, macOS and Windows.

    SO_REUSEADDR has different semantics across platforms (on Windows/macOS a plain bind may
    succeed while another socket is listening on 127.0.0.1), so probe with a TCP connect first.
    """
    probe_host = "127.0.0.1" if host in ("0.0.0.0", "", "::") else host
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.3)
        try:
            if sock.connect_ex((probe_host, port)) == 0:
                return False
        except OSError:
            pass
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
        if sys.platform == "win32" and exclusive is not None:
            sock.setsockopt(socket.SOL_SOCKET, exclusive, 1)
        else:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, port))
            return True
        except OSError:
            return False


def next_free_port(start: int, limit: int = 200) -> int:
    for offset in range(limit):
        candidate = start + offset
        if candidate > 65535:
            break
        if is_port_free(candidate):
            return candidate
    return start
