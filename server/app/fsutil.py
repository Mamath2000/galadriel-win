"""Filesystem calls that tolerate Windows sharing violations.

On Windows a file that another process (or thread) holds open cannot be deleted, renamed or replaced: the call fails
with `PermissionError`, usually for a few milliseconds (a reader serving a thumbnail, an antivirus scan, Syncthing
hashing the file). On POSIX the same call always succeeds, so these helpers call straight through there.

Only `PermissionError` is retried; `FileExistsError`, `FileNotFoundError` and every other error pass through untouched,
so the "never overwrite" guarantees of the callers do not change.
"""

from __future__ import annotations

import os
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

T = TypeVar("T")

# Pauses between attempts, in seconds: about 3 s in total before giving up and re-raising.
_PAUSES = (0.02, 0.05, 0.1, 0.2, 0.5, 1.0, 1.0)


def _retry(call: Callable[[], T]) -> T:
    if sys.platform != "win32":
        return call()
    for pause in _PAUSES:
        try:
            return call()
        except PermissionError:
            time.sleep(pause)
    return call()


def replace(src: str | Path, dst: str | Path) -> None:
    """`os.replace`, retried while `dst` is open elsewhere."""
    _retry(lambda: os.replace(src, dst))


def rename(src: str | Path, dst: str | Path) -> None:
    """`os.rename`, retried while `src` or `dst` is open elsewhere (never overwrites on Windows, may on POSIX)."""
    _retry(lambda: os.rename(src, dst))


def unlink(path: str | Path, *, missing_ok: bool = False) -> None:
    """`os.unlink`, retried while the file is open elsewhere."""
    try:
        _retry(lambda: os.unlink(path))
    except FileNotFoundError:
        if not missing_ok:
            raise
