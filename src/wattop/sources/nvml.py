"""NVIDIA GPU power + aux via NVML (PLAN 5.2).

Device discovery/selection matches UUID or PCI bus ID, never position —
the per-device sensor ids are then index-keyed (gpu0, gpu1, ...) from the
matched device's enumeration order. Power prefers the total-energy counter
(mJ) so the sampler can use deltas; falls back to the smoothed
instantaneous power (mW) when the counter is unsupported.

The NVML module is injected (`nvm` argument) so tests run without a GPU.
Import errors and init failures degrade to "unavailable", never a crash.
"""

from __future__ import annotations

import time
from typing import Any

from ..model import Reading


class NvmlDevice:
    """One GPU's readings, produced from a device handle."""

    def __init__(self, handle: Any, uuid: str, name: str, pci: str, index: int) -> None:
        self.handle = handle
        self.uuid = uuid
        self.name = name
        self.pci = pci
        self.index = index
        self.uses_energy_counter = False


class NvmlSource:
    name = "nvml"

    def __init__(
        self,
        include: list[str] | None = None,     # UUIDs or PCI bus IDs to keep
        exclude: list[str] | None = None,     # UUIDs or PCI bus IDs to drop
        nvm: Any = None,                      # injected pynvml module
    ) -> None:
        self.include = [s.lower() for s in (include or [])]
        self.exclude = [s.lower() for s in (exclude or [])]
        self._nvm = nvm
        self._devices: list[NvmlDevice] | None = None
        self._error: str | None = None
        # same-tick result cache: each GPU pipeline samples through one
        # shared source (views filter per device); without this, N GPUs
        # repeat the full NVML round-trip N times per tick. A repeat call
        # within _CACHE_BURST_S (same tick) reuses the previous result.
        self._cache: list[Reading] | None = None
        self._cache_at: float = 0.0

    # -- lifecycle ----------------------------------------------------------
    def _module(self) -> Any:
        if self._nvm is None:
            import pynvml  # nvidia-ml-py; absent or broken -> unavailable

            self._nvm = pynvml
        return self._nvm

    def available(self) -> bool:
        try:
            self._ensure_devices()
        except Exception as exc:  # noqa: BLE001 - any NVML failure = n/a
            self._error = f"{type(exc).__name__}: {exc}"
            return False
        return bool(self._devices)

    def _ensure_devices(self) -> None:
        if self._devices is not None:
            return
        nvm = self._module()
        nvm.nvmlInit()
        count = nvm.nvmlDeviceGetCount()
        devs: list[NvmlDevice] = []
        for i in range(count):
            h = nvm.nvmlDeviceGetHandleByIndex(i)
            try:
                uuid = str(nvm.nvmlDeviceGetUUID(h))
            except Exception:  # noqa: BLE001
                uuid = f"gpu-{i}"
            try:
                name = str(nvm.nvmlDeviceGetName(h))
            except Exception:  # noqa: BLE001
                name = f"GPU {i}"
            pci = self._pci_of(nvm, h, i)
            if not self._selected(uuid, pci):
                continue
            devs.append(NvmlDevice(h, uuid, name, pci, i))
        self._devices = devs

    @staticmethod
    def _pci_of(nvm: Any, h: Any, index: int) -> str:
        try:
            d = nvm.nvmlDeviceGetPciInfo(h)
            bus_id = d.busId
            if isinstance(bus_id, bytes):
                bus_id = bus_id.decode()
            # "0000:65:00.0" canonical form
            return str(bus_id).lower()
        except Exception:  # noqa: BLE001
            return ""

    def _selected(self, uuid: str, pci: str) -> bool:
        ident = [uuid.lower(), pci]
        if self.exclude and any(x in ident for x in self.exclude):
            return False
        if self.include:
            return any(x in ident for x in self.include)
        return True

    # -- sampling -----------------------------------------------------------
    _CACHE_BURST_S = 0.1

    def sample(self) -> list[Reading]:
        now = time.monotonic()
        if self._cache is not None and (now - self._cache_at) < self._CACHE_BURST_S:
            return self._cache
        out = self._sample_all(now)
        self._cache, self._cache_at = out, now
        return out

    def _sample_all(self, t: float) -> list[Reading]:
        if self._devices is None:
            try:
                self._ensure_devices()
            except Exception:  # noqa: BLE001
                return []
        nvm = self._module()
        out: list[Reading] = []
        for dev in self._devices or []:
            sid = f"gpu{dev.index}"
            # energy counter preferred
            try:
                mj = nvm.nvmlDeviceGetTotalEnergyConsumption(dev.handle)
                out.append(Reading(f"energy.nvml.{sid}", "power", float(mj),
                                   "mJ", t, "board"))
                dev.uses_energy_counter = True
            except Exception:  # noqa: BLE001 - counter unsupported -> instant
                dev.uses_energy_counter = False
                w = self._call(nvm, "nvmlDeviceGetPowerUsage", dev.handle)
                if w is not None:
                    out.append(Reading(f"power.nvml.{sid}", "power",
                                       w / 1000.0, "W", t, "board"))
            # limit + aux (each independently optional)
            plim = self._call(nvm, "nvmlDeviceGetPowerManagementLimit", dev.handle)
            if plim is not None:
                out.append(Reading(f"limit.nvml.{sid}", "power",
                                   plim / 1000.0, "W", t, "board"))
            temp = self._call(nvm, "nvmlDeviceGetTemperature", dev.handle, 0)
            if temp is not None:
                out.append(Reading(f"temp.nvml.{sid}", "temp", float(temp),
                                   "C", t, "card"))
            fan = self._call(nvm, "nvmlDeviceGetFanSpeed", dev.handle)
            if fan is not None:
                out.append(Reading(f"fan.nvml.{sid}", "fan", float(fan),
                                   "%", t, "card"))
            util = self._obj(nvm, "nvmlDeviceGetUtilizationRates", dev.handle)
            if util is not None:
                out.append(Reading(f"util.nvml.{sid}.gpu", "util",
                                   float(util.gpu), "%", t, "card"))
                out.append(Reading(f"util.nvml.{sid}.mem", "util",
                                   float(util.memory), "%", t, "card"))
            mem = self._obj(nvm, "nvmlDeviceGetMemoryInfo", dev.handle)
            if mem is not None:
                out.append(Reading(f"mem.nvml.{sid}.used", "mem",
                                   float(mem.used), "B", t, "card"))
            for kind, fn, unit in (
                ("freq", "nvmlDeviceGetClockInfo", "MHz"),
            ):
                for field_, arg in (("gpu", 1), ("mem", 2)):
                    v = self._call(nvm, fn, dev.handle, arg)
                    if v is not None:
                        out.append(Reading(f"{kind}.nvml.{sid}.{field_}",
                                           kind, float(v), unit, t, "card"))
            thr = self._call(nvm, "nvmlDeviceGetCurrentClocksThrottleReasons",
                             dev.handle)
            if thr is not None:
                out.append(Reading(f"flag.nvml.{sid}.throttle", "flag",
                                   float(thr), "", t, "card"))
        return out

    @staticmethod
    def _call(nvm: Any, fn: str, *args: Any) -> float | None:
        try:
            return float(getattr(nvm, fn)(*args))
        except Exception:  # noqa: BLE001 - per-property unsupported is normal
            return None

    @staticmethod
    def _obj(nvm: Any, fn: str, *args: Any):
        """Call returning an object (utilization, memory info); None on error.
        Must NOT go through _call, which float()s the return."""
        try:
            return getattr(nvm, fn)(*args)
        except Exception:  # noqa: BLE001
            return None

    def meta(self) -> dict:
        if self._devices is None and self._error is None:
            try:
                self._ensure_devices()
            except Exception as exc:  # noqa: BLE001
                self._error = f"{type(exc).__name__}: {exc}"
        return {
            "backend": "nvml",
            "error": self._error,
            "devices": [
                {"uuid": d.uuid, "name": d.name, "pci": d.pci,
                 "index": d.index,
                 "energy_counter": d.uses_energy_counter or None}
                for d in (self._devices or [])
            ],
        }
