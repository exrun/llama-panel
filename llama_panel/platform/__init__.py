"""OS platform adapters (paths, hardware probing, process control)."""

from __future__ import annotations

import sys
from functools import lru_cache

from .base import Platform, PosixPlatform
from .darwin import DarwinPlatform
from .linux import LinuxPlatform
from .windows import WindowsPlatform

__all__ = ["Platform", "PosixPlatform", "current"]


@lru_cache(maxsize=1)
def current() -> Platform:
    if sys.platform.startswith("linux"):
        return LinuxPlatform()
    if sys.platform == "win32":
        return WindowsPlatform()
    if sys.platform == "darwin":
        return DarwinPlatform()
    return Platform()
