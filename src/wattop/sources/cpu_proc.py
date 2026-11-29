"""CPU utilization, frequency, memory, thermal throttle counters (PLAN 6).

psutil does CPU%/mem; throttle counts come from sysfs and are exposed as a
rising-count flag. All optional: missing data hides, never errors.
"""

from __future__ import annotations

import time

from ..model import Reading
from .base import read_int_file, sysroot


class CpuProcSource:
    name = "cpu_proc"

    def __init__(self, root: str | None = None) -> None:
        self.root = sysroot(root)
        self._psutil = None

    def _mod(self):
        if self._psutil is None:
            import psutil

            self._psutil = psutil
        return self._psutil

    def available(self) -> bool:
        try:
            self._mod()
            return True
        except Exception:  # noqa: BLE001
            return False

    def sample(self) -> list[Reading]:
        t = time.monotonic()
        out: list[Reading] = []
        try:
            ps = self._mod()
            out.append(Reading("util.cpu.total", "util",
                               float(ps.cpu_percent(None)), "%", t, "package"))
            vm = ps.virtual_memory()
            out.append(Reading("mem.ram.used", "mem", float(vm.used),
                               "B", t, "package"))
            out.append(Reading("mem.ram.available", "mem", float(vm.available),
                               "B", t, "package"))
            freq = getattr(ps, "cpu_freq", lambda percpu=False: None)(percpu=False)
            if freq and freq.current:
                out.append(Reading("freq.cpu.current", "freq",
                                   float(freq.current), "MHz", t, "package"))
        except Exception:  # noqa: BLE001 - psutil can raise on exotic kernels
            pass
        # cpufreq current frequency (fallback / per policy)
        for pol in sorted((self.root / "devices" / "system" / "cpufreq").glob("cpu*/scaling_cur_freq")):
            v = read_int_file(pol)
            if v is not None:
                cpu = pol.parent.name
                out.append(Reading(f"freq.cpu.{cpu}", "freq",
                                   v / 1000.0, "MHz", t, "package"))
                break
        # thermal throttle counters -> flag when any count > 0
        total_throttle = 0
        try:
            paths = list((self.root / "devices" / "system" / "cpu").glob("cpu*/thermal_throttle/*_count"))
        except OSError:
            paths = []
        for p in paths:
            v = read_int_file(p)
            if v:
                total_throttle += v
        if paths:
            out.append(Reading("flag.cpu.throttle", "flag",
                               float(total_throttle), "", t, "package"))
        return out

    def meta(self) -> dict:
        return {"backend": "psutil+sysfs"}
