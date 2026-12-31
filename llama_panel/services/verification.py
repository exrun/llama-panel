"""安装验证：静态探测（installs.probe） + L3 最小推理冒烟测试（纯 stdlib，不依赖 Qt）。"""

from __future__ import annotations

import os
import re
import time
from pathlib import Path

from . import installs


def _default_capture(cmd: list[str], env: dict | None = None, timeout: float = 30):
    # Resolve through installs.capture at call time so tests patching either
    # ``verification.capture`` or ``installs.capture`` can intercept the smoke run.
    return installs.capture(cmd, env=env, timeout=timeout)


capture = _default_capture

GPU_BACKENDS = frozenset({"hip", "cuda", "vulkan", "metal"})
SMOKE_MODEL_ENV = "LLAMA_PANEL_SMOKE_MODEL"
PACKAGE_SMOKE_MODEL = Path(__file__).resolve().parent.parent / "data" / "smoke.gguf"
MAX_EXCERPT_CHARS = 1200

_URL_CRED_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.\-]*://)([^/\s:@\"']+):([^/\s@\"']+)@")
_AUTH_RE = re.compile(
    r"(?i)\b((?:Proxy-)?Authorization[\"']?\s*[:=]\s*[\"']?\s*(?:Bearer|Basic|Token)\s+)([^\s\"',;]+)"
)
_SECRET_ASSIGN_RE = re.compile(
    r"(?mi)(?P<name>(?<![A-Za-z0-9_])[A-Za-z0-9_.-]*"
    r"(?:TOKEN|KEY|SECRET|PASSWORD|PASSWD)[A-Za-z0-9_.-]*)"
    r"(?P<quote>[\"']?)"
    r"(?P<sep>\s*[:=]\s*)"
    r"(?P<value>\"[^\"\r\n]*\"|'[^'\r\n]*'|[^\s\r\n,;]+)"
)
_ERROR_RE = re.compile(
    r"(?i)\b(?:fatal|errors?|failed|failure|abort(?:ed)?|exception|assert(?:ion)?|"
    r"segmentation fault|access violation|terminate called|core dumped|out of memory)\b"
)
_USAGE_RE = re.compile(r"(?im)^\s*usage:\s+|\bshow this help\b|\bprint this help\b")
_COMPLETION_RE = re.compile(
    r"(?i)(?:llama_perf_[a-z_]+|llama_print_timings|\[end of text\]|"
    r"\b(?:prompt\s+)?eval time\b|\btokens per second\b|\bgenerate:\s*\S)"
)
_LOG_LINE_RE = re.compile(
    r"(?i)^\s*(?:[a-z0-9_.\-]+\s*[:=]\s*|\[[^\]]*\]\s*|llama_|ggml_|gguf_|build\b|"
    r"system_info\b|load_|main\s*:|sampling\s*:|generate\s*:|available devices\b|"
    r"using device\b|offloaded\b)"
)
_OFFLOAD_NONE_RE = re.compile(r"(?i)\boffloaded\s+0\s*/\s*\d+\s+layers to GPU\b")


def _shorten(text: str, limit: int = 200) -> str:
    value = " ".join(str(text or "").split())
    if len(value) <= limit:
        return value
    return value[: limit - 1] + "…"


def _sanitize_excerpt(text: str, limit: int = MAX_EXCERPT_CHARS) -> str:
    """Trim and redact output so it is safe to display/store in manifests."""
    if not text:
        return ""
    result = str(text)
    result = _URL_CRED_RE.sub(r"\1***:***@", result)
    result = _AUTH_RE.sub(lambda match: f"{match.group(1)}***", result)

    def mask_assignment(match: re.Match[str]) -> str:
        value = match.group("value")
        quote = value[0] if value[:1] in ("'", '"') else ""
        return f"{match.group('name')}{match.group('quote')}{match.group('sep')}{quote}***{quote}"

    result = _SECRET_ASSIGN_RE.sub(mask_assignment, result)
    if len(result) <= limit:
        return result
    marker = f"\n... [已截断 {len(result) - limit} 字符] ...\n"
    keep = max(0, limit - len(marker))
    if keep <= 0:
        return result[:limit]
    head = keep // 4
    tail = keep - head
    return result[:head] + marker + (result[-tail:] if tail > 0 else "")


def _is_gpu_device(device) -> bool:
    if isinstance(device, dict):
        ident = str(device.get("id", ""))
    else:
        ident = str(device or "")
    ident = ident.strip().upper()
    return bool(ident) and not ident.startswith("CPU")


def _resolve_smoke_model(model_path: str | Path | None = None) -> tuple[Path | None, str]:
    candidates: list[tuple[Path, str]] = []
    if model_path not in (None, ""):
        candidates.append((Path(os.path.expanduser(str(model_path))), "显式模型"))
    env_model = (os.environ.get(SMOKE_MODEL_ENV) or "").strip()
    if env_model:
        candidates.append((Path(os.path.expanduser(env_model)), f"环境变量 {SMOKE_MODEL_ENV}"))
    candidates.append((PACKAGE_SMOKE_MODEL, "包内 smoke 模型"))

    reasons: list[str] = []
    for path, label in candidates:
        try:
            if not path.is_file():
                reasons.append(f"{label}不存在：{path}")
                continue
            if path.stat().st_size <= 0:
                reasons.append(f"{label}文件为空：{path}")
                continue
        except OSError as exc:
            reasons.append(f"{label}无法读取：{path}（{exc}）")
            continue
        return path, ""
    detail = "；".join(reasons)
    error = (
        f"未找到可用的 smoke 模型（{detail}）。请通过 model_path、环境变量 {SMOKE_MODEL_ENV} "
        f"指定最小 GGUF，或放到 {PACKAGE_SMOKE_MODEL}"
    )
    return None, error


def _find_cli(install_path: Path, probed: dict, manifest: dict) -> Path | None:
    bindirs: list[Path] = []
    bindir_text = str(probed.get("bindir") or manifest.get("bindir") or "").strip()
    if bindir_text:
        bindirs.append(Path(bindir_text))
    try:
        discovered = installs.find_bindir(install_path)
    except OSError:
        discovered = None
    if discovered is not None and discovered not in bindirs:
        bindirs.append(discovered)
    if not bindirs and install_path.is_dir():
        bindirs.append(install_path)
    for bindir in bindirs:
        candidate = installs.bin_path({"path": str(install_path), "bindir": str(bindir)}, "cli")
        if candidate is None:
            continue
        # bin_path falls back to llama-server; the smoke command requires llama-cli arguments.
        if candidate.name.lower().startswith("llama-cli"):
            return candidate
    return None


def _line_with_match(text: str, index: int) -> str:
    start = text.rfind("\n", 0, index) + 1
    end = text.find("\n", index)
    if end == -1:
        end = len(text)
    return text[start:end].strip()


def _has_generation_evidence(output: str) -> bool:
    if _COMPLETION_RE.search(output):
        return True
    for line in output.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if _USAGE_RE.search(stripped):
            continue
        if _LOG_LINE_RE.match(stripped):
            continue
        if any(ch.isalnum() for ch in stripped):
            return True
    return False


def _result(
    status: str,
    *,
    backend: str,
    devices: list[dict],
    model: str = "",
    returncode: int | None = None,
    started: float | None = None,
    output: str = "",
    error: str = "",
) -> dict:
    elapsed = round(max(0.0, time.monotonic() - started), 3) if started is not None else 0.0
    return {
        "status": status,
        "backend": backend or "cpu",
        "devices": list(devices or []),
        "model": model,
        "returncode": returncode,
        "elapsed": elapsed,
        "output_excerpt": _sanitize_excerpt(output),
        "error": error,
    }


def _probe_failed(probed: dict) -> bool:
    if "ok" in probed:
        return not bool(probed.get("ok")) or bool(probed.get("error"))
    return bool(probed.get("error"))


def _probe_reason(probed: dict) -> str:
    error = str(probed.get("error") or "").strip()
    if error:
        return error
    errors = probed.get("errors") or []
    if isinstance(errors, (list, tuple)):
        joined = "；".join(str(item) for item in errors if item)
        if joined:
            return joined
    return "安装探测失败（installs.probe）"


def verify_install(
    install_path: str | Path,
    backend: str = "",
    expected_backend: str | None = None,
    model_path: str | Path | None = None,
    runtime_env: dict | None = None,
    timeout: float = 120,
) -> dict:
    """Verify an install: static/startup probe first, then a minimal llama-cli inference run.

    Returns ``{"status": "verified" | "failed" | "unverified", "backend", "devices", "model",
    "returncode", "elapsed", "output_excerpt", "error"}``.

    - ``failed``: probe failed, expected GPU backend/device missing, llama-cli missing, or the
      smoke inference timed out / exited non-zero / printed errors / produced no usable output.
    - ``unverified``: static probe passed but no valid smoke model was available (explicit
      ``model_path``, ``LLAMA_PANEL_SMOKE_MODEL`` env var, or ``llama_panel/data/smoke.gguf``).
      No inference is attempted and the install must not be reported as verified.
    """
    started = time.monotonic()
    root = Path(install_path)
    manifest = installs.read_manifest(root) if root.is_dir() else {}
    if not isinstance(manifest, dict):
        manifest = {}

    claimed = installs.normalize_backend(backend) or installs.normalize_backend(manifest.get("backend"))
    expected = installs.normalize_backend(expected_backend) or claimed

    merged_env: dict[str, str] = {}
    manifest_env = manifest.get("runtime_env")
    if isinstance(manifest_env, dict):
        for key, value in manifest_env.items():
            if key and value not in (None, ""):
                merged_env[str(key)] = str(value)
    if isinstance(runtime_env, dict):
        for key, value in runtime_env.items():
            if key and value not in (None, ""):
                merged_env[str(key)] = str(value)

    probed = installs.probe(
        root,
        runtime_env=merged_env or None,
        expected_backend=expected or None,
    )
    if not isinstance(probed, dict):
        probed = {}
    devices = list(probed.get("devices") or [])
    probed_backend = installs.normalize_backend(probed.get("detected_backend")) or installs.normalize_backend(
        probed.get("backend")
    )
    effective_backend = expected or probed_backend or "cpu"

    if _probe_failed(probed):
        return _result(
            "failed",
            backend=effective_backend,
            devices=devices,
            started=started,
            error=_probe_reason(probed),
        )

    if effective_backend in GPU_BACKENDS:
        gpu_devices = [device for device in devices if _is_gpu_device(device)]
        if not gpu_devices:
            return _result(
                "failed",
                backend=effective_backend,
                devices=devices,
                started=started,
                error=(
                    f"{effective_backend} 后端未探测到 GPU 设备（设备列表为空或只有 CPU），"
                    "无法验证 GPU kernel"
                ),
            )

    model, model_error = _resolve_smoke_model(model_path)
    if model is None:
        return _result(
            "unverified",
            backend=effective_backend,
            devices=devices,
            started=started,
            error=model_error,
        )

    cli = _find_cli(root, probed, manifest)
    if cli is None:
        return _result(
            "failed",
            backend=effective_backend,
            devices=devices,
            model=str(model),
            started=started,
            error="找不到 llama-cli，无法执行最小推理验证",
        )

    use_gpu = effective_backend in GPU_BACKENDS
    ngl = 99 if use_gpu else 0
    cmd = [str(cli), "-m", str(model), "-p", "Hi", "-n", "1", "-ngl", str(ngl)]
    env_install = {
        "path": str(root),
        "bindir": str(probed.get("bindir") or manifest.get("bindir") or root),
        "runtime_env": merged_env,
        "runtime_paths": manifest.get("runtime_paths"),
        "runtime_env_paths": manifest.get("runtime_env_paths"),
    }
    env = installs.env_for(env_install)

    try:
        rc, output = capture(cmd, env=env, timeout=timeout)
    except OSError as exc:
        rc, output = 126, str(exc)
    if isinstance(output, bytes):
        output = output.decode("utf-8", errors="replace")
    elif not isinstance(output, str):
        output = str(output or "")

    if rc is None:
        return _result(
            "failed",
            backend=effective_backend,
            devices=devices,
            model=str(model),
            started=started,
            output=output,
            error="最小推理未返回退出码",
        )
    if not isinstance(rc, int):
        return _result(
            "failed",
            backend=effective_backend,
            devices=devices,
            model=str(model),
            started=started,
            output=output,
            error=f"最小推理未返回有效退出码：{rc!r}",
        )
    if rc == 124:
        return _result(
            "failed",
            backend=effective_backend,
            devices=devices,
            model=str(model),
            returncode=rc,
            started=started,
            output=output,
            error=f"最小推理超时（{timeout}s）",
        )
    if rc >= 124:
        return _result(
            "failed",
            backend=effective_backend,
            devices=devices,
            model=str(model),
            returncode=rc,
            started=started,
            output=output,
            error=f"最小推理启动失败（退出码 {rc}）：{_shorten(output)}",
        )
    if rc != 0:
        return _result(
            "failed",
            backend=effective_backend,
            devices=devices,
            model=str(model),
            returncode=rc,
            started=started,
            output=output,
            error=f"最小推理失败（退出码 {rc}）：{_shorten(output)}",
        )

    if not output.strip():
        return _result(
            "failed",
            backend=effective_backend,
            devices=devices,
            model=str(model),
            returncode=rc,
            started=started,
            output=output,
            error="最小推理无输出",
        )

    error_match = _ERROR_RE.search(output)
    if error_match:
        line = _line_with_match(output, error_match.start())
        return _result(
            "failed",
            backend=effective_backend,
            devices=devices,
            model=str(model),
            returncode=rc,
            started=started,
            output=output,
            error=f"最小推理输出包含错误关键字 {error_match.group(0)!r}：{_shorten(line)}",
        )

    if use_gpu and _OFFLOAD_NONE_RE.search(output):
        return _result(
            "failed",
            backend=effective_backend,
            devices=devices,
            model=str(model),
            returncode=rc,
            started=started,
            output=output,
            error="GPU 后端未将任何层加载到 GPU（offloaded 0），未覆盖 GPU kernel",
        )

    if _USAGE_RE.search(output) and not _COMPLETION_RE.search(output):
        return _result(
            "failed",
            backend=effective_backend,
            devices=devices,
            model=str(model),
            returncode=rc,
            started=started,
            output=output,
            error="最小推理仅输出 usage/help，未执行推理",
        )

    if not _has_generation_evidence(output):
        return _result(
            "failed",
            backend=effective_backend,
            devices=devices,
            model=str(model),
            returncode=rc,
            started=started,
            output=output,
            error="最小推理输出缺少生成内容或正常结束标记（疑似仅日志）",
        )

    return _result(
        "verified",
        backend=effective_backend,
        devices=devices,
        model=str(model),
        returncode=rc,
        started=started,
        output=output,
        error="",
    )


def verification_summary(result: dict | None) -> str:
    """Return a short one-line summary of a ``verify_install`` result for UI/manifests."""
    if not isinstance(result, dict) or not result:
        return "尚未验证"
    status = str(result.get("status") or "").strip()
    backend = str(result.get("backend") or "cpu")
    error = _shorten(str(result.get("error") or ""), 160)
    if status == "verified":
        model = Path(str(result.get("model") or "")).name or "smoke"
        elapsed = result.get("elapsed")
        timing = ""
        if isinstance(elapsed, (int, float)):
            timing = f" · {elapsed:.1f}s"
        return f"验证通过（{backend}，{model}{timing}）"
    if status == "failed":
        return f"验证失败（{backend}）：{error or '未知错误'}"
    if status == "unverified":
        return f"未验证（{backend}）：{error or '缺少 smoke 模型'}"
    return f"验证状态 {status or '未知'}（{backend}）"
