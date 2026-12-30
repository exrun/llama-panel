from __future__ import annotations

import os
import sys
import textwrap
import time

from llama_panel.services import runtime

FAKE_SERVER = textwrap.dedent(
    """
    import http.server
    import signal
    import socketserver
    import sys
    import threading

    class FastHTTPServer(http.server.ThreadingHTTPServer):
        # HTTPServer.server_bind calls socket.getfqdn(), which can block for a long time
        # on macOS CI runners before the server starts listening.
        def server_bind(self):
            socketserver.TCPServer.server_bind(self)
            self.server_name = "127.0.0.1"
            self.server_port = self.server_address[1]

    port = int(sys.argv[1])
    mode = sys.argv[2] if len(sys.argv) > 2 else "ok"

    if mode == "fail":
        print("boom: cannot start", flush=True)
        sys.exit(3)

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/health":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"status":"ok"}')
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, *args):
            pass

    server = FastHTTPServer(("127.0.0.1", port), Handler)

    def stop(*_args):
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    print(f"listening on http://127.0.0.1:{port}", flush=True)
    server.serve_forever()
    server.server_close()
    print("bye", flush=True)
    """
)


def wait_for(predicate, timeout=10.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.1)
    return False


def make_server(tmp_path, mode="ok"):
    script = tmp_path / "fake_server.py"
    script.write_text(FAKE_SERVER, encoding="utf-8")
    port = runtime.next_free_port(18200)
    lines = []
    server = runtime.Server(
        argv=[sys.executable, str(script), str(port), mode],
        cwd=str(tmp_path),
        env=os.environ.copy(),
        port=port,
        host="127.0.0.1",
        log_path=str(tmp_path / "server.log"),
        on_line=lines.append,
        on_state=lambda _state: None,
    )
    return server, port, lines


def test_start_health_check_and_stop(tmp_path, monkeypatch):
    # A system proxy must not intercept health checks to localhost.
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("no_proxy", "")
    server, port, lines = make_server(tmp_path)
    assert server.start() is True
    ready = wait_for(lambda: server.state == "ready")
    assert ready, f"state={server.state} detail={server.detail!r} lines={lines[-8:]!r}"
    assert server.url == f"http://127.0.0.1:{port}"
    assert server.active is True
    assert wait_for(lambda: any("listening" in line for line in lines))

    server.stop(grace=5.0)
    assert server.state == "stopped"
    assert server.alive is False
    assert server.active is False
    frozen = server.uptime
    time.sleep(0.2)
    assert server.uptime == frozen
    assert (tmp_path / "server.log").exists()


def test_failed_process_sets_error_state(tmp_path):
    server, _port, _lines = make_server(tmp_path, mode="fail")
    assert server.start() is True
    assert wait_for(lambda: server.state == "error")
    assert "3" in server.detail
    assert server.alive is False


def test_port_helpers(tmp_path):
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen(1)
        port = sock.getsockname()[1]
        assert runtime.is_port_free(port) is False
        other = runtime.next_free_port(port + 1)
        assert other != port
        assert runtime.is_port_free(other) is True
