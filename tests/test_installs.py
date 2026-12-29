from __future__ import annotations

import sys

import pytest

from llama_panel.services import config, installs

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="fixture uses POSIX shell scripts")

FAKE_CLI = """#!/bin/sh
if [ "$1" = "--version" ]; then
  echo "version: 9.9.9-dev (build 4242, commit abcdef1234)"
  exit 0
fi
exit 0
"""

FAKE_SERVER = """#!/bin/sh
if [ "$1" = "--list-devices" ]; then
  echo "Available devices:"
  echo "  ROCm0: Fake GPU (8192 MiB, 8000 MiB free)"
  exit 0
fi
exit 0
"""


def make_fake_install(tmp_path):
    bindir = tmp_path / "fake-llama" / "bin"
    bindir.mkdir(parents=True)
    cli = bindir / "llama-cli"
    srv = bindir / "llama-server"
    cli.write_text(FAKE_CLI, encoding="utf-8")
    srv.write_text(FAKE_SERVER, encoding="utf-8")
    cli.chmod(0o755)
    srv.chmod(0o755)
    return bindir


def test_find_bindir_supports_bin_subdir(tmp_path):
    bindir = make_fake_install(tmp_path)
    assert installs.find_bindir(tmp_path / "fake-llama") == bindir
    assert installs.find_bindir(tmp_path) is None


def test_probe_reads_version_devices_and_backend(tmp_path):
    bindir = make_fake_install(tmp_path)
    result = installs.probe(bindir)
    assert result["bindir"] == str(bindir)
    assert "build 4242" in result["version_line"]
    assert result["commit"] == "abcdef1234"
    assert result["backend"] == "hip"
    assert result["devices"] == [{"id": "ROCm0", "name": "Fake GPU (8192 MiB, 8000 MiB free)"}]


def test_probe_missing_binaries(tmp_path):
    assert "error" in installs.probe(tmp_path)


def test_import_directory_registers_and_validates(tmp_path):
    bindir = make_fake_install(tmp_path)
    cfg = config.Config(tmp_path / "config.json")
    install = installs.import_directory(cfg, str(bindir), "Imported")
    assert install["kind"] == "imported"
    assert install["name"] == "Imported"
    assert install["managed"] is False
    assert cfg.settings["default_install"] == install["id"]
    assert installs.valid(install) is True
    assert installs.bin_path(install, "server").name == "llama-server"
    assert installs.bin_path(install, "cli").name == "llama-cli"

    env = installs.env_for(install)
    from llama_panel.platform import current

    assert str(bindir) in env[current().lib_env_var()]


def test_remove_imported_install_keeps_files(tmp_path):
    bindir = make_fake_install(tmp_path)
    cfg = config.Config(tmp_path / "config.json")
    install = installs.import_directory(cfg, str(bindir))
    installs.remove(cfg, install)
    assert cfg.installs == []
    assert bindir.exists()
