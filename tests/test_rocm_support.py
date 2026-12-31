from __future__ import annotations

from llama_panel.services import rocm_support, toolchain


def _windows_info(gpu_name: str, gpu_arch: str = "", rocm: dict | None = None) -> dict:
    return {
        "platform": "windows",
        "gpus": [{"vendor": "amd", "name": gpu_name, "arch": gpu_arch}],
        "rocm": rocm or {},
        "cuda": {},
        "vulkan": {},
        "tools": {
            "git": {"path": "C:/git.exe", "version": "git version 2.43", "ok": True},
            "cmake": {"path": "C:/cmake.exe", "version": "cmake version 4.5.2", "ok": True},
            "msvc": {"path": "C:/cl.exe", "version": "19.51", "ok": True},
        },
    }


def _linux_info(gpu_name: str, gpu_arch: str, rocm: dict | None = None) -> dict:
    return {
        "platform": "linux",
        "gpus": [{"vendor": "amd", "name": gpu_name, "arch": gpu_arch}],
        "rocm": rocm or {},
        "cuda": {},
        "vulkan": {},
        "tools": {
            "git": {"path": "/usr/bin/git", "version": "git version 2.43", "ok": True},
            "cmake": {"path": "/usr/bin/cmake", "version": "cmake version 4.5.2", "ok": True},
            "gcc": {"path": "/usr/bin/gcc", "version": "gcc 13", "ok": True},
            "g++": {"path": "/usr/bin/g++", "version": "g++ 13", "ok": True},
            "make": {"path": "/usr/bin/make", "version": "make 4.4", "ok": True},
        },
    }


def test_infer_gfx_from_gpu_names():
    cases = {
        "AMD Radeon RX 7900 XTX": "gfx1100",
        "AMD Radeon RX 7800 XT": "gfx1101",
        "AMD Radeon RX 7600 XT": "gfx1102",
        "AMD Radeon RX 6950 XT": "gfx1030",
        "AMD Radeon RX 6700 XT": "gfx1031",
        "AMD Radeon RX 6600": "gfx1032",
        "AMD Radeon RX 9070 XT": "gfx1201",
        "AMD Radeon RX 9060 XT": "gfx1200",
        "AMD Radeon RX 580 2048SP": "gfx803",
        "AMD Radeon VII": "gfx906",
        "AMD Radeon PRO W7900": "gfx1100",
        "AMD Radeon(TM) Graphics": "",
    }
    for name, expected in cases.items():
        assert rocm_support.infer_gfx(name) == expected, name


def test_rocm_advice_picks_version_by_gpu_not_fixed_57():
    # RDNA4 needs ROCm 6.4+: an installed ROCm 5.7 must be flagged as incompatible.
    old = rocm_support.rocm_advice(
        _windows_info("AMD Radeon RX 9070 XT", rocm={"installed": True, "detected": True, "version": "5.7.0"})
    )
    assert old["arch"] == "gfx1201"
    assert old["compatible"] is False
    assert "6.4" in old["reason"]
    assert "5.7" in old["advice"] and "不支持" in old["advice"]

    # Same GPU with ROCm 7.1 is fine.
    new = rocm_support.rocm_advice(
        _windows_info("AMD Radeon RX 9070 XT", rocm={"installed": True, "detected": True, "version": "7.1.0"})
    )
    assert new["compatible"] is True and new["reason"] == ""

    # RDNA2 gfx1030 on Windows: HIP SDK 6.x is fine, latest (7.x) dropped support.
    ok = rocm_support.rocm_advice(
        _windows_info("AMD Radeon RX 6800 XT", rocm={"installed": True, "detected": True, "version": "6.2.4"})
    )
    assert ok["compatible"] is True
    too_new = rocm_support.rocm_advice(
        _windows_info("AMD Radeon RX 6800 XT", rocm={"installed": True, "detected": True, "version": "7.1.0"})
    )
    assert too_new["compatible"] is False
    assert "6.4" in too_new["reason"]

    # Linux ROCm 7.x still supports gfx1030.
    linux_ok = rocm_support.rocm_advice(
        _linux_info(
            "AMD Radeon RX 6800 XT", "gfx1030", rocm={"installed": True, "detected": True, "version": "7.0.2"}
        )
    )
    assert linux_ok["compatible"] is True

    # Polaris gfx803 is not supported by ROCm 5.x+ at all.
    polaris = rocm_support.rocm_advice(
        _windows_info("AMD Radeon RX 580", rocm={"installed": False, "detected": False, "version": ""})
    )
    assert polaris["arch"] == "gfx803"
    assert polaris["level"] == "blocked"
    assert "Vulkan" in polaris["advice"]


def test_gfx803_legacy_uses_community_rocm_57_with_gfx803_kernels():
    rocm = {
        "installed": True,
        "detected": True,
        "version": "5.7.32000-193a0b56e",
        "path": "C:/Program Files/AMD/ROCm/5.7",
        "hipcc": "C:/Program Files/AMD/ROCm/5.7/bin/hipcc.bat",
        "clang": "C:/Program Files/AMD/ROCm/5.7/bin/clang++.exe",
        "clang_major": 17,
        "supports_gfx803": True,
        "compat_stl": "C:/Tools/MSSTL-14.40",
        "error": "",
    }
    info = _windows_info("AMD Radeon RX 590 Series", gpu_arch="gfx803", rocm=rocm)
    assert rocm_support.legacy_mode(info) is True

    advice = rocm_support.rocm_advice(info)
    assert advice["arch"] == "gfx803"
    assert advice["compatible"] is True and advice["legacy"] is True
    assert advice["level"] == "ok"
    assert "兼容" in advice["advice"] and "gfx803" in advice["advice"]

    plan = rocm_support.build_target("gfx803", rocm["version"], "windows", rocm=rocm)
    assert plan["level"] == "ok" and plan["legacy"] is True
    assert plan["target"] == "gfx803" and plan["compatible"] is True

    entry = {e["id"]: e for e in toolchain.status(info)}["rocm"]
    assert entry["ok"] is True and entry["state"] == "ready"
    assert "gfx803 兼容" in entry["version"]
    assert "兼容模式" in entry["check"]
    assert "gfx803 兼容构建" in entry["recommendation"]


def test_gfx803_without_community_kernels_stays_blocked():
    info = _windows_info(
        "AMD Radeon RX 580",
        rocm={
            "installed": True,
            "detected": True,
            "version": "5.7.32000",
            "supports_gfx803": False,
            "clang": "C:/ROCm/5.7/bin/clang++.exe",
            "error": "",
        },
    )
    assert rocm_support.legacy_mode(info) is False
    advice = rocm_support.rocm_advice(info)
    assert advice["compatible"] is False and advice["legacy"] is False
    assert (
        rocm_support.build_target("gfx803", "5.7.32000", "windows", rocm=info["rocm"])["level"] == "blocked"
    )
    entry = {e["id"]: e for e in toolchain.status(info)}["rocm"]
    assert entry["ok"] is False and entry["state"] == "incompatible"
    assert entry["incompatible"] is True and entry["broken"] is False
    assert "Vulkan" in entry["recommendation"]


def test_legacy_mode_requires_gfx803_gpu():
    info = _windows_info(
        "AMD Radeon RX 7900 XTX",
        gpu_arch="gfx1100",
        rocm={"installed": True, "version": "5.7.0", "supports_gfx803": True},
    )
    assert rocm_support.legacy_mode(info) is False


def test_rocm_advice_uses_gpu_arch_when_available():
    advice = rocm_support.rocm_advice(
        _windows_info(
            "AMD Radeon(TM) Graphics",
            gpu_arch="gfx1151",
            rocm={"installed": True, "detected": True, "version": "5.7.0"},
        )
    )
    assert advice["arch"] == "gfx1151"
    assert advice["compatible"] is False
    assert "6.4" in advice["reason"]


def test_status_flags_installed_rocm_incompatible_with_gpu():
    info = _windows_info(
        "AMD Radeon RX 9070 XT",
        rocm={
            "installed": True,
            "detected": True,
            "version": "5.7.0",
            "path": "C:/Program Files/AMD/ROCm/5.7",
            "hipcc": "C:/Program Files/AMD/ROCm/5.7/bin/hipcc.exe",
            "clang": "C:/Program Files/AMD/ROCm/5.7/bin/clang++.exe",
            "error": "",
        },
    )
    entry = {e["id"]: e for e in toolchain.status(info)}["rocm"]
    assert entry["ok"] is False and entry["state"] == "incompatible"
    assert entry["incompatible"] is True and entry["broken"] is False
    assert "需要 ROCm 6.4" in entry["detail"]
    assert "6.4" in entry["recommendation"]
    assert entry["check"] == "兼容性检测未通过（ROCm 与当前显卡不兼容）"
    assert entry["fix_action"]

    info["rocm"] = dict(info["rocm"], version="7.1.0")
    entry = {e["id"]: e for e in toolchain.status(info)}["rocm"]
    assert entry["ok"] is True and entry["state"] == "ready"
    assert "适配 gfx1201" in entry["check"]
    assert "6.4" in entry["recommendation"]


def test_status_missing_rocm_shows_gpu_specific_recommendation():
    info = _windows_info("AMD Radeon RX 7900 XTX")
    entry = {e["id"]: e for e in toolchain.status(info)}["rocm"]
    assert entry["state"] == "missing" and entry["applicable"] is True
    assert "ROCm 5.7 及以上" in entry["recommendation"]
    assert entry["installable"] is False and entry["install_hint"]


def test_summary_lines_distinguish_rocm_missing_broken_and_installed():
    from llama_panel.services import detect

    base_info = {
        "platform": "windows",
        "cpu": {"model": "test", "threads": 4, "mem_gib": 16},
        "gpus": [],
        "cuda": {},
        "vulkan": {},
        "disk_free_gib": 50,
    }
    missing = detect.summary_lines(dict(base_info, rocm={}))
    assert any("ROCm：未安装" in line for line in missing)

    broken = detect.summary_lines(
        dict(
            base_info,
            rocm={
                "installed": False,
                "detected": True,
                "error": "未找到 ROCm clang++ 编译器（HIP SDK 不完整）",
            },
        )
    )
    assert any("已发现但不完整或不可用" in line and "clang++" in line for line in broken)

    ready = detect.summary_lines(
        dict(base_info, rocm={"installed": True, "version": "5.7.32000", "path": "C:/ROCm/5.7"})
    )
    assert any("ROCm：5.7.32000（C:/ROCm/5.7）" in line for line in ready)
