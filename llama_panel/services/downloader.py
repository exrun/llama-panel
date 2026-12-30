"""Fastest-route HTTP downloads: China GitHub mirrors, system proxy and direct.

For every download the available routes are speed-tested concurrently, the fastest working
route is selected and used to stream the file with progress updates (job.progress + log
lines). Failed routes fall back to the next-fastest route in order.
"""

from __future__ import annotations

import concurrent.futures
import json
import os
import shutil
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

from ..platform.base import run as run_tool
from .tasks import Cancelled

GITHUB_MIRRORS = [
    {"name": "ghproxy.net", "prefix": "https://ghproxy.net/", "api": False},
    {"name": "gh-proxy.com", "prefix": "https://gh-proxy.com/", "api": True},
    {"name": "ghfast.top", "prefix": "https://ghfast.top/", "api": True},
    {"name": "github.moeyy.xyz", "prefix": "https://github.moeyy.xyz/", "api": True},
    {"name": "gh.llkk.cc", "prefix": "https://gh.llkk.cc/", "api": True},
]
MIRROR_PREFIXES = (
    "https://github.com/",
    "https://api.github.com/",
    "https://raw.githubusercontent.com/",
)
PROBE_BYTES = 384 * 1024
PROBE_TIMEOUT = 5.0


class DownloadError(RuntimeError):
    pass


def is_github_url(url: str) -> bool:
    return url.startswith(MIRROR_PREFIXES)


def human_speed(bytes_per_second: float) -> str:
    if bytes_per_second >= 1024 * 1024:
        return f"{bytes_per_second / 1048576:.1f} MB/s"
    return f"{bytes_per_second / 1024:.0f} KB/s"


def human_size(num_bytes: float) -> str:
    if num_bytes >= 1024 * 1024:
        return f"{num_bytes / 1048576:.1f} MB"
    if num_bytes >= 1024:
        return f"{num_bytes / 1024:.0f} KB"
    return f"{int(num_bytes)} B"


def _normalize_proxy(value: str) -> str:
    value = (value or "").strip().strip('"')
    if not value:
        return ""
    if "://" not in value:
        value = "http://" + value
    try:
        parts = urllib.parse.urlsplit(value)
        port = parts.port
    except ValueError:
        return ""
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https") or not parts.hostname:
        return ""
    host = parts.hostname
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    netloc = host
    if port:
        netloc = f"{host}:{port}"
    if parts.username:
        userinfo = parts.username
        if parts.password:
            userinfo += f":{parts.password}"
        netloc = f"{userinfo}@{netloc}"
    return f"{scheme}://{netloc}"


def proxy_label(proxy: str) -> str:
    """Human label for logs without credentials."""
    try:
        parts = urllib.parse.urlsplit(proxy)
    except ValueError:
        return proxy
    host = parts.hostname or proxy
    try:
        port = parts.port
    except ValueError:
        port = None
    return f"{host}:{port}" if port else host


def _dedupe_proxies(values) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        normalized = _normalize_proxy(value)
        if normalized and normalized.lower() not in seen:
            seen.add(normalized.lower())
            result.append(normalized)
    return result


def parse_windows_proxy(enabled, server) -> list[str]:
    try:
        is_enabled = bool(int(enabled))
    except (TypeError, ValueError):
        is_enabled = str(enabled).strip().lower() in ("1", "true", "yes")
    if not is_enabled or not server:
        return []
    raw = str(server).strip()
    candidates: list[str] = []
    if "=" in raw:
        mapping: dict[str, str] = {}
        for part in raw.split(";"):
            if "=" in part:
                key, value = part.split("=", 1)
                mapping[key.strip().lower()] = value.strip()
        for key in ("https", "http"):
            if mapping.get(key):
                candidates.append(mapping[key])
        if not candidates:
            for key, value in mapping.items():
                if "socks" not in key:
                    candidates.append(value)
    else:
        candidates.append(raw)
    return _dedupe_proxies(candidates)


def parse_macos_proxy(text: str) -> list[str]:
    data: dict[str, str] = {}
    for line in (text or "").splitlines():
        if ":" in line:
            key, value = line.split(":", 1)
            data[key.strip()] = value.strip()
    candidates: list[str] = []
    for scheme in ("HTTPS", "HTTP"):
        if data.get(f"{scheme}Enable") == "1":
            host = data.get(f"{scheme}Proxy", "")
            port = data.get(f"{scheme}Port", "")
            if host and port:
                candidates.append(f"http://{host}:{port}")
    return _dedupe_proxies(candidates)


def _windows_system_proxies() -> list[str]:
    if sys.platform != "win32":
        return []
    try:
        import winreg
    except ImportError:
        return []
    found: list[str] = []
    locations = (
        (
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
        ),
        (
            winreg.HKEY_LOCAL_MACHINE,
            r"SOFTWARE\Microsoft\Windows\CurrentVersion\Internet Settings",
        ),
    )
    for hive, path in locations:
        try:
            with winreg.OpenKey(hive, path) as key:
                try:
                    enabled, _kind = winreg.QueryValueEx(key, "ProxyEnable")
                except OSError:
                    enabled = 0
                try:
                    server, _kind = winreg.QueryValueEx(key, "ProxyServer")
                except OSError:
                    server = ""
        except OSError:
            continue
        found.extend(parse_windows_proxy(enabled, server))
    return found


def _macos_system_proxies() -> list[str]:
    if sys.platform != "darwin" or not shutil.which("scutil"):
        return []
    rc, out = run_tool(["scutil", "--proxy"], 3)
    if rc != 0:
        return []
    return parse_macos_proxy(out)


def _linux_desktop_proxies() -> list[str]:
    if not sys.platform.startswith("linux"):
        return []
    if not os.environ.get("DBUS_SESSION_BUS_ADDRESS") or not shutil.which("gsettings"):
        return []
    rc, out = run_tool(["gsettings", "get", "org.gnome.system.proxy", "mode"], 2)
    if rc != 0 or "manual" not in out:
        return []
    candidates: list[str] = []
    for schema in ("https", "http"):
        rc_host, host_out = run_tool(["gsettings", "get", f"org.gnome.system.proxy.{schema}", "host"], 2)
        rc_port, port_out = run_tool(["gsettings", "get", f"org.gnome.system.proxy.{schema}", "port"], 2)
        if rc_host != 0 or rc_port != 0:
            continue
        host = host_out.strip().strip("'\"")
        port = port_out.strip().strip("'\"")
        if host and port:
            candidates.append(f"http://{host}:{port}")
    return _dedupe_proxies(candidates)


def system_proxies() -> list[str]:
    """Detect system proxy settings from environment variables and the OS."""
    values: list[str] = []
    for name in (
        "https_proxy",
        "HTTPS_PROXY",
        "http_proxy",
        "HTTP_PROXY",
        "all_proxy",
        "ALL_PROXY",
    ):
        value = os.environ.get(name)
        if value:
            values.append(value)
    values.extend(_windows_system_proxies())
    values.extend(_macos_system_proxies())
    values.extend(_linux_desktop_proxies())
    return _dedupe_proxies(values)


def build_candidates(
    url: str,
    *,
    api: bool = False,
    proxies: list[str] | None = None,
    include_mirrors: bool = True,
) -> list[dict]:
    if proxies is None:
        proxies = system_proxies()
    candidates: list[dict] = []
    if include_mirrors and is_github_url(url):
        for mirror in GITHUB_MIRRORS:
            if api and not mirror.get("api"):
                continue
            candidates.append(
                {
                    "label": f"国内镜像 {mirror['name']}",
                    "url": mirror["prefix"] + url,
                    "proxy": None,
                    "direct": True,
                    "kind": "mirror",
                }
            )
    for proxy in proxies:
        candidates.append(
            {
                "label": f"系统代理 {proxy_label(proxy)}",
                "url": url,
                "proxy": proxy,
                "direct": False,
                "kind": "proxy",
            }
        )
    candidates.append(
        {
            "label": "直连",
            "url": url,
            "proxy": None,
            "direct": True,
            "kind": "direct",
        }
    )
    return candidates


def _make_opener(candidate: dict):
    if candidate.get("direct") or not candidate.get("proxy"):
        return urllib.request.build_opener(urllib.request.ProxyHandler({}))
    proxy = candidate["proxy"]
    return urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))


def probe_candidate(candidate: dict, timeout: float = PROBE_TIMEOUT, probe_bytes: int = PROBE_BYTES):
    started = time.monotonic()
    result = {
        "candidate": candidate,
        "ok": False,
        "bytes": 0,
        "elapsed": 0.0,
        "speed": 0.0,
        "error": "",
    }
    try:
        request = urllib.request.Request(
            candidate["url"],
            headers={
                "User-Agent": "llama-panel",
                "Range": f"bytes=0-{probe_bytes - 1}",
                "Accept-Encoding": "identity",
            },
        )
        opener = _make_opener(candidate)
        deadline = started + timeout
        with opener.open(request, timeout=timeout) as response:
            status = getattr(response, "status", 200)
            if status not in (200, 206):
                result["error"] = f"HTTP {status}"
                return result
            received = 0
            while received < probe_bytes and time.monotonic() < deadline:
                chunk = response.read(min(64 * 1024, probe_bytes - received))
                if not chunk:
                    break
                received += len(chunk)
        elapsed = max(time.monotonic() - started, 1e-3)
        result["bytes"] = received
        result["elapsed"] = elapsed
        if received > 0:
            result["ok"] = True
            result["speed"] = received / elapsed
        else:
            result["error"] = "没有收到数据"
    except Exception as exc:  # noqa: BLE001 - every probe failure is a failed route
        result["elapsed"] = max(time.monotonic() - started, 1e-3)
        text = str(exc).strip()
        result["error"] = f"{type(exc).__name__}: {text}" if text else type(exc).__name__
    return result


def probe_all(candidates: list[dict], timeout: float = PROBE_TIMEOUT) -> list[dict]:
    if not candidates:
        return []
    results: list[dict] = []
    workers = min(8, len(candidates))
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
        futures = [executor.submit(probe_candidate, candidate, timeout) for candidate in candidates]
        for future in concurrent.futures.as_completed(futures):
            try:
                results.append(future.result())
            except Exception as exc:  # noqa: BLE001
                results.append(
                    {
                        "candidate": {},
                        "ok": False,
                        "bytes": 0,
                        "elapsed": 0.0,
                        "speed": 0.0,
                        "error": str(exc),
                    }
                )
    return results


def _fetch_json_candidate(candidate: dict, timeout: float):
    request = urllib.request.Request(
        candidate["url"],
        headers={
            "User-Agent": "llama-panel",
            "Accept": "application/vnd.github+json",
            "Accept-Encoding": "identity",
        },
    )
    opener = _make_opener(candidate)
    with opener.open(request, timeout=timeout) as response:
        if getattr(response, "status", 200) != 200:
            return None
        data = response.read(4 * 1024 * 1024)
        if len(data) >= 4 * 1024 * 1024:
            return None
        payload = json.loads(data.decode("utf-8"))
        if not isinstance(payload, dict):
            return None
        return payload


def fetch_json_fastest(url: str, timeout: float = 8.0, proxies: list[str] | None = None) -> dict:
    candidates = build_candidates(url, api=True, proxies=proxies)
    executor = concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(candidates)))
    futures = [executor.submit(_fetch_json_candidate, candidate, timeout) for candidate in candidates]
    try:
        for future in concurrent.futures.as_completed(futures, timeout=timeout + 1.5):
            try:
                payload = future.result()
            except Exception:  # noqa: BLE001 - try the next route
                continue
            if payload is not None:
                return payload
    except concurrent.futures.TimeoutError:
        pass
    finally:
        executor.shutdown(wait=False, cancel_futures=True)
    raise DownloadError("无法连接 GitHub API（已尝试国内镜像、系统代理与直连）")


def _stream_download(
    job,
    candidate: dict,
    dest: Path,
    label: str,
    expected_size: int,
    progress_range: tuple[float, float],
):
    temp = dest.with_name(dest.name + ".part")
    opener = _make_opener(candidate)
    request = urllib.request.Request(
        candidate["url"],
        headers={"User-Agent": "llama-panel", "Accept-Encoding": "identity"},
    )
    started = time.monotonic()
    start_prog, end_prog = progress_range
    try:
        with opener.open(request, timeout=30) as response, open(temp, "wb") as handle:
            status = getattr(response, "status", 200)
            if status not in (200, 206):
                raise DownloadError(f"HTTP {status}")
            total = int(response.headers.get("Content-Length") or 0) or int(expected_size or 0)
            done = 0
            last_pct = 0
            last_log = started
            last_log_bytes = 0
            while True:
                if job.cancel_event.is_set():
                    raise Cancelled()
                chunk = response.read(128 * 1024)
                if not chunk:
                    break
                handle.write(chunk)
                done += len(chunk)
                now = time.monotonic()
                elapsed = max(now - started, 0.05)
                speed = done / elapsed
                if total:
                    fraction = min(1.0, done / total)
                    job.progress = start_prog + (end_prog - start_prog) * fraction
                    percent = int(done * 100 / total)
                    if percent - last_pct >= 5 or now - last_log >= 2.0 or done >= total:
                        last_pct = percent
                        last_log = now
                        eta = int((total - done) / speed) if speed > 0 and done < total else 0
                        eta_text = f"，剩余约 {eta} 秒" if eta > 0 else ""
                        job.add_line(
                            f"  {label}：{percent}% · {human_size(done)}/{human_size(total)}"
                            f" · {human_speed(speed)}{eta_text}"
                        )
                else:
                    job.progress = -1.0
                    if now - last_log >= 2.0 or done - last_log_bytes >= 2 * 1048576:
                        last_log = now
                        last_log_bytes = done
                        job.add_line(f"  {label}：已下载 {human_size(done)} · {human_speed(speed)}")
            if done == 0:
                raise DownloadError("服务器没有返回数据")
            if expected_size and done != int(expected_size):
                raise DownloadError(f"文件大小不符（期望 {int(expected_size)} 字节，实际 {done} 字节）")
        temp.replace(dest)
        elapsed = time.monotonic() - started
        size = dest.stat().st_size
        job.add_line(
            f"下载完成：{label}（{human_size(size)}，{elapsed:.1f} 秒，"
            f"{human_speed(size / max(elapsed, 0.05))}）"
        )
        if total:
            job.progress = max(job.progress, end_prog)
        else:
            job.progress = end_prog
    except Cancelled:
        temp.unlink(missing_ok=True)
        raise
    except DownloadError:
        temp.unlink(missing_ok=True)
        raise
    except Exception as exc:  # noqa: BLE001
        temp.unlink(missing_ok=True)
        raise DownloadError(str(exc)) from exc


def download_file(
    job,
    url: str,
    dest: Path,
    label: str,
    expected_size: int = 0,
    progress_range: tuple[float, float] | None = None,
    include_mirrors: bool = True,
    attempts: int = 2,
):
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if progress_range is None:
        progress_range = getattr(job, "_progress_range", (0.02, 0.90))
    start_prog, end_prog = progress_range
    candidates = build_candidates(url, include_mirrors=include_mirrors)
    job.progress = -1.0
    job.add_line(f"准备下载 {label}")
    job.add_line("正在测试下载线路：国内镜像 / 系统代理 / 直连 …")
    results = probe_all(candidates)
    results.sort(key=lambda item: (item["ok"], item["speed"]), reverse=True)
    for result in results:
        candidate = result["candidate"]
        if not candidate:
            continue
        if result["ok"]:
            job.add_line(f"  {candidate['label']}：{human_speed(result['speed'])}")
        else:
            job.add_line(f"  {candidate['label']}：不可用（{result['error'] or '连接失败'}）")
    usable = [r for r in results if r["ok"] and r["speed"] > 0 and r["candidate"]]
    ordered = [r["candidate"] for r in usable]
    for candidate in candidates:
        if candidate not in ordered:
            ordered.append(candidate)
    if usable:
        best = usable[0]
        job.add_line(f"选择最快线路：{best['candidate']['label']}（{human_speed(best['speed'])}）")
    else:
        job.add_line("测速未发现可用线路，按 国内镜像 → 系统代理 → 直连 顺序重试…")
    last_error: Exception | None = None
    for round_index in range(max(1, attempts)):
        for candidate in ordered:
            if job.cancel_event.is_set():
                raise Cancelled()
            try:
                job.add_line(f"使用 {candidate['label']} 下载 {label} …")
                _stream_download(job, candidate, dest, label, expected_size, (start_prog, end_prog))
                return candidate
            except Cancelled:
                raise
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                job.add_line(f"{candidate['label']} 下载失败：{exc}")
        if round_index + 1 < attempts:
            job.add_line("所有线路尝试失败，正在重试…")
            time.sleep(1.5)
    raise DownloadError(f"下载 {label} 失败：{last_error}")
