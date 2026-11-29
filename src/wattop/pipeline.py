"""Assemble sources from config into running power pipelines (PLAN 4/5).

A PowerPipeline owns one Source plus its CounterDelta (for counter-based
sources) or trapezoid integrator (instant watts), an EnergyAccumulator, a
ring buffer of watts history, and Stats. This is what the sampler ticks and
what the UI renders — it is deliberately UI-free.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from .model import (
    CounterDelta,
    EnergyAccumulator,
    PowerCell,
    RingBuffer,
    Stats,
    aggregate_powers,
    TotalResult,
)
from .sources.arc import ArcSource
from .sources.base import Source
from .sources.hwmon import HwmonScanner
from .sources.nvml import NvmlSource
from .sources.rapl import RaplSource

#: factor to multiply a counter value by to get joules
_JOULE_FACTOR = {"uJ": 1e-6, "mJ": 1e-3, "J": 1.0}


@dataclass
class PowerPipeline:
    source_id: str
    label: str
    source: Source
    #: sensor_id whose readings feed watts for this pipeline
    energy_sensor: str | None = None
    #: sensor_id of an instant-W reading (fallback when no counter)
    instant_sensor: str | None = None
    #: sensor_id providing the bar limit in W
    limit_sensor: str | None = None
    scope: str = ""
    #: counter reading unit (uJ | mJ | J) for energy_sensor readings
    counter_unit: str = "uJ"
    #: max counter range in the counter's own units (from max_energy_range_uj)
    max_range: float | None = None
    limit_w: float | None = None
    delta: CounterDelta = field(default=None)  # type: ignore[assignment]
    energy: EnergyAccumulator = field(default_factory=EnergyAccumulator)
    history: RingBuffer = field(default_factory=lambda: RingBuffer(600))
    stats: Stats = field(default_factory=Stats)
    latest_watts: float | None = None
    latest_t: float = 0.0
    estimated: bool = False
    note: str = ""

    def __post_init__(self) -> None:
        if self.delta is None:
            # normalize counter + wrap range to joules so CounterDelta can
            # validate plausibility against limit_w in watts
            f = _JOULE_FACTOR[self.counter_unit]
            self.delta = CounterDelta(
                self.max_range * f if self.max_range else None, self.limit_w
            )

    @property
    def available(self) -> bool:
        return self.source.available()

    def tick(self, readings: dict[str, list]) -> None:
        """Consume the readings produced by `self.source.sample()` (grouped
        by sensor_id) and update watts/energy/stats/history."""
        now = time.monotonic()
        if self.limit_sensor:
            lv = self.limit_value(readings)
            if lv:
                self.limit_w = lv
        # plausibility rule (PLAN 7.1) must use the *current* limit, which
        # discovery/live readings can set after __post_init__ baked the delta
        self.delta.limit_w = self.limit_w
        cell = self._extract(readings)
        watts: float | None = None
        if cell is not None and cell.unit in ("uJ", "mJ", "J"):
            # counter source: normalize to joules, then delta -> W + J
            f = _JOULE_FACTOR[cell.unit]
            iv = self.delta.update(cell.value * f, now)
            if iv is not None:
                watts = iv.watts
                self.energy.add_joules(iv.joules)
        elif cell is not None:
            # instant watts; trapezoid against previous sample
            w = cell.value
            dt = now - self.latest_t if self.latest_t else 0.0
            watts = w
            if self.latest_watts is not None:
                self.energy.add_watts((self.latest_watts + w) / 2.0, dt)
        if cell is not None:
            self.latest_t = now
        if watts is not None:
            self.latest_watts = watts
            self.stats.add(watts)
            self.history.append(watts, now)

    def _extract(self, readings: dict[str, list]):
        if self.energy_sensor:
            for r in readings.get(self.energy_sensor, []):
                return r
        if self.instant_sensor:
            for r in readings.get(self.instant_sensor, []):
                return r
        return None

    def limit_value(self, readings: dict[str, list]) -> float | None:
        if self.limit_sensor:
            for r in readings.get(self.limit_sensor, []):
                return r.value
        return self.limit_w

    def cell(self, now: float, stale_after: float) -> PowerCell:
        stale = (now - self.latest_t) > stale_after if self.latest_t else True
        return PowerCell(
            source_id=self.source_id,
            label=self.label,
            watts=self.latest_watts,
            t_mono=self.latest_t,
            scope=self.scope,
            limit_w=self.limit_w,
            energy_wh=self.energy.wh,
            stale=stale or self.latest_watts is None,
            estimated=self.estimated,
            note=self.note,
        )


@dataclass
class SourceGroup:
    """All pipelines (power) + aux sources, with the shared stale rule."""

    pipelines: list[PowerPipeline]
    aux: list[Source] = field(default_factory=list)
    stale_after: float = 3.0
    #: total watts history (for total avg/max and the total graph line)
    total_history: RingBuffer = field(default_factory=lambda: RingBuffer(600))
    total_stats: Stats = field(default_factory=Stats)

    def power_sources(self) -> list[Source]:
        return [p.source for p in self.pipelines]

    def collect(self) -> dict[str, dict[str, list]]:
        """Sample every source independently; one failure never blocks the
        others (PLAN 4.2). Returns {source_id: {sensor_id: [Reading]}}."""
        grouped: dict[str, dict[str, list]] = {}
        for p in self.pipelines:
            grouped[p.source_id] = _safe_sample(p.source)
        for s in self.aux:
            grouped[f"aux:{s.name}"] = _safe_sample(s)
        return grouped

    def tick(self, grouped: dict[str, dict[str, list]]) -> None:
        for p in self.pipelines:
            p.tick(grouped.get(p.source_id, {}))
        total = self.total().watts
        if total is not None:
            now = time.monotonic()
            self.total_history.append(total, now)
            self.total_stats.add(total)

    def cells(self, now: float | None = None) -> list[PowerCell]:
        now = now if now is not None else time.monotonic()
        return [p.cell(now, self.stale_after) for p in self.pipelines]

    def total(self, now: float | None = None) -> TotalResult:
        return aggregate_powers(self.cells(now))

    def reset_stats(self) -> None:
        for p in self.pipelines:
            p.stats.reset()
            p.energy.reset()
            p.history = RingBuffer(p.history.maxlen)
        self.total_stats.reset()
        self.total_history = RingBuffer(self.total_history.maxlen)


def _safe_sample(source: Source) -> dict[str, list]:
    """sample() must not raise; belt-and-braces here too (PLAN 4.2)."""
    out: dict[str, list] = {}
    try:
        if not source.available():
            return out
        for r in source.sample():
            out.setdefault(r.sensor_id, []).append(r)
    except Exception:  # noqa: BLE001 - any source error -> no readings (n/a)
        return out
    return out


def build_group(
    sysroot_path: str | None = None,
    *,
    nvidia_include: list[str] | None = None,
    nvidia_exclude: list[str] | None = None,
    arc_backend: str = "auto",
    nvml_module=None,
    include_aux: bool = True,
) -> SourceGroup:
    """Default wiring: RAPL cpu + RAPL dram + Arc + each NVML GPU."""
    pipelines: list[PowerPipeline] = []

    rapl = RaplSource(sysroot_path)
    rapl_limits = rapl.domain_limits()
    rapl_ranges = rapl.domain_max_ranges()
    for dom, pl1 in rapl_limits.items():
        if dom.startswith("package"):
            pipelines.append(PowerPipeline(
                source_id=f"cpu:{dom}", label=f"CPU ({dom})",
                source=rapl, energy_sensor=f"energy.rapl.{dom}",
                scope="package", max_range=rapl_ranges.get(dom),
                limit_w=pl1,
            ))
        elif dom == "dram":
            pipelines.append(PowerPipeline(
                source_id="ram:dram", label="RAM (dram)",
                source=rapl, energy_sensor="energy.rapl.dram",
                scope="dram", max_range=rapl_ranges.get(dom),
            ))
    # dram absent -> n/a pipeline (no estimate unless configured; off default)
    if not any(p.source_id == "ram:dram" for p in pipelines):
        pipelines.append(PowerPipeline(
            source_id="ram:dram", label="RAM (dram)",
            source=_NullSource(), scope="dram",
            note="dram domain absent",
        ))

    arc = ArcSource(backend=arc_backend, root=sysroot_path)
    pipelines.append(PowerPipeline(
        source_id="arc", label="GPU0 Arc",
        source=arc, energy_sensor="energy.arc.card",
        instant_sensor="power.arc.card", limit_sensor="limit.arc.card",
        scope="card",
        note="UNVERIFIED",
    ))

    nvml = NvmlSource(include=nvidia_include, exclude=nvidia_exclude,
                      nvm=nvml_module)
    # one pipeline per device, discovered lazily via meta()
    for dev in _nvml_devices(nvml):
        pipelines.append(PowerPipeline(
            source_id=f"nvidia:{dev['index'] if 'index' in dev else dev['uuid']}",
            label=f"GPU {dev['name']}",
            source=_NvmlDeviceView(nvml, dev["uuid"], dev["index"]),
            energy_sensor=f"energy.nvml.gpu{dev['index']}",
            instant_sensor=f"power.nvml.gpu{dev['index']}",
            limit_sensor=f"limit.nvml.gpu{dev['index']}",
            counter_unit="mJ",
            scope="board",
        ))

    aux: list[Source] = []
    if include_aux:
        aux.append(HwmonScanner(sysroot_path))
        from .sources.cpu_proc import CpuProcSource

        aux.append(CpuProcSource(sysroot_path))
    return SourceGroup(pipelines=pipelines, aux=aux)


def _nvml_devices(nvml: NvmlSource) -> list[dict]:
    try:
        if not nvml.available():
            return []
        return nvml.meta().get("devices", [])
    except Exception:  # noqa: BLE001
        return []


class _NullSource:
    """Placeholder pipeline that is always unavailable -> shows n/a."""

    name = "none"

    def __init__(self) -> None:
        self.name = "none"

    def available(self) -> bool:
        return False

    def sample(self) -> list:
        return []

    def meta(self) -> dict:
        return {"backend": "none"}


class _NvmlDeviceView:
    """Filters the shared NvmlSource down to one device's readings."""

    def __init__(self, nvml: NvmlSource, uuid: str, index: int) -> None:
        self._nvml = nvml
        self._suffix = f".gpu{index}"
        self.name = f"nvml:{uuid}"

    def available(self) -> bool:
        return self._nvml.available()

    def sample(self) -> list:
        if not self._nvml.available():
            return []
        return [r for r in self._nvml.sample() if r.sensor_id.endswith(self._suffix)
                or f"{self._suffix}." in r.sensor_id]

    def meta(self) -> dict:
        return self._nvml.meta()
