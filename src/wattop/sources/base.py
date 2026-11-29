"""Source interface and defensive filesystem helpers.

Sources must never raise: a failure degrades to missing readings, not a crash
(PLAN 2.1 / 4.2). All sysfs access goes through `sysroot` so tests can point
the whole codebase at a fake tree (WATTOP_SYSROOT env var).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Protocol, runtime_checkable

from ..model import Reading

#: Directory that stands in for "/" when reading sysfs. Tests set this to a
#: fixture root; production default "/".
DEFAULT_SYSROOT = os.environ.get("WATTOP_SYSROOT", "/")


@runtime_checkable
class Source(Protocol):
    name: str

    def available(self) -> bool:
        """Cheap, non-blocking check whether this source can produce data."""
        ...

    def sample(self) -> list[Reading]:
        """One non-blocking sample. Must not raise; return [] on failure."""
        ...

    def meta(self) -> dict:
        """Device name, path/command used, limits. Used by --probe."""
        ...


def sysroot(sysroot: str | None = None) -> Path:
    return Path(sysroot if sysroot is not None else DEFAULT_SYSROOT)


def read_int_file(path: Path) -> int | None:
    """Read an integer file; None on any error (missing, EACCES, garbage)."""
    try:
        text = path.read_text().strip()
        return int(text)
    except (OSError, ValueError):
        return None


def read_str_file(path: Path) -> str | None:
    try:
        return path.read_text().strip()
    except OSError:
        return None


def read_float_file(path: Path) -> float | None:
    try:
        return float(path.read_text().strip())
    except (OSError, ValueError):
        return None


def available_int_files(dir_path: Path, pattern: str) -> list[Path]:
    """List files matching `pattern` in dir_path that are actually readable
    integers. Tolerates missing dir, EACCES, unreadable garbage."""
    out: list[Path] = []
    try:
        candidates = sorted(dir_path.glob(pattern))
    except OSError:
        return out
    for p in candidates:
        try:
            p.read_text()
        except OSError:
            continue
        try:
            int(p.read_text().strip())
        except ValueError:
            continue
        out.append(p)
    return out
