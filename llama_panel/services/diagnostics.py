"""诊断包与复现命令：纯标准库，不依赖 Qt。"""

from __future__ import annotations

import json
import re
import tempfile
import time
import zipfile
from pathlib import Path

DEFAULT_MAX_FILE_BYTES = 2 * 1024 * 1024
DEFAULT_MAX_TOTAL_BYTES = 8 * 1024 * 1024

_URL_CREDENTIALS_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.\-]*://)([^/\s:@\"']+):([^/\s@\"']+)@")
_AUTH_HEADER_RE = re.compile(
    r"(?i)\b((?:Proxy-)?Authorization[\"']?\s*[:=]\s*[\"']?\s*(?:Bearer|Basic|Token)\s+)([^\s\"',;]+)"
)
_SENSITIVE_KEY_RE = re.compile(r"(?:TOKEN|KEY|SECRET|PASSWORD|PASSWD)", re.IGNORECASE)
_ASSIGNMENT_RE = re.compile(
    r"(?mi)(?P<name>(?<![A-Za-z0-9_])[A-Za-z0-9_.-]*"
    r"(?:TOKEN|KEY|SECRET|PASSWORD|PASSWD)[A-Za-z0-9_.-]*)"
    r"(?P<quote>[\"']?)"
    r"(?P<sep>\s*[:=]\s*)"
    r"(?P<value>\"[^\"\r\n]*\"|'[^'\r\n]*'|[^\s\r\n,;]+)"
)
_TRUNCATION_MARKER_TEXT = "\n... [已截断 {removed} 字节 / truncated {removed} bytes] ...\n"


def is_sensitive_key(name: str) -> bool:
    return bool(_SENSITIVE_KEY_RE.search(str(name or "")))


def _mask_assignment(match: re.Match[str]) -> str:
    value = match.group("value")
    quote = value[0] if value[:1] in ("'", '"') else ""
    return f"{match.group('name')}{match.group('quote')}{match.group('sep')}{quote}***{quote}"


def redact(text: str) -> str:
    """脱敏文本：URL 凭据、Authorization 头、敏感环境变量/配置赋值。"""
    if text is None:
        return ""
    result = str(text)
    result = _URL_CREDENTIALS_RE.sub(r"\1***:***@", result)
    result = _AUTH_HEADER_RE.sub(lambda match: f"{match.group(1)}***", result)
    result = _ASSIGNMENT_RE.sub(_mask_assignment, result)
    return result


redact_text = redact
sanitize = redact


def _redact_value(value, key: str | None = None):
    if key is not None and is_sensitive_key(key):
        return "***"
    if isinstance(value, dict):
        return {str(k): _redact_value(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact_value(item) for item in value]
    if isinstance(value, str):
        return redact(value)
    return value


def redact_env(env: dict | None) -> dict:
    """返回脱敏后的环境变量字典。"""
    if not env:
        return {}
    return {str(key): _redact_value(value, str(key)) for key, value in dict(env).items()}


def redact_data(data):
    """递归脱敏任意 JSON 可序列化结构。"""
    return _redact_value(data)


def _fit_utf8(text: str, limit: int) -> str:
    data = text.encode("utf-8", errors="replace")
    if len(data) <= limit:
        return text
    if limit <= 0:
        return ""
    return data[:limit].decode("utf-8", errors="ignore")


def _truncate_utf8(text: str, limit: int) -> tuple[str, int]:
    data = text.encode("utf-8", errors="replace")
    if len(data) <= limit:
        return text, 0
    removed = len(data) - max(0, limit)
    if limit <= 0:
        return "", removed
    marker = _TRUNCATION_MARKER_TEXT.format(removed=removed)
    marker_bytes = marker.encode("utf-8")
    if len(marker_bytes) >= limit:
        return data[:limit].decode("utf-8", errors="ignore"), removed
    remaining = limit - len(marker_bytes)
    head_budget = remaining // 4
    tail_budget = remaining - head_budget
    head = data[:head_budget].decode("utf-8", errors="ignore")
    tail = data[-tail_budget:].decode("utf-8", errors="ignore") if tail_budget > 0 else ""
    return _fit_utf8(head + marker + tail, limit), removed


def _read_text_file(path: Path, limit: int) -> tuple[str, int]:
    """读取文本文件（UTF-8，替换非法字节），超大文件只读首尾并截断。"""
    size = path.stat().st_size
    if size <= limit:
        return path.read_bytes().decode("utf-8", errors="replace"), 0
    if limit <= 0:
        return "", size
    marker = _TRUNCATION_MARKER_TEXT.format(removed=0)
    marker_budget = min(len(marker.encode("utf-8")), max(0, limit // 4))
    body_budget = max(0, limit - marker_budget)
    head_budget = body_budget // 4
    tail_budget = body_budget - head_budget
    with open(path, "rb") as handle:
        head = handle.read(head_budget) if head_budget else b""
        if tail_budget:
            handle.seek(max(0, size - tail_budget))
            tail = handle.read(tail_budget)
        else:
            tail = b""
    removed = max(0, size - len(head) - len(tail))
    marker = _TRUNCATION_MARKER_TEXT.format(removed=removed)
    text = head.decode("utf-8", errors="ignore") + marker + tail.decode("utf-8", errors="ignore")
    return _fit_utf8(text, limit), removed


def _quote_arg(value) -> str:
    text = str(value)
    if text == "":
        return '""'
    if re.search(r"[\s\"&|<>^()%!$`']", text):
        return '"' + text.replace('"', '\\"') + '"'
    return text


def _quote_path(value) -> str:
    return '"' + str(value).replace('"', '\\"') + '"'


def is_multi_config_generator(generator: str) -> bool:
    lowered = str(generator or "").lower()
    return lowered.startswith("visual studio") or lowered == "xcode"


def build_repro_command(profile, variables, repo_path, build_dir) -> str:
    """生成可复制的 cmake 配置/构建复现说明（路径正确引用，env 已脱敏，不执行）。"""
    profile = profile or {}
    if variables is None:
        variables = profile.get("cmake_vars") or {}
    variables = dict(variables or {})
    generator = str(profile.get("generator") or "")
    lines: list[str] = ["# llama-panel 复现命令（在仓库/构建环境就绪后手工执行）"]
    env = profile.get("env") or {}
    if isinstance(env, dict) and env:
        lines.append("# 需要设置的环境变量（敏感值已脱敏）：")
        for key, value in redact_env(env).items():
            lines.append(f"export {key}={_quote_arg(value)}")
    lines.append("")
    configure = ["cmake", "-S", _quote_path(repo_path), "-B", _quote_path(build_dir)]
    if generator:
        configure += ["-G", _quote_arg(generator)]
        if generator.lower().startswith("visual studio"):
            configure += ["-A", "x64"]
    for key, value in variables.items():
        value_text = "***" if is_sensitive_key(str(key)) else str(value)
        configure.append(_quote_arg(f"-D{key}={value_text}"))
    lines.append(" ".join(configure))
    build = ["cmake", "--build", _quote_path(build_dir)]
    jobs = profile.get("jobs")
    if jobs not in (None, ""):
        try:
            jobs_value = str(int(jobs))
        except (TypeError, ValueError):
            jobs_value = str(jobs)
        build += ["--parallel", jobs_value]
    if is_multi_config_generator(generator):
        build += ["--config", "Release"]
    lines.append(" ".join(build))
    return redact("\n".join(lines))


def _default_dest() -> Path:
    name = f"llama-panel-diagnostics-{time.strftime('%Y%m%d-%H%M%S')}.zip"
    return Path(tempfile.gettempdir()) / name


def build_diagnostic_bundle(
    dest: str | Path | None = None,
    *,
    output_path: str | Path | None = None,
    job=None,
    log_path: str | Path | None = None,
    log_text: str | None = None,
    environment: dict | None = None,
    tools: dict | None = None,
    profile: dict | None = None,
    build_vars: dict | None = None,
    repo_path: str | None = None,
    build_dir: str | None = None,
    cmake_cache: str | None = None,
    cmake_cache_path: str | Path | None = None,
    repro_command: str | None = None,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
) -> Path:
    """生成脱敏诊断包 zip，返回生成路径。"""
    if max_file_bytes <= 0:
        raise ValueError("max_file_bytes 必须大于 0")
    if max_total_bytes <= 0:
        raise ValueError("max_total_bytes 必须大于 0")
    if dest is None:
        dest = output_path
    dest_path = Path(dest) if dest is not None else _default_dest()
    dest_path.parent.mkdir(parents=True, exist_ok=True)

    manifest_reserve = min(1024, max(64, max_total_bytes // 8))
    content_budget = max(0, max_total_bytes - manifest_reserve)
    entries: dict[str, bytes] = {}
    file_records: list[dict] = []
    skipped: list[str] = []
    used = 0

    def add_text(name: str, text: str) -> None:
        nonlocal used
        remaining = content_budget - used
        if remaining <= 0:
            skipped.append(name)
            return
        limit = min(max_file_bytes, remaining)
        original_bytes = len((text or "").encode("utf-8", errors="replace"))
        truncated_text, removed = _truncate_utf8(text or "", limit)
        data = truncated_text.encode("utf-8", errors="replace")
        if not data:
            skipped.append(name)
            return
        entries[name] = data
        used += len(data)
        file_records.append(
            {
                "name": name,
                "original_bytes": original_bytes,
                "stored_bytes": len(data),
                "truncated": removed > 0,
            }
        )

    # 1) Job 日志（优先完整落盘文件）
    log_source_text: str | None = None
    source_path: Path | None = None
    if log_path is not None:
        source_path = Path(log_path)
    elif job is not None and getattr(job, "log_path", None):
        source_path = Path(job.log_path)
    log_limit = min(max_file_bytes, max(0, content_budget))
    if log_text is not None:
        log_source_text = redact(log_text)
    elif source_path is not None and source_path.is_file():
        try:
            raw_log, _removed = _read_text_file(source_path, log_limit)
            log_source_text = redact(raw_log)
        except OSError:
            log_source_text = None
    if log_source_text is None and job is not None:
        try:
            log_source_text = redact("\n".join(job.log))
        except Exception:  # noqa: BLE001
            log_source_text = None
    if log_source_text is not None:
        add_text("job.log", log_source_text)

    # 2) 复现命令
    if repro_command is None and profile is not None:
        repro_command = build_repro_command(
            profile,
            build_vars if build_vars is not None else profile.get("cmake_vars"),
            repo_path if repo_path is not None else profile.get("repo_path", ""),
            build_dir if build_dir is not None else profile.get("build_dir", ""),
        )
    if repro_command is not None:
        add_text("repro_command.txt", redact(repro_command))

    # 3) 环境/工具摘要、profile、build vars
    if environment is not None:
        add_text(
            "environment.json",
            json.dumps(redact_data(environment), ensure_ascii=False, indent=2, default=str),
        )
    if tools is not None:
        add_text(
            "tools.json",
            json.dumps(redact_data(tools), ensure_ascii=False, indent=2, default=str),
        )
    if profile is not None:
        add_text(
            "profile.json",
            json.dumps(redact_data(profile), ensure_ascii=False, indent=2, default=str),
        )
    if build_vars is not None:
        add_text(
            "build_vars.json",
            json.dumps(redact_data(build_vars), ensure_ascii=False, indent=2, default=str),
        )

    # 4) 可选 CMakeCache
    cache_text: str | None = None
    if cmake_cache is not None:
        cache_text = redact(cmake_cache)
    elif cmake_cache_path is not None:
        cache_path = Path(cmake_cache_path)
        if cache_path.is_file():
            try:
                raw_cache, _removed = _read_text_file(cache_path, min(max_file_bytes, content_budget))
                cache_text = redact(raw_cache)
            except OSError:
                cache_text = None
    if cache_text is not None:
        add_text("CMakeCache.txt", cache_text)

    def make_manifest() -> bytes:
        payload = {
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "redacted": True,
            "limits": {
                "max_file_bytes": max_file_bytes,
                "max_total_bytes": max_total_bytes,
            },
            "files": file_records,
            "skipped": skipped,
        }
        data = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        if len(data) + used > max_total_bytes:
            compact = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            if len(compact) < len(data):
                return compact
        return data

    manifest = make_manifest()
    while entries and used + len(manifest) > max_total_bytes:
        removed_name, removed_data = entries.popitem()
        used -= len(removed_data)
        file_records[:] = [record for record in file_records if record["name"] != removed_name]
        skipped.append(removed_name)
        manifest = make_manifest()
    if entries and len(manifest) > max_total_bytes:
        entries.clear()

    with zipfile.ZipFile(dest_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
        archive.writestr("manifest.json", manifest)
    return dest_path


create_diagnostic_bundle = build_diagnostic_bundle
make_diagnostic_bundle = build_diagnostic_bundle
build_bundle = build_diagnostic_bundle
export_diagnostics = build_diagnostic_bundle
