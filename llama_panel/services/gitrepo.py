"""git 仓库操作。全部走仓库自身的配置（含 insteadOf 代理重写）。"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from ..platform import current as current_platform

OFFICIAL_REPO_URL = "https://github.com/ggml-org/llama.cpp.git"


def _env() -> dict:
    return current_platform().git_env()


def git_env() -> dict:
    """Environment for streaming git commands (disables credential prompts)."""
    return _env()


def default_clone_path(home: Path | None = None) -> Path:
    """Pick ~/llama.cpp, or the next free suffix if that directory is already in use."""
    base = Path(home) if home is not None else Path.home()
    candidate = base / "llama.cpp"
    if not candidate.exists():
        return candidate
    if candidate.is_dir():
        try:
            next(candidate.iterdir())
        except StopIteration:
            return candidate
    for index in range(2, 100):
        other = base / f"llama.cpp-{index}"
        if not other.exists():
            return other
    return base / "llama.cpp-new"


def clone_command(url: str, dest: str | Path, depth: int | None = 1) -> list[str]:
    cmd = ["git", "clone"]
    if depth is not None and depth > 0:
        cmd += ["--depth", str(depth)]
    cmd += ["--progress", url, str(dest)]
    return cmd


def is_shallow(path: Path | str) -> bool:
    rc, out = run(path, ["rev-parse", "--is-shallow-repository"])
    return rc == 0 and out.strip() == "true"


def run(path: Path | str, args: list[str], timeout: float = 60) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            ["git", "-C", str(path), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=_env(),
            **current_platform().run_kwargs(),
        )
    except FileNotFoundError:
        return 127, "git 未安装"
    except subprocess.TimeoutExpired:
        return 124, f"git 超时（{timeout:.0f}s）：git {' '.join(args)}"
    except OSError as exc:
        return 126, str(exc)
    output = ((proc.stdout or "") + (proc.stderr or "")).strip()
    return proc.returncode, output


def validate(path: str) -> dict:
    raw = Path(os.path.expanduser(path))
    if not raw.exists():
        return {"ok": False, "error": "目录不存在"}
    if not raw.is_dir():
        return {"ok": False, "error": "不是目录"}
    resolved = raw.resolve()
    rc, out = run(resolved, ["rev-parse", "--show-toplevel"])
    if rc != 0:
        return {"ok": False, "error": "不是 git 仓库（git rev-parse 失败）"}
    root = Path(out.strip())
    rc, branch = run(root, ["rev-parse", "--abbrev-ref", "HEAD"])
    branch = branch.strip() if rc == 0 else ""
    rc, remotes = run(root, ["remote"])
    remote = remotes.strip().splitlines()[0].strip() if remotes.strip() else ""
    warnings = []
    missing = [name for name in ("CMakeLists.txt", "ggml") if not (root / name).exists()]
    if missing:
        warnings.append(f"仓库里缺少 {', '.join(missing)}，可能不是 llama.cpp")
    return {
        "ok": True,
        "root": str(root),
        "branch": branch,
        "remote": remote,
        "detached": branch in ("HEAD", ""),
        "warnings": warnings,
    }


def state(path: str, remote: str, branch: str, with_dirty: bool = True) -> dict:
    result = {
        "head": "",
        "head_full": "",
        "remote_head": "",
        "ahead": None,
        "behind": None,
        "dirty": None,
        "upstream": "",
        "error": "",
    }
    rc, head_full = run(path, ["rev-parse", "HEAD"])
    if rc != 0:
        result["error"] = head_full
        return result
    result["head_full"] = head_full.strip()
    result["head"] = head_full.strip()[:9]
    upstream = f"{remote}/{branch}" if remote and branch else ""
    result["upstream"] = upstream
    if upstream:
        rc, up = run(path, ["rev-parse", "--short=9", upstream])
        if rc == 0:
            result["remote_head"] = up.strip()
        rc, out = run(path, ["rev-parse", "--verify", "--quiet", upstream])
        if rc == 0:
            rc, counts = run(path, ["rev-list", "--left-right", "--count", f"HEAD...{upstream}"])
            if rc == 0:
                parts = counts.split()
                if len(parts) == 2:
                    result["ahead"] = int(parts[0])
                    result["behind"] = int(parts[1])
    if with_dirty:
        rc, out = run(path, ["status", "--porcelain"])
        if rc == 0:
            result["dirty"] = len([line for line in out.splitlines() if line.strip()])
    return result


def fetch(path: str, remote: str, branch: str, timeout: float = 180) -> tuple[bool, str]:
    if is_shallow(path):
        # 浅克隆只更新当前分支，避免为了拉取所有历史 tag 把仓库变成完整克隆。
        args = ["fetch", "--depth", "1", remote, branch]
    else:
        # 带上 --tags，这样「切换版本」能看到最新 tag；不传 --porcelain（git 2.34 及更早不支持）。
        # llama.cpp 有近万个 tag，实测拉取约 2 秒，可接受。
        args = ["fetch", "--tags", remote, branch]
    rc, out = run(path, args, timeout)
    return rc == 0, out


def fast_forward(path: str, remote: str, branch: str) -> tuple[bool, str]:
    upstream = f"{remote}/{branch}"
    rc, out = run(path, ["merge", "--ff-only", upstream], 120)
    return rc == 0, out


def checkout(path: str, ref: str) -> tuple[bool, str]:
    rc, out = run(path, ["checkout", ref], 120)
    if rc == 0:
        return True, out
    # Shallow clones do not contain old tags/commits. Fetch just that ref on demand.
    for args in (
        ["fetch", "--depth", "1", "origin", ref],
        ["fetch", "--depth", "1", "origin", "tag", ref],
    ):
        fetch_rc, fetch_out = run(path, args, 300)
        if fetch_rc == 0:
            rc, out = run(path, ["checkout", "FETCH_HEAD"], 120)
            if rc == 0:
                return True, (out + "\n" + fetch_out).strip()
    return False, out


def reset_hard(path: str, commit: str) -> tuple[bool, str]:
    rc, out = run(path, ["reset", "--hard", commit], 120)
    return rc == 0, out


def tags(path: str, limit: int = 80) -> list[dict]:
    rc, out = run(
        path,
        [
            "for-each-ref",
            "--sort=-creatordate",
            "--format=%(refname:short)\t%(creatordate:short)\t%(subject)",
            "refs/tags",
        ],
        30,
    )
    if rc != 0:
        return []
    result = []
    for line in out.splitlines()[:limit]:
        parts = line.split("\t")
        if len(parts) >= 2:
            result.append(
                {
                    "name": parts[0],
                    "date": parts[1],
                    "subject": parts[2] if len(parts) > 2 else "",
                }
            )
    return result


def branches(path: str) -> list[str]:
    rc, out = run(
        path,
        ["for-each-ref", "--format=%(refname:short)", "refs/heads"],
        20,
    )
    return out.splitlines() if rc == 0 else []


def log(path: str, rev_range: str, limit: int = 15) -> list[str]:
    args = ["log", "--oneline", "--no-decorate", f"-{limit}"]
    if rev_range:
        args.append(rev_range)
    rc, out = run(path, args, 30)
    return out.splitlines() if rc == 0 else []
