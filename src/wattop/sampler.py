"""Tick scheduler (PLAN 4.2): independent per-source workers, stale handling,
the sampler NEVER pauses (counter baselines must stay valid — 7.1).

Each source samples in a worker thread with a timeout so a hung call (NVML in
a low-power state) marks that source stale instead of freezing everything.
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import Future, wait

from .model import Reading
from .pipeline import SourceGroup, _safe_sample


class Sampler:
    """Background scheduler. Call .start(); read state via group.cells()."""

    def __init__(
        self,
        group: SourceGroup,
        interval: float = 1.0,
        per_source: dict[str, float] | None = None,
        source_timeout: float | None = None,
    ) -> None:
        self.group = group
        self.interval = min(max(interval, 0.25), 10.0)
        self.per_source = per_source or {}
        self.source_timeout = source_timeout or max(2 * self.interval, 2.0)
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._last: dict[str, float] = {}
        #: source name -> (future, submitted_at) for samples still running
        self._inflight: dict[str, tuple] = {}
        self._aux_names = {s.name for s in group.aux}
        #: sensor_id -> latest Reading for aux sources (UI/log consume these)
        self.aux_latest: dict[str, Reading] = {}
        self.discards_total = 0
        self._thread: threading.Thread | None = None
        self.errors: dict[str, str] = {}

    # -- lifecycle ----------------------------------------------------------
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=self.source_timeout + 1.0)

    def _submit(self, source) -> "Future":
        """Run one sample on a DAEMON thread. ThreadPoolExecutor workers
        are non-daemon and joined at interpreter exit, so one hung
        source.sample() (NVML asleep) would block `q`-quit forever; daemon
        workers die with the process instead. The in-flight guard in _tick
        bounds concurrency to one thread per source."""
        fut: "Future" = Future()

        def run() -> None:
            if not fut.set_running_or_notify_cancel():
                return
            try:
                fut.set_result(_safe_sample(source))
            except BaseException as exc:  # noqa: BLE001
                fut.set_exception(exc)

        threading.Thread(target=run, name=f"wattop-src-{source.name}",
                         daemon=True).start()
        return fut

    # -- loop -----------------------------------------------------------------
    def _run(self) -> None:
        next_due = {p.source_id: 0.0 for p in self.group.pipelines}
        while not self._stop.is_set():
            t0 = time.monotonic()
            self._tick(t0, next_due)
            elapsed = time.monotonic() - t0
            self._stop.wait(max(self.interval - elapsed, 0.01))

    def _tick(self, now: float, next_due: dict[str, float]) -> None:
        # Submit only sources that are due AND not already in flight: a hung
        # source stays in flight exactly once instead of being re-submitted
        # and re-awaited every tick (which would stretch each tick by
        # N x source_timeout and mark every healthy source stale).
        pending: dict[str, tuple] = {}
        for p in self.group.pipelines:
            if p.source_id in self._inflight:
                continue
            iv = self.per_source.get(p.source_id, self.interval)
            if now >= next_due[p.source_id]:
                next_due[p.source_id] = now + iv
                fut = self._submit(p.source)
                self._inflight[p.source_id] = (fut, now)
                pending[p.source_id] = self._inflight[p.source_id]
        for s in self.group.aux:
            if s.name in self._inflight:
                continue
            iv = self.per_source.get(s.name)
            if iv and (now - self._last.get(s.name, 0.0)) < iv:
                continue
            self._last[s.name] = now
            fut = self._submit(s)
            self._inflight[s.name] = (fut, now)
            pending[s.name] = self._inflight[s.name]
        if pending:
            # ONE collective deadline for the whole tick, not per future.
            wait([f for f, _ in pending.values()],
                 timeout=self.source_timeout)

        grouped: dict[str, dict[str, list]] = {}
        aux_readings: dict[str, dict[str, list]] = {}
        for sid, (fut, submitted) in list(self._inflight.items()):
            if not fut.done():
                if now - submitted > self.source_timeout:
                    with self._lock:
                        self.errors[sid] = "timeout"
                continue  # still in flight: source ages via stale check
            self._inflight.pop(sid)
            try:
                readings = fut.result()
                with self._lock:
                    self.errors.pop(sid, None)
            except Exception as exc:  # noqa: BLE001 - source failure -> n/a
                readings = {}
                with self._lock:
                    self.errors[sid] = f"{type(exc).__name__}: {exc}"
            if sid in self._aux_names:
                aux_readings[sid] = readings
            else:
                grouped[sid] = readings
        # sources skipped this tick keep last values; staleness is checked by
        # cell() against stale_after, so do NOT overwrite their latest.
        self.group.tick(grouped)
        with self._lock:
            for readings in aux_readings.values():
                for _sid, rs in readings.items():
                    for r in rs:
                        self.aux_latest[r.sensor_id] = r
        with self._lock:
            self.discards_total = sum(p.delta.discards for p in self.group.pipelines)

    # -- one-shot (for --once / --probe) --------------------------------------
    def snapshot(self) -> dict:
        """One synchronous tick + snapshot; safe to call without start()."""
        now = time.monotonic()
        grouped: dict[str, dict[str, list]] = {}
        for p in self.group.pipelines:
            grouped[p.source_id] = _safe_sample(p.source)
        self.group.tick(grouped)
        for s in self.group.aux:
            for _sid, rs in _safe_sample(s).items():
                for r in rs:
                    with self._lock:
                        self.aux_latest[r.sensor_id] = r
        with self._lock:
            self.discards_total = sum(p.delta.discards
                                      for p in self.group.pipelines)
        return self.report(now)

    def report(self, now: float | None = None) -> dict:
        now = now if now is not None else time.monotonic()
        cells = self.group.cells(now)
        total = self.group.total(now)
        return {
            "t_mono": now,
            "interval": self.interval,
            "sources": [
                {
                    "source_id": c.source_id,
                    "label": c.label,
                    "watts": c.watts,
                    "scope": c.scope,
                    "limit_w": c.limit_w,
                    "energy_wh": c.energy_wh,
                    "available": c.available,
                    "stale": c.stale,
                    "estimated": c.estimated,
                    "note": c.note,
                }
                for c in cells
            ],
            "total": {
                "watts": total.watts,
                "partial": total.partial,
                "contributing": total.contributing,
                "excluded": total.excluded,
            },
            "energy_wh": sum(c.energy_wh for c in cells),
            "discards": self.discards_total,
            "errors": self.errors_snapshot(),
        }

    def errors_snapshot(self) -> dict[str, str]:
        with self._lock:
            return dict(self.errors)

    def aux_snapshot(self) -> dict:
        """Locked shallow copy of latest aux readings. UI/CSV/Prometheus
        MUST iterate this, never the live dict: new sensor ids appearing
        mid-frame resize it -> RuntimeError during iteration."""
        with self._lock:
            return dict(self.aux_latest)
