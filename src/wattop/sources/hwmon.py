"""Generic hwmon scanner for auxiliary sensors (PLAN 6).

Walks <sysroot>/class/hwmon/*/ and exposes every temp/fan/in/curr/power
channel with its *_label, grouped by chip name. A missing sensor is hidden,
not an error. Never feeds the power total.
"""

from __future__ import annotations

import time
from pathlib import Path

from ..model import Reading
from .base import read_int_file, read_str_file, sysroot

#: channel prefix -> (kind, unit, scale to human units)
CHANNELS = {
    "temp": ("temp", "C", 1000.0),
    "fan": ("fan", "rpm", 1.0),
    "in": ("volt", "V", 1000.0),
    "curr": ("volt", "A", 1000.0),
    "power": ("power", "W", 1000000.0),
}

# Voltage channels are shown only when labelled (PLAN 6 table).
_NEEDS_LABEL: frozenset[str] = frozenset({"in", "curr"})


class HwmonScanner:
    name = "hwmon"

    def __init__(self, root: str | None = None) -> None:
        self.root = sysroot(root)

    def available(self) -> bool:
        try:
            return any((self.root / "class" / "hwmon").glob("hwmon*"))
        except OSError:
            return False

    def chips(self) -> list[tuple[str, Path]]:
        base = self.root / "class" / "hwmon"
        out: list[tuple[str, Path]] = []
        try:
            for h in sorted(base.glob("hwmon*")):
                name = read_str_file(h / "name") or h.name
                out.append((name, h))
        except OSError:
            pass
        return out

    def sample(self) -> list[Reading]:
        t = time.monotonic()
        out: list[Reading] = []
        for chip, path in self.chips():
            for prefix, (kind, unit, scale) in CHANNELS.items():
                try:
                    inputs = sorted(path.glob(f"{prefix}*_input"))
                except OSError:
                    continue
                for f in inputs:
                    stem = f.name.removesuffix("_input")   # temp2, fan1, in0
                    raw = read_int_file(f)
                    if raw is None:
                        continue                        # unreadable -> hidden
                    label = read_str_file(path / f"{stem}_label")
                    if prefix in _NEEDS_LABEL and not label:
                        continue                        # unlabelled voltage
                    sid = f"{kind}.{_slug(chip)}.{_slug(label or stem)}"
                    reading = Reading(
                        sensor_id=sid, kind=kind,
                        value=raw / scale, unit=unit,
                        t_mono=t, scope=chip,
                    )
                    out.append(reading)
                    crit = _crit(path, stem)
                    if crit is not None:
                        out.append(Reading(
                            sensor_id=sid + ".crit", kind=kind,
                            value=crit / scale, unit=unit,
                            t_mono=t, scope=chip,
                        ))
        return out

    def meta(self) -> dict:
        return {
            "backend": "hwmon-scan",
            "chips": [
                {"name": n, "path": str(p),
                 "device": _dev(p)}
                for n, p in self.chips()
            ],
        }


def _crit(path: Path, stem: str) -> float | None:
    for suffix in ("crit", "max"):
        v = read_int_file(path / f"{stem}_{suffix}")
        if v is not None:
            return float(v)
    return None


def _slug(text: str) -> str:
    return "".join(c if c.isalnum() else "_" for c in text.lower()).strip("_")


def _dev(path: Path) -> str | None:
    try:
        return str((path / "device").resolve())
    except OSError:
        return None
