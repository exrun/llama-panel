"""版本（Install）：登记、探测、导入、删除。"""

from __future__ import annotations

import os
import re
import shutil
import time
from pathlib import Path

from ..platform import current as current_platform
from . import config
from .tasks import capture

VERSION_TIMEOUT = 25
DEVICES_TIMEOUT = 40
GPU_BACKENDS = ("hip", "cuda", "vulkan", "metal")

_BACKEND_ALIASES = {
    "rocm": "hip",
    "amd": "hip",
    "mtl": "metal",
}

_DEVICE_RE = re.compile(r"^\s*(ROCm|Vulkan|CUDA|Metal|MTL|SYCL|CPU|GPU)\s*(\d*):\s+(.+?)\s*$")
_VERSION_RE = re.compile(r"\bversion\b\s*[:=]", re.IGNORECASE)
_COMMIT_RE = re.compile(r"\bcommit\s+([0-9a-f]{7,40})\b", re.IGNORECASE)
_PAREN_HASH_RE = re.compile(r"\(([0-9a-f]{7,40})\)", re.IGNORECASE)
_LOOSE_HASH_RE = re.compile(r"(?<![0-9a-f])(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}(?![0-9a-f])", re.IGNORECASE)


def normalize_backend(value: str | None) -> str:
    """Normalize a backend name (``rocm`` -> ``hip``, ``mtl`` -> ``metal``)."""
    text = str(value or "").strip().lower()
    if not text:
        return ""
    return _BACKEND_ALIASES.get(text, text)


def _bin(bindir: Path, name: str) -> Path:
    """Resolve an executable name for the current platform (.exe on Windows)."""
    return bindir / (name + current_platform().exe_suffix())


def _coerce_path_list(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (str, os.PathLike)):
        items = [value]
    elif isinstance(value, dict):
        return []
    else:
        try:
            items = list(value)
        except TypeError:
            items = [value]
    paths: list[str] = []
    for item in items:
        if isinstance(item, (list, tuple, set, frozenset)):
            paths.extend(_coerce_path_list(item))
            continue
        if item is None:
            continue
        text = os.fspath(item) if isinstance(item, os.PathLike) else str(item)
        text = text.strip()
        if text:
            paths.append(text)
    return paths


def _runtime_path_map(value, default_var: str) -> dict[str, list[str]]:
    """Normalize runtime path records (list[str] or dict[env_var, paths]) to a map."""
    result: dict[str, list[str]] = {}
    if not value:
        return result
    if isinstance(value, dict):
        for key, item in value.items():
            var = str(key or "").strip()
            if not var:
                continue
            paths = _coerce_path_list(item)
            if paths:
                result.setdefault(var, []).extend(paths)
        return result
    paths = _coerce_path_list(value)
    if paths:
        result.setdefault(default_var, []).extend(paths)
    return result


def _merge_runtime_path_maps(*maps: dict[str, list[str]]) -> dict[str, list[str]]:
    merged: dict[str, list[str]] = {}
    for item in maps:
        for var, paths in (item or {}).items():
            merged.setdefault(var, []).extend(paths)
    return merged


def _existing_env_key(env: dict, var: str) -> str:
    if var in env or os.name != "nt":
        return var
    lowered = var.lower()
    for key in env:
        if str(key).lower() == lowered:
            return str(key)
    return var


def _prepend_env_paths(env: dict, var: str, paths: list[str]) -> None:
    if not paths:
        return
    key = _existing_env_key(env, var)
    existing = str(env.get(key) or "")
    entries = existing.split(os.pathsep) if existing else []
    seen: set[str] = set()
    prefix: list[str] = []
    for path in paths:
        text = str(path).strip()
        if not text:
            continue
        norm = os.path.normcase(text)
        if norm in seen:
            continue
        seen.add(norm)
        prefix.append(text)
    if not prefix:
        return
    # Drop duplicates from the existing value so prepended directories really take priority.
    kept = [part for part in entries if part and os.path.normcase(part) not in seen]
    env[key] = os.pathsep.join(prefix + kept)


def apply_runtime_paths(env: dict, runtime_paths) -> dict:
    """Prepend manifest-recorded runtime paths to ``env`` and return it.

    ``runtime_paths`` may be a list of directories (prepended to the platform library
    environment variable, i.e. ``PATH`` on Windows and ``LD_LIBRARY_PATH``/``DYLD_LIBRARY_PATH``
    elsewhere) or a dict mapping environment variable names to path lists.
    """
    default_var = current_platform().lib_env_var()
    for var, paths in _runtime_path_map(runtime_paths, default_var).items():
        _prepend_env_paths(env, var, paths)
    return env


def _runtime_env(bindir: Path, extra: dict | None = None, runtime_paths=None) -> dict:
    env = os.environ.copy()
    current_platform().prepend_lib_path(env, bindir)
    for key, value in (extra or {}).items():
        if key and value not in (None, ""):
            env[str(key)] = str(value)
    if runtime_paths:
        apply_runtime_paths(env, runtime_paths)
    return env


def runtime_paths_for(backend: str = "", info: dict | None = None) -> list[str]:
    """Return runtime library directories a built install's manifest should record.

    Builder integration (future)::

        meta["runtime_paths"] = installs.runtime_paths_for(profile.get("backend", ""), info)

    ``env_for()`` will prepend these directories ahead of the process environment so runtime
    DLLs/shared libraries (ROCm/CUDA/Vulkan) load even when the build toolchain was only added
    to the build environment.
    """
    if isinstance(backend, dict) and info is None:
        info = backend
        backend = ""
    info = info or {}
    normalized = normalize_backend(backend)
    platform_key = str(info.get("platform") or current_platform().key)
    paths: list[str] = []

    def add(value) -> None:
        if value is None:
            return
        text = str(value).strip()
        if text and text not in paths:
            paths.append(text)

    existing = info.get("runtime_paths") or info.get("runtime_env_paths")
    if isinstance(existing, dict):
        for item in existing.values():
            for path in _coerce_path_list(item):
                add(path)
    elif existing:
        for path in _coerce_path_list(existing):
            add(path)

    def add_dirs(root, subdirs) -> None:
        if not root:
            return
        base = Path(str(root))
        for sub in subdirs:
            add(base / sub)

    rocm = info.get("rocm") or {}
    if normalized in ("", "hip") and rocm.get("path"):
        add_dirs(rocm["path"], ("bin",) if platform_key == "windows" else ("lib", "bin"))

    cuda = info.get("cuda") or {}
    if normalized in ("", "cuda"):
        root = cuda.get("path") or cuda.get("root") or ""
        if not root and cuda.get("nvcc"):
            root = Path(str(cuda["nvcc"])).parent.parent
        if root:
            add_dirs(root, ("bin",) if platform_key == "windows" else ("lib64", "bin"))

    vulkan = info.get("vulkan") or {}
    if normalized in ("", "vulkan"):
        sdk = vulkan.get("sdk") or vulkan.get("path") or ""
        if sdk:
            if platform_key == "windows":
                add_dirs(sdk, ("Bin",))
            else:
                add_dirs(sdk, ("bin", "lib", "lib64"))

    return paths


def find_bindir(root: Path) -> Path | None:
    for candidate in (root, root / "bin"):
        if _bin(candidate, "llama-server").is_file() or _bin(candidate, "llama-cli").is_file():
            return candidate
    return None


def _shorten(text: str, limit: int = 200) -> str:
    value = " ".join(str(text or "").split())
    if len(value) <= limit:
        return value
    return value[: limit - 1] + "…"


def _first_line(text: str) -> str:
    for line in str(text or "").splitlines():
        stripped = line.strip()
        if stripped:
            return _shorten(stripped)
    return ""


def _detail(text: str) -> str:
    first = _first_line(text)
    return f"：{first}" if first else ""


def _parse_commit(version_line: str) -> str:
    for pattern in (_COMMIT_RE, _PAREN_HASH_RE, _LOOSE_HASH_RE):
        match = pattern.search(version_line or "")
        if match:
            return match.group(1) if match.lastindex else match.group(0)
    return ""


def _parse_version_line(version_out: str) -> tuple[str, str]:
    lines = [line.strip() for line in version_out.splitlines() if line.strip()]
    version_line = ""
    for line in lines:
        if _VERSION_RE.search(line):
            version_line = line
            break
    if not version_line:
        for line in lines:
            lowered = line.lower()
            if "build" in lowered and any(ch.isdigit() for ch in line):
                version_line = line
                break
    if not version_line:
        return (lines[0] if lines else ""), ""
    return version_line, _parse_commit(version_line)


def _parse_devices(devices_text: str) -> list[dict]:
    devices: list[dict] = []
    for line in (devices_text or "").splitlines():
        match = _DEVICE_RE.match(line)
        if match:
            devices.append(
                {
                    "id": f"{match.group(1)}{match.group(2)}",
                    "name": match.group(3).strip(),
                }
            )
    return devices


def _detect_backend(devices_text: str, devices: list[dict]) -> str:
    text = devices_text or ""
    if not text.strip():
        return ""
    lowered = text.lower()
    ids = [str(device.get("id", "")).lower() for device in devices]
    if any(ident.startswith("rocm") for ident in ids) or "rocm" in lowered or "hip" in lowered:
        return "hip"
    if any(ident.startswith("vulkan") for ident in ids) or "vulkan" in lowered:
        return "vulkan"
    if any(ident.startswith("cuda") for ident in ids) or "cuda" in lowered:
        return "cuda"
    if any(ident.startswith(("metal", "mtl")) for ident in ids) or "metal" in lowered or "mtl" in lowered:
        return "metal"
    return "cpu"


def _is_gpu_device(device) -> bool:
    if isinstance(device, dict):
        ident = str(device.get("id", ""))
    else:
        ident = str(device or "")
    ident = ident.strip().upper()
    return bool(ident) and not ident.startswith("CPU")


def _device_summary(devices: list[dict]) -> str:
    if not devices:
        return "无"
    return ", ".join(f"{item.get('id', '?')}: {item.get('name', '')}".strip() for item in devices)


def _probe_result(
    *,
    bindir: Path | str = "",
    version_line: str = "",
    commit: str = "",
    devices: list[dict] | None = None,
    backend: str = "",
    detected_backend: str = "",
    expected_backend: str = "",
    errors: list[str] | None = None,
    warnings: list[str] | None = None,
    rc_version: int | None = None,
    rc_devices: int | None = None,
) -> dict:
    error_list = [item for item in (errors or []) if item]
    return {
        "ok": not error_list,
        "error": "；".join(error_list),
        "errors": error_list,
        "warnings": [item for item in (warnings or []) if item],
        "bindir": str(bindir) if bindir else "",
        "version_line": version_line,
        "commit": commit,
        "devices": list(devices or []),
        "backend": backend or "cpu",
        "detected_backend": detected_backend,
        "expected_backend": expected_backend,
        "rc_version": rc_version,
        "rc_devices": rc_devices,
    }


def _capture_safely(cmd: list[str], env: dict, timeout: float) -> tuple[int, str]:
    try:
        rc, output = capture(cmd, env=env, timeout=timeout)
    except OSError as exc:
        return 126, str(exc)
    if not isinstance(rc, int):
        return 126, f"未返回有效退出码：{rc!r} {output or ''}".strip()
    if isinstance(output, bytes):
        output = output.decode("utf-8", errors="replace")
    elif not isinstance(output, str):
        output = str(output or "")
    return rc, output


def probe(
    path: str | Path,
    runtime_env: dict | None = None,
    expected_backend: str | None = None,
    *,
    version_timeout: float = VERSION_TIMEOUT,
    devices_timeout: float = DEVICES_TIMEOUT,
) -> dict:
    """Probe an install directory and report whether it actually runs.

    ``backend`` prefers what ``--list-devices`` reports and falls back to ``expected_backend``
    (then ``cpu``) when no device backend can be detected. ``detected_backend`` is always the
    raw detected value (empty string when probing failed). If ``expected_backend`` is a GPU
    backend and the matching GPU device/backend cannot be confirmed, ``ok`` is False and
    ``errors``/``error`` explain why instead of silently reporting CPU.
    """
    root = Path(path)
    expected = normalize_backend(expected_backend)
    if not root.is_dir():
        return _probe_result(
            backend=expected or "cpu",
            expected_backend=expected,
            errors=[f"目录不存在：{root}"],
        )
    bindir = find_bindir(root)
    if not bindir:
        return _probe_result(
            backend=expected or "cpu",
            expected_backend=expected,
            errors=["目录里没有 llama-server 或 llama-cli"],
        )

    env = _runtime_env(bindir, runtime_env)
    tool = _bin(bindir, "llama-cli")
    if not tool.is_file():
        tool = _bin(bindir, "llama-server")

    errors: list[str] = []
    warnings: list[str] = []
    rc_version, version_out = _capture_safely([str(tool), "--version"], env, version_timeout)
    if rc_version != 0:
        if rc_version == 124:
            errors.append(f"--version 超时（rc=124，{version_timeout}s）")
        elif rc_version >= 124:
            errors.append(f"--version 启动失败（rc={rc_version}）{_detail(version_out)}")
        elif rc_version < 0:
            errors.append(f"--version 被信号终止（rc={rc_version}）{_detail(version_out)}")
        else:
            errors.append(f"--version 失败（退出码 {rc_version}）{_detail(version_out)}")
        return _probe_result(
            bindir=bindir,
            backend=expected or "cpu",
            expected_backend=expected,
            errors=errors,
            warnings=warnings,
            rc_version=rc_version,
        )

    if not version_out.strip():
        errors.append("--version 无输出，无法解析版本/commit")
        return _probe_result(
            bindir=bindir,
            backend=expected or "cpu",
            expected_backend=expected,
            errors=errors,
            warnings=warnings,
            rc_version=rc_version,
        )

    version_line, commit = _parse_version_line(version_out)
    if not version_line or not (_VERSION_RE.search(version_line) or "build" in version_line.lower()):
        version_line = version_line or _first_line(version_out)
        errors.append(f"--version 输出未能解析版本信息{_detail(version_line)}")
    elif not commit:
        errors.append(f"--version 输出未能解析 commit{_detail(version_line)}")

    devices: list[dict] = []
    detected_backend = ""
    rc_devices: int | None = None
    server = _bin(bindir, "llama-server")
    if not server.is_file():
        warnings.append("未找到 llama-server，无法执行 --list-devices 探测设备")
        if expected and expected != "cpu":
            errors.append(f"期望后端 {expected}，但缺少 llama-server，无法确认对应 GPU 设备/后端")
    else:
        rc_devices, devices_text = _capture_safely([str(server), "--list-devices"], env, devices_timeout)
        if rc_devices != 0:
            if rc_devices == 124:
                errors.append(f"--list-devices 超时（rc=124，{devices_timeout}s）")
            elif rc_devices >= 124:
                errors.append(f"--list-devices 启动失败（rc={rc_devices}）{_detail(devices_text)}")
            elif rc_devices < 0:
                errors.append(f"--list-devices 被信号终止（rc={rc_devices}）{_detail(devices_text)}")
            else:
                errors.append(f"--list-devices 失败（退出码 {rc_devices}）{_detail(devices_text)}")
            if expected and expected != "cpu":
                errors.append(f"期望后端 {expected}，但设备探测失败，无法确认 GPU 设备/后端")
        else:
            devices = _parse_devices(devices_text)
            detected_backend = _detect_backend(devices_text, devices)
            if not devices:
                if devices_text.strip():
                    warnings.append("--list-devices 输出中未解析到设备")
                else:
                    warnings.append("--list-devices 无输出，无法确认设备")
            if expected and expected != "cpu":
                gpu_devices = [device for device in devices if _is_gpu_device(device)]
                if detected_backend != expected:
                    errors.append(
                        f"期望后端 {expected}，但探测到的后端为 {detected_backend or '未知'}"
                        f"（设备：{_device_summary(devices)}）"
                    )
                elif not gpu_devices:
                    errors.append(f"期望后端 {expected}，但设备列表为空或只有 CPU")

    backend = detected_backend or expected or "cpu"
    return _probe_result(
        bindir=bindir,
        version_line=version_line,
        commit=commit,
        devices=devices,
        backend=backend,
        detected_backend=detected_backend,
        expected_backend=expected,
        errors=errors,
        warnings=warnings,
        rc_version=rc_version,
        rc_devices=rc_devices,
    )


def manifest_path(path: str | Path) -> Path:
    return Path(path) / "install.json"


def write_manifest(path: str | Path, data: dict) -> None:
    config.atomic_write_json(manifest_path(path), data)


def read_manifest(path: str | Path) -> dict:
    return config.load_json(manifest_path(path), {})


def upsert(cfg: config.Config, install: dict) -> dict:
    existing = cfg.install_by_path(install["path"])
    if existing:
        keep_id = existing.get("id")
        existing.update(install)
        existing["id"] = keep_id
        return existing
    cfg.insert("installs", install)
    if not cfg.settings.get("default_install"):
        cfg.settings["default_install"] = install["id"]
    return install


def import_directory(cfg: config.Config, path: str, name: str = "") -> dict:
    root = Path(os.path.expanduser(path)).resolve()
    probed = probe(root)
    if probed.get("error"):
        raise ValueError(probed["error"])
    install = {
        "id": config.new_id("in"),
        "name": name.strip() or root.name,
        "kind": "imported",
        "path": str(root),
        "bindir": probed["bindir"],
        "backend": probed["backend"],
        "arch": "",
        "commit": probed.get("commit", ""),
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "managed": False,
        "devices": probed.get("devices", []),
        "version_line": probed.get("version_line", ""),
        "toolchain": {},
    }
    upsert(cfg, install)
    cfg.save()
    return install


def remove(cfg: config.Config, install: dict) -> None:
    path = Path(install.get("path", ""))
    if install.get("managed") and path.is_dir():
        try:
            relative = path.resolve().relative_to(config.installs_dir().resolve())
        except ValueError:
            relative = None
        if relative is not None:
            trash = config.installs_dir() / ".trash"
            trash.mkdir(parents=True, exist_ok=True)
            target = trash / f"{int(time.time())}-{path.name}"
            try:
                shutil.move(str(path), str(target))
            except OSError:
                pass
    cfg.remove("installs", install["id"])
    if cfg.settings.get("default_install") == install["id"]:
        cfg.settings["default_install"] = cfg.installs[0]["id"] if cfg.installs else None
    cfg.save()


def set_default(cfg: config.Config, install_id: str) -> None:
    cfg.settings["default_install"] = install_id
    cfg.save()


def valid(install: dict) -> bool:
    path = install.get("path")
    return bool(path) and find_bindir(Path(path)) is not None


def bin_path(install: dict, mode: str = "server") -> Path | None:
    bindir = Path(install.get("bindir") or install.get("path", ""))
    name = "llama-server" if mode == "server" else "llama-cli"
    candidate = _bin(bindir, name)
    if candidate.is_file():
        return candidate
    fallback = _bin(bindir, "llama-cli" if mode == "server" else "llama-server")
    return fallback if fallback.is_file() else None


def env_for(install: dict) -> dict:
    bindir = Path(install.get("bindir") or install.get("path", ""))
    # Builds for an unsupported gfx target (e.g. gfx806 built as gfx803) record the runtime
    # override (HSA_OVERRIDE_GFX_VERSION) in their manifest; apply it whenever the install runs.
    default_var = current_platform().lib_env_var()
    path_maps = []
    for key in ("runtime_paths", "runtime_env_paths"):
        value = install.get(key)
        if value:
            path_maps.append(_runtime_path_map(value, default_var))
    merged = _merge_runtime_path_maps(*path_maps)
    return _runtime_env(bindir, install.get("runtime_env"), merged or None)
