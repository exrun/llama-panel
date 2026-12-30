from __future__ import annotations

import pytest

from llama_panel.services import downloader
from llama_panel.services.tasks import Cancelled, Job


class FakeResponse:
    def __init__(self, chunks, headers=None, status=200):
        self._chunks = iter(chunks)
        self.headers = headers or {}
        self.status = status

    def read(self, _size=-1):
        try:
            return next(self._chunks)
        except StopIteration:
            return b""

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakeOpener:
    def __init__(self, response):
        self.response = response
        self.requests = []

    def open(self, request, timeout=None):
        self.requests.append(request)
        return self.response


def test_normalize_proxy_and_labels():
    assert downloader._normalize_proxy("127.0.0.1:7890") == "http://127.0.0.1:7890"
    assert (
        downloader._normalize_proxy("http://user:pass@10.0.0.1:8080/path") == "http://user:pass@10.0.0.1:8080"
    )
    assert downloader._normalize_proxy("socks5://127.0.0.1:1080") == ""
    assert downloader._normalize_proxy("") == ""
    assert downloader.proxy_label("http://user:pass@10.0.0.1:8080") == "10.0.0.1:8080"
    assert downloader.proxy_label("http://127.0.0.1:7890") == "127.0.0.1:7890"


def test_parse_windows_proxy():
    assert downloader.parse_windows_proxy(1, "127.0.0.1:7890") == ["http://127.0.0.1:7890"]
    combined = "http=127.0.0.1:8080;https=127.0.0.1:8443"
    assert downloader.parse_windows_proxy(1, combined) == [
        "http://127.0.0.1:8443",
        "http://127.0.0.1:8080",
    ]
    assert downloader.parse_windows_proxy(0, "127.0.0.1:7890") == []
    assert downloader.parse_windows_proxy("1", "") == []
    socks = "socks=127.0.0.1:1080"
    assert downloader.parse_windows_proxy(1, socks) == []


def test_parse_macos_proxy():
    text = """
<dictionary> {
  HTTPEnable : 1
  HTTPProxy : 127.0.0.1
  HTTPPort : 7890
  HTTPSEnable : 1
  HTTPSProxy : 127.0.0.1
  HTTPSPort : 7890
}
"""
    assert downloader.parse_macos_proxy(text) == ["http://127.0.0.1:7890"]
    assert downloader.parse_macos_proxy("HTTPEnable : 0\n") == []


def _isolate_os_proxies(monkeypatch):
    # OS-level proxy discovery reads the real machine (Windows registry, macOS scutil, GNOME
    # gsettings); stub it out so the test does not depend on the host's proxy configuration.
    monkeypatch.setattr(downloader, "_windows_system_proxies", lambda: [])
    monkeypatch.setattr(downloader, "_macos_system_proxies", lambda: [])
    monkeypatch.setattr(downloader, "_linux_desktop_proxies", lambda: [])


def test_system_proxies_reads_environment(monkeypatch):
    _isolate_os_proxies(monkeypatch)
    for name in (
        "https_proxy",
        "HTTPS_PROXY",
        "http_proxy",
        "HTTP_PROXY",
        "all_proxy",
        "ALL_PROXY",
        "DBUS_SESSION_BUS_ADDRESS",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:7890")
    monkeypatch.setenv("ALL_PROXY", "socks5://127.0.0.1:1080")
    assert downloader.system_proxies() == ["http://127.0.0.1:7890"]


def test_system_proxies_merges_os_settings_after_environment(monkeypatch):
    _isolate_os_proxies(monkeypatch)
    for name in ("https_proxy", "HTTPS_PROXY", "http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:7890")
    monkeypatch.setattr(downloader, "_windows_system_proxies", lambda: ["http://127.0.0.1:7897"])
    assert downloader.system_proxies() == ["http://127.0.0.1:7890", "http://127.0.0.1:7897"]
    assert downloader.system_proxies() == downloader._dedupe_proxies(
        ["http://127.0.0.1:7890", "http://127.0.0.1:7897"]
    )


def test_build_candidates_orders_mirrors_proxy_direct():
    url = "https://github.com/Kitware/CMake/releases/download/v1/file.zip"
    candidates = downloader.build_candidates(url, proxies=["http://127.0.0.1:7890"])
    labels = [candidate["label"] for candidate in candidates]
    kinds = [candidate["kind"] for candidate in candidates]
    assert kinds[:5] == ["mirror"] * 5
    assert kinds[5] == "proxy"
    assert kinds[-1] == "direct"
    assert labels[5] == "系统代理 127.0.0.1:7890"
    assert labels[-1] == "直连"
    assert candidates[0]["url"].startswith("https://")
    assert url in candidates[0]["url"]
    assert candidates[0]["direct"] is True
    assert candidates[5]["proxy"] == "http://127.0.0.1:7890"

    non_github = downloader.build_candidates(
        "https://aka.ms/vs/17/release/vs_BuildTools.exe", proxies=["http://127.0.0.1:7890"]
    )
    assert [c["kind"] for c in non_github] == ["proxy", "direct"]

    api_candidates = downloader.build_candidates(
        "https://api.github.com/repos/Kitware/CMake/releases/latest",
        api=True,
        proxies=[],
    )
    mirror_labels = [c["label"] for c in api_candidates if c["kind"] == "mirror"]
    assert not any("ghproxy.net" in label for label in mirror_labels)
    assert any("gh-proxy.com" in label for label in mirror_labels)


def test_stream_download_updates_progress_and_logs(tmp_path, monkeypatch):
    chunk = b"x" * (128 * 1024)
    response = FakeResponse([chunk] * 8, headers={"Content-Length": str(8 * len(chunk))})
    opener = FakeOpener(response)
    monkeypatch.setattr(downloader, "_make_opener", lambda candidate: opener)
    dest = tmp_path / "file.bin"
    job = Job("toolchain", "test")
    candidate = {"label": "国内镜像 test", "url": "https://example.invalid/file.bin"}
    downloader._stream_download(job, candidate, dest, "file.bin", 0, (0.1, 0.9))
    assert dest.stat().st_size == 8 * len(chunk)
    assert not dest.with_name("file.bin.part").exists()
    assert job.progress == pytest.approx(0.9)
    assert any("100%" in line and "MB/s" in line for line in job.log)
    assert any("下载完成" in line for line in job.log)
    assert len([line for line in job.log if "剩余约" in line or "100%" in line]) >= 1


def test_stream_download_size_mismatch_and_cancel(tmp_path, monkeypatch):
    response = FakeResponse([b"12345"], headers={"Content-Length": "5"})
    monkeypatch.setattr(downloader, "_make_opener", lambda candidate: FakeOpener(response))
    dest = tmp_path / "bad.bin"
    job = Job("toolchain", "test")
    with pytest.raises(downloader.DownloadError):
        downloader._stream_download(
            job, {"label": "直连", "url": "https://example.invalid/x"}, dest, "x", 10, (0.1, 0.9)
        )
    assert not dest.exists()
    assert not dest.with_name("bad.bin.part").exists()

    job2 = Job("toolchain", "test")
    job2.cancel_event.set()
    with pytest.raises(Cancelled):
        downloader._stream_download(
            job2, {"label": "直连", "url": "https://example.invalid/x"}, dest, "x", 0, (0.1, 0.9)
        )


def test_download_file_picks_fastest_and_falls_back(tmp_path, monkeypatch):
    candidates = [
        {"label": "国内镜像 slow", "url": "m-slow", "direct": True, "kind": "mirror"},
        {"label": "国内镜像 fast", "url": "m-fast", "direct": True, "kind": "mirror"},
        {"label": "系统代理 127.0.0.1:7890", "url": "u", "proxy": "http://127.0.0.1:7890", "kind": "proxy"},
        {"label": "直连", "url": "u", "direct": True, "kind": "direct"},
    ]
    monkeypatch.setattr(downloader, "build_candidates", lambda url, **kwargs: list(candidates))
    results = [
        {"candidate": candidates[0], "ok": True, "speed": 1_000_000, "bytes": 1, "elapsed": 1, "error": ""},
        {"candidate": candidates[1], "ok": True, "speed": 5_000_000, "bytes": 1, "elapsed": 1, "error": ""},
        {"candidate": candidates[2], "ok": False, "speed": 0, "bytes": 0, "elapsed": 1, "error": "refused"},
        {"candidate": candidates[3], "ok": True, "speed": 2_000_000, "bytes": 1, "elapsed": 1, "error": ""},
    ]
    monkeypatch.setattr(downloader, "probe_all", lambda cands: [dict(r) for r in results])
    attempts = []

    def fake_stream(job, candidate, dest, label, expected_size, progress_range):
        attempts.append(candidate["label"])
        if candidate["label"] == "国内镜像 fast" and len(attempts) == 1 and failure["first"]:
            failure["first"] = False
            raise downloader.DownloadError("connection reset")
        dest.write_bytes(b"data")

    failure = {"first": False}
    monkeypatch.setattr(downloader, "_stream_download", fake_stream)
    dest = tmp_path / "out.bin"
    job = Job("toolchain", "test")
    chosen = downloader.download_file(job, "https://github.com/a/b", dest, "out.bin")
    assert chosen["label"] == "国内镜像 fast"
    assert attempts == ["国内镜像 fast"]
    assert any("选择最快线路：国内镜像 fast" in line for line in job.log)
    assert any("系统代理 127.0.0.1:7890：不可用" in line for line in job.log)

    # Fastest route fails mid-download: next fastest route (直连) is used.
    failure["first"] = True
    attempts.clear()
    job2 = Job("toolchain", "test")
    chosen = downloader.download_file(job2, "https://github.com/a/b", dest, "out.bin")
    assert chosen["label"] == "直连"
    assert attempts == ["国内镜像 fast", "直连"]
    assert any("下载失败：connection reset" in line for line in job2.log)


def test_download_file_falls_back_in_priority_order_when_all_probes_fail(tmp_path, monkeypatch):
    candidates = [
        {"label": "国内镜像 a", "url": "m", "direct": True, "kind": "mirror"},
        {"label": "系统代理 p", "url": "u", "proxy": "http://127.0.0.1:7890", "kind": "proxy"},
        {"label": "直连", "url": "u", "direct": True, "kind": "direct"},
    ]
    monkeypatch.setattr(downloader, "build_candidates", lambda url, **kwargs: list(candidates))
    monkeypatch.setattr(
        downloader,
        "probe_all",
        lambda cands: [
            {"candidate": c, "ok": False, "speed": 0, "bytes": 0, "elapsed": 1, "error": "timeout"}
            for c in cands
        ],
    )
    attempts = []

    def fake_stream(job, candidate, dest, label, expected_size, progress_range):
        attempts.append(candidate["label"])
        raise downloader.DownloadError("down")

    monkeypatch.setattr(downloader, "_stream_download", fake_stream)
    with pytest.raises(downloader.DownloadError):
        downloader.download_file(
            Job("toolchain", "test"), "https://github.com/a/b", tmp_path / "x", "x", attempts=1
        )
    assert attempts[0] == "国内镜像 a"
    assert "系统代理 p" in attempts and "直连" in attempts


def test_fetch_json_fastest_skips_failures(monkeypatch):
    candidates = [
        {"label": "国内镜像 bad", "url": "bad"},
        {"label": "直连", "url": "good"},
    ]
    monkeypatch.setattr(downloader, "build_candidates", lambda url, **kwargs: list(candidates))

    def fake_fetch(candidate, timeout):
        if candidate["url"] == "bad":
            return None
        return {"tag_name": "v1"}

    monkeypatch.setattr(downloader, "_fetch_json_candidate", fake_fetch)
    assert downloader.fetch_json_fastest("https://api.github.com/x") == {"tag_name": "v1"}

    monkeypatch.setattr(downloader, "_fetch_json_candidate", lambda candidate, timeout: None)
    with pytest.raises(downloader.DownloadError):
        downloader.fetch_json_fastest("https://api.github.com/x", timeout=0.2)


def test_human_speed_and_size():
    assert downloader.human_speed(512 * 1024) == "512 KB/s"
    assert downloader.human_speed(2 * 1048576) == "2.0 MB/s"
    assert downloader.human_size(512) == "512 B"
    assert downloader.human_size(64 * 1024) == "64 KB"
    assert downloader.human_size(64 * 1048576) == "64.0 MB"
