"""CSV logging (PLAN 3 / --log, --log-sensors)."""

from __future__ import annotations

import csv
import time
from pathlib import Path

from ..model import Reading
from ..pipeline import SourceGroup


class PowerCsv:
    """One row per tick: timestamp, per-source watts, total, partial, Wh."""

    def __init__(self, path: str | Path) -> None:
        self._fh = open(path, "w", newline="")
        self._w = csv.writer(self._fh)
        self._started = False

    def write(self, group: SourceGroup, now: float | None = None) -> None:
        now = now if now is not None else time.monotonic()
        cells = group.cells(now)
        total = group.total(now)
        if not self._started:
            header = ["t_epoch"]
            header += [c.source_id + "_W" for c in cells]
            header += ["total_W", "partial", "energy_Wh"]
            self._w.writerow(header)
            self._started = True
        row = [time.time()]
        # stale cells write blank: consumers must not read aged caches as
        # live samples (the total in the same row already excludes them)
        row += [f"{c.watts:.3f}" if c.available and c.watts is not None
                else "" for c in cells]
        row += [
            f"{total.watts:.3f}" if total.watts is not None else "",
            int(total.partial),
            f"{sum(c.energy_wh for c in cells):.5f}",
        ]
        self._w.writerow(row)
        self._fh.flush()

    def close(self) -> None:
        self._fh.close()


class SensorCsv:
    """Long-format rows for auxiliary readings (--log-sensors)."""

    def __init__(self, path: str | Path) -> None:
        self._fh = open(path, "w", newline="")
        self._w = csv.writer(self._fh)
        self._w.writerow(["t_epoch", "sensor_id", "kind", "value", "unit", "scope"])

    def write_readings(self, readings: dict[str, Reading]) -> None:
        for r in readings.values():
            if r.value is None:
                continue
            self._w.writerow([time.time(), r.sensor_id, r.kind,
                              f"{r.value:.4f}", r.unit, r.scope])
        self._fh.flush()

    def close(self) -> None:
        self._fh.close()
