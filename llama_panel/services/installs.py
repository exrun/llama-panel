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


def _bin(bindir: Path, name: str) -> Path:
    """Resolve an executable name for the current platform (.exe on Windows)."""
    return bindir / (name + current_platform().exe_suffix())


def _runtime_env(bindir: Path, extra: dict | None = None) -> dict:
    env = os.environ.copy()
    current_platform().prepend_lib_path(env, bindir)
    for key, value in (extra or {}).items():
        if key and value not in (None, ""):
            env[str(key)] = str(value)
    return env


def find_bindir(root: Path) -> Path | None:
    for candidate in (root, root / "bin"):
        if _bin(candidate, "llama-server").is_file() or _bin(candidate, "llama-cli").is_file():
            return candidate
    return None


def probe(path: str | Path, runtime_env: dict | None = None) -> dict:
    root = Path(path)
    if not root.is_dir():
        return {"error": f"目录不存在：{root}"}
    bindir = find_bindir(root)
    if not bindir:
        return {"error": "目录里没有 llama-server 或 llama-cli"}

    env = _runtime_env(bindir, runtime_env)
    tool = _bin(bindir, "llama-cli")
    if not tool.is_file():
        tool = _bin(bindir, "llama-server")
    rc, out = capture([str(tool), "--version"], env=env, timeout=25)
    version_line = ""
    for line in out.splitlines():
        stripped = line.strip()
        if stripped.startswith("version:") or "build" in stripped.lower():
            version_line = stripped
            break
    if not version_line and out.strip():
        version_line = out.strip().splitlines()[0]

    commit = ""
    match = re.search(r"commit\s+([0-9a-f]{7,40})", version_line)
    if match:
        commit = match.group(1)

    devices: list[dict] = []
    backend = "cpu"
    server = _bin(bindir, "llama-server")
    devices_text = ""
    if server.is_file():
        rc2, devices_text = capture([str(server), "--list-devices"], env=env, timeout=30)
    if devices_text:
        for line in devices_text.splitlines():
            match = re.match(r"^\s*(ROCm|Vulkan|CUDA|Metal|MTL|SYCL|CPU|GPU)\s*(\d*):\s+(.+)$", line)
            if match:
                devices.append(
                    {
                        "id": f"{match.group(1)}{match.group(2)}",
                        "name": match.group(3).strip(),
                    }
                )
        lowered = devices_text.lower()
        if "rocm" in lowered or "hip" in lowered:
            backend = "hip"
        elif "vulkan" in lowered:
            backend = "vulkan"
        elif "cuda" in lowered:
            backend = "cuda"
        elif "metal" in lowered or "mtl" in lowered:
            backend = "metal"

    return {
        "bindir": str(bindir),
        "version_line": version_line,
        "commit": commit,
        "devices": devices,
        "backend": backend,
    }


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
    return _runtime_env(bindir, install.get("runtime_env"))
