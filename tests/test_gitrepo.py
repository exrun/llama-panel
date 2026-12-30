from __future__ import annotations

import os
import shutil
import subprocess

import pytest

from llama_panel.services import gitrepo

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")

AUTHOR_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "tester",
    "GIT_AUTHOR_EMAIL": "tester@example.com",
    "GIT_COMMITTER_NAME": "tester",
    "GIT_COMMITTER_EMAIL": "tester@example.com",
}


def git(cwd, *args):
    proc = subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        env=AUTHOR_ENV,
        check=True,
    )
    return proc.stdout.strip()


@pytest.fixture
def sandbox(tmp_path):
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", "-q", "-b", "main", str(origin)], check=True)
    work = tmp_path / "work"
    subprocess.run(["git", "clone", "-q", str(origin), str(work)], check=True)
    (work / "CMakeLists.txt").write_text("cmake_minimum_required(VERSION 3.14)\n", encoding="utf-8")
    (work / "ggml").mkdir()
    (work / "a.txt").write_text("one\n", encoding="utf-8")
    git(work, "add", "CMakeLists.txt", "ggml", "a.txt")
    git(work, "commit", "-q", "-m", "first")
    git(work, "push", "-q", "origin", "main")

    pusher = tmp_path / "pusher"
    subprocess.run(["git", "clone", "-q", str(origin), str(pusher)], check=True)
    (pusher / "a.txt").write_text("one\ntwo\n", encoding="utf-8")
    git(pusher, "commit", "-q", "-am", "second")
    git(pusher, "tag", "b2")
    git(pusher, "push", "-q", "origin", "main")
    git(pusher, "push", "-q", "origin", "b2")
    return work, origin, pusher


def test_validate_repo(sandbox):
    work, _origin, _pusher = sandbox
    info = gitrepo.validate(str(work))
    assert info["ok"] is True
    assert info["branch"] == "main"
    assert info["remote"] == "origin"
    assert info["warnings"] == []
    assert gitrepo.validate(str(work / "missing"))["ok"] is False


def test_fetch_fast_forward_tag_checkout_and_rollback(sandbox):
    work, _origin, _pusher = sandbox
    ok, _out = gitrepo.fetch(str(work), "origin", "main")
    assert ok
    state = gitrepo.state(str(work), "origin", "main")
    assert state["behind"] == 1 and state["ahead"] == 0
    previous = state["head_full"]

    ok, _out = gitrepo.fast_forward(str(work), "origin", "main")
    assert ok
    state = gitrepo.state(str(work), "origin", "main")
    assert state["behind"] == 0 and state["head"] != previous[:9]
    assert [tag["name"] for tag in gitrepo.tags(str(work), 5)] == ["b2"]

    ok, _out = gitrepo.checkout(str(work), "b2")
    assert ok
    assert gitrepo.state(str(work), "origin", "main")["head"] == state["head"]

    ok, _out = gitrepo.reset_hard(str(work), previous)
    assert ok
    assert gitrepo.state(str(work), "origin", "main")["head"] == previous[:9]


def test_dirty_worktree_is_counted(sandbox):
    work, _origin, _pusher = sandbox
    (work / "a.txt").write_text("dirty\n", encoding="utf-8")
    assert gitrepo.state(str(work), "origin", "main")["dirty"] == 1
    (work / "extra.txt").write_text("new\n", encoding="utf-8")
    assert gitrepo.state(str(work), "origin", "main")["dirty"] == 2


def test_log_and_branches(sandbox):
    work, _origin, _pusher = sandbox
    assert "main" in gitrepo.branches(str(work))
    assert gitrepo.log(str(work), "", 5)


def test_clone_path_and_command(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    assert gitrepo.default_clone_path(home) == home / "llama.cpp"
    (home / "llama.cpp").mkdir()
    assert gitrepo.default_clone_path(home) == home / "llama.cpp"
    (home / "llama.cpp" / "file.txt").write_text("x", encoding="utf-8")
    assert gitrepo.default_clone_path(home) == home / "llama.cpp-2"
    cmd = gitrepo.clone_command(gitrepo.OFFICIAL_REPO_URL, "/tmp/x", depth=1)
    assert cmd[:3] == ["git", "clone", "--depth"]
    assert cmd[-1] == "/tmp/x"
    assert "--progress" in cmd


def test_shallow_clone_detection_and_fetch(sandbox, tmp_path):
    _work, origin, _pusher = sandbox
    dest = tmp_path / "shallow"
    subprocess.run(
        ["git", "clone", "-q", "--depth", "1", f"file://{origin}", str(dest)],
        check=True,
    )
    assert gitrepo.is_shallow(dest) is True
    ok, out = gitrepo.fetch(str(dest), "origin", "main")
    assert ok, out
    state = gitrepo.state(str(dest), "origin", "main")
    assert state["behind"] == 0
    assert gitrepo.is_shallow(str(dest)) is True
