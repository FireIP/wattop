"""Core data model: readings, counter deltas, ring buffers, stats, energy.

All time handling uses time.monotonic(). This module has no hardware or
filesystem dependencies so it is trivially testable.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Iterable, Literal

Kind = Literal["power", "temp", "fan", "volt", "curr", "freq", "util", "mem", "flag"]


@dataclass
class Reading:
    """One sensor reading at time t_mono (time.monotonic())."""

    sensor_id: str          # e.g. "power.cpu.pkg0", "temp.nvme0.composite"
    kind: Kind
    value: float | None
    unit: str               # "W", "C", "rpm", "V", "MHz", "%", "B", ""
    t_mono: float
    scope: str              # "package", "board", "card", ... shown in UI/docs
    estimated: bool = False

    @property
    def available(self) -> bool:
        return self.value is not None


@dataclass
class Stats:
    """min/avg/max over values since the last reset (key 'r')."""

    count: int = 0
    total: float = 0.0
    min: float | None = None
    max: float | None = None

    def add(self, value: float) -> None:
        self.count += 1
        self.total += value
        self.min = value if self.min is None else min(self.min, value)
        self.max = value if self.max is None else max(self.max, value)

    @property
    def avg(self) -> float | None:
        return self.total / self.count if self.count else None

    def reset(self) -> None:
        self.count = 0
        self.total = 0.0
        self.min = None
        self.max = None


class RingBuffer:
    """Fixed-capacity time series of (t, value) pairs, oldest first."""

    def __init__(self, maxlen: int = 600) -> None:
        self._data: deque[tuple[float, float]] = deque(maxlen=maxlen)

    @property
    def maxlen(self) -> int:
        return self._data.maxlen or 0

    def append(self, value: float, t: float) -> None:
        self._data.append((t, value))

    def samples(self) -> list[tuple[float, float]]:
        return list(self._data)

    def values(self) -> list[float]:
        return [v for _, v in self._data]

    def latest(self) -> tuple[float, float] | None:
        return self._data[-1] if self._data else None

    def window(self, now: float, seconds: float) -> list[tuple[float, float]]:
        cutoff = now - seconds
        return [(t, v) for t, v in self._data if t >= cutoff]

    def __len__(self) -> int:
        return len(self._data)


@dataclass
class CounterInterval:
    """A valid delta between two counter reads."""

    watts: float
    joules: float
    dt: float


class CounterDelta:
    """Converts an energy counter (arbitrary units, monotonic, wrapping) into
    watts/joules between consecutive reads.

    Discard rules (PLAN 7.1):
      - first sample: no baseline, return None (does not count as a discard)
      - non-positive dt: discard
      - negative delta not explained by a *plausible* wrap (previous value
        near the top of the range): discard, keep new baseline
      - implied power > implausible_factor * limit_w: discard, keep new baseline
    Every discard increments `discards` (exposed via
    `sampler.report()["discards"]`, e.g. `--once --json`).
    """

    def __init__(
        self,
        max_range: float | None = None,
        limit_w: float | None = None,
        implausible_factor: float = 3.0,
    ) -> None:
        self.max_range = max_range
        self.limit_w = limit_w
        self.implausible_factor = implausible_factor
        self.discards = 0
        self._last: float | None = None
        self._last_t: float | None = None

    def reset(self) -> None:
        self._last = None
        self._last_t = None

    def update(self, value: float, t: float) -> CounterInterval | None:
        if self._last is None or self._last_t is None:
            self._last, self._last_t = value, t
            return None
        dt = t - self._last_t
        if dt <= 0.0:
            self.discards += 1
            self._last, self._last_t = value, t
            return None
        delta = value - self._last
        if delta < 0.0:
            # A drop is a WRAP only if the previous reading sat near the top
            # of the range: the unaccounted span (max_range - last) is energy
            # that must have accrued within dt, so tolerate at most
            # implausible_factor * limit_w * dt (1% of the range when the
            # limit is unknown, e.g. the dram pipeline). A counter RESET
            # (module reload, resume zeroing energy_uj) lands anywhere and
            # must re-baseline — never fabricate max_range/dt phantom watts.
            if self.max_range and self.max_range > 0.0:
                if self.limit_w:
                    tol = self.implausible_factor * self.limit_w * dt
                else:
                    tol = 0.01 * self.max_range
                if self._last >= self.max_range - tol:
                    delta += self.max_range
                else:
                    self.discards += 1
                    self._last, self._last_t = value, t
                    return None
            else:
                self.discards += 1
                self._last, self._last_t = value, t
                return None
        if delta < 0.0:
            # wrap correction still negative: observed drop exceeds
            # max_range (mis-reported max_energy_range_uj, rescaled counter)
            self.discards += 1
            self._last, self._last_t = value, t
            return None
        watts = delta / dt
        if (
            self.limit_w
            and self.limit_w > 0.0
            and watts > self.implausible_factor * self.limit_w
        ):
            # e.g. after suspend/resume; drop the interval, keep new baseline
            self.discards += 1
            self._last, self._last_t = value, t
            return None
        self._last, self._last_t = value, t
        return CounterInterval(watts=watts, joules=delta, dt=dt)


class EnergyAccumulator:
    """Per-source energy, in joules (PLAN 7.2: integrate counter deltas where
    available, otherwise trapezoid of watts)."""

    def __init__(self) -> None:
        self.joules = 0.0

    def add_joules(self, j: float) -> None:
        if j > 0.0:
            self.joules += j

    def add_watts(self, watts: float | None, dt: float) -> None:
        # energy is monotonic: negative watts (transient bad instant reading)
        # must not push a Prometheus counter backwards
        if watts is None or watts < 0.0 or dt <= 0.0:
            return
        self.joules += watts * dt

    @property
    def wh(self) -> float:
        return self.joules / 3600.0

    @property
    def kwh(self) -> float:
        return self.joules / 3_600_000.0

    def reset(self) -> None:
        self.joules = 0.0


@dataclass
class PowerCell:
    """Per-source power state for one display tick."""

    source_id: str          # e.g. "cpu", "ram", "arc", "nvidia0"
    label: str              # display name, e.g. "CPU (pkg-0)"
    watts: float | None
    t_mono: float           # monotonic time of the reading behind `watts`
    scope: str = ""         # package | dram | card | board | ...
    limit_w: float | None = None
    energy_wh: float = 0.0
    stale: bool = False     # no fresh sample within stale_after
    estimated: bool = False
    note: str = ""          # e.g. backend used, or why unavailable

    @property
    def available(self) -> bool:
        return self.watts is not None and not self.stale

    @property
    def fraction(self) -> float | None:
        """Bar fraction as raw ratio (may exceed 1.0); render.bar() clamps
        and draws the overshoot marker."""
        if self.watts is None or not self.limit_w:
            return None
        return self.watts / self.limit_w

    @property
    def over_limit(self) -> bool:
        return bool(
            self.watts is not None
            and self.limit_w
            and self.watts > self.limit_w
        )


@dataclass
class TotalResult:
    watts: float | None
    partial: bool
    contributing: list[str] = field(default_factory=list)
    excluded: list[str] = field(default_factory=list)


def aggregate_powers(cells: Iterable[PowerCell]) -> TotalResult:
    """Total = sum of available (non-stale, non-None) power cells (PLAN 4.2).
    Any missing/stale cell makes the total 'partial'."""
    contributing: list[str] = []
    excluded: list[str] = []
    total = 0.0
    any_contrib = False
    for c in cells:
        if c.available:
            assert c.watts is not None
            total += c.watts
            contributing.append(c.source_id)
            any_contrib = True
        else:
            excluded.append(c.source_id)
    return TotalResult(
        watts=total if any_contrib else None,
        partial=bool(excluded),
        contributing=contributing,
        excluded=excluded,
    )
