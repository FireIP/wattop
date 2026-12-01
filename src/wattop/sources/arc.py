"""Intel Arc B580 power (PLAN 5.3). Riskiest part: xe driver interfaces.

All candidate backends sit behind one ArcSource interface; selection is
runtime/config. Which backend actually works on the target host is confirmed
from user probe output — every path here is defensive and UNVERIFIED until
then. Preference order (probe decides):

  1. xe-hwmon  : hwmon node whose `device` symlink resolves to the Arc PCI
                 address and whose `name` is `xe`. Prefer energy*_input (uJ)
                 with *_label, else power*_input (uW).
  2. xpu-smi   : Intel XPU Manager `dump`/JSON output.
  3. gpu-top   : `intel_gpu_top -J` (newer/patchier on xe; last resort).

Reading hwmon can wake the card from runtime suspend -> use a slower
per-source interval (--arc-interval / [intervals] arc).
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from pathlib import Path

from ..model import Reading
from .base import available_int_files, read_int_file, read_str_file, sysroot

# PCI address from the host spec, for MATCHING ONLY (never the sole path).
ARC_B580_PCI = "0000:19:00.0"


class ArcSource:
    name = "arc"

    def __init__(
        self,
        backend: str = "auto",            # auto | hwmon | xpu-smi | gpu-top | off
        root: str | None = None,
        pci: str = ARC_B580_PCI,
        timeout: float = 2.0,
    ) -> None:
        self.backend_pref = backend
        self.root = sysroot(root)
        self.pci = pci.lower()
        self.timeout = timeout
        self._backend: str | None = None
        self._hwmon_dir: Path | None = None
        self._error: str | None = None

    # -- backend selection --------------------------------------------------
    def _choose(self) -> str | None:
        if self._backend is not None:
            return self._backend
        if self.backend_pref in ("off", "none"):
            return None
        if self.backend_pref != "auto":
            if self.backend_pref == "hwmon" and self._find_hwmon() is None:
                # explicit hwmon backend with no node present: unavailable,
                # not an available source that silently samples nothing
                return None
            self._backend = self.backend_pref
            return self._backend
        if self._find_hwmon() is not None:
            self._backend = "hwmon"
        elif shutil.which("xpu-smi"):
            self._backend = "xpu-smi"
        elif shutil.which("intel_gpu_top"):
            self._backend = "gpu-top"
        else:
            self._backend = None
        return self._backend

    def _find_hwmon(self) -> Path | None:
        """Locate the xe hwmon node by device symlink + name, not driver."""
        if self._hwmon_dir is not None:
            return self._hwmon_dir
        base = self.root / "class" / "hwmon"
        try:
            nodes = sorted(base.glob("hwmon*"))
        except OSError:
            return None
        for h in nodes:
            name = read_str_file(h / "name")
            dev = _readlink(h / "device")
            # both must match (module docstring): name==xe AND the device
            # symlink resolves to the Arc PCI address. An OR would bind a
            # wrong node when several xe devices exist.
            if name == "xe" and dev is not None and self.pci in dev.lower():
                self._hwmon_dir = h
                return h
        return None

    def available(self) -> bool:
        try:
            return self._choose() is not None
        except Exception as exc:  # noqa: BLE001
            self._error = f"{type(exc).__name__}: {exc}"
            return False

    # -- sampling -----------------------------------------------------------
    def sample(self) -> list[Reading]:
        try:
            b = self._choose()
        except Exception as exc:  # noqa: BLE001
            self._error = f"{type(exc).__name__}: {exc}"
            return []
        t = time.monotonic()
        if b == "hwmon":
            return self._sample_hwmon(t)
        if b == "xpu-smi":
            return self._sample_xpu_smi(t)
        if b == "gpu-top":
            return self._sample_gpu_top(t)
        return []

    # backend: xe hwmon (preferred). UNVERIFIED file names until probe.
    def _sample_hwmon(self, t: float) -> list[Reading]:
        h = self._hwmon_dir
        if h is None:
            return []
        out: list[Reading] = []
        # energy counters (uJ per hwmon docs, UNVERIFIED for xe) preferred
        # over instantaneous power (uW). Canonical id "energy.arc.card" so the
        # pipeline does not depend on the kernel's *_label wording.
        energy = available_int_files(h, "energy*_input")
        power = available_int_files(h, "power*_input")
        self._note = None
        if energy:
            f = energy[0]
            out.append(Reading("energy.arc.card", "power",
                               float(read_int_file(f) or 0), "uJ", t, "card"))
            self._note = f"hwmon {f.name}"
        elif power:
            f = power[0]
            out.append(Reading("power.arc.card", "power",
                               (read_int_file(f) or 0) / 1e6, "W", t, "card"))
            self._note = f"hwmon {f.name} (instant)"
        # caps for bars
        caps = available_int_files(h, "power*_max") + available_int_files(h, "power*_cap")
        for f in caps[:1]:
            out.append(Reading("limit.arc.card", "power",
                               (read_int_file(f) or 0) / 1e6, "W", t, "card"))
        # aux temps/fans if exposed
        for f in available_int_files(h, "temp*_input"):
            out.append(Reading(
                f"temp.arc.{_stem_key(f.stem)}", "temp",
                (read_int_file(f) or 0) / 1000.0, "C", t, "card"))
        for f in available_int_files(h, "fan*_input"):
            out.append(Reading(
                f"fan.arc.{_stem_key(f.stem)}", "fan",
                float(read_int_file(f) or 0), "rpm", t, "card"))
        return out

    # backend: xpu-smi dump JSON (fallback). UNVERIFIED output schema.
    def _sample_xpu_smi(self, t: float) -> list[Reading]:
        cmd = ["xpu-smi", "dump", "-d", "0", "-m", "0,1,18,22", "-j"]
        data = _run_json(cmd, self.timeout)
        self._note = "xpu-smi dump"
        if not data:
            return []
        out: list[Reading] = []
        cards = data if isinstance(data, list) else data.get("cards", [data])
        for card in cards:
            p = _first_number(card, ("power", "card_power", "Package"))
            if p is not None:
                out.append(Reading("power.arc.card", "power", float(p),
                                   "W", t, "card"))
        return out

    # backend: intel_gpu_top -J (last resort). UNVERIFIED xe support.
    def _sample_gpu_top(self, t: float) -> list[Reading]:
        cmd = ["intel_gpu_top", "-J", "-s", "500", "-n", "1"]
        data = _run_json(cmd, self.timeout)
        self._note = "intel_gpu_top -J"
        if not data:
            return []
        out: list[Reading] = []
        eng = data if isinstance(data, dict) else (data[0] if data else {})
        # `energy` is a cumulative counter (mJ) -> counter path like hwmon;
        # never emit it as instant W (the pipeline would trapezoid-integrate
        # a monotonically growing value into energy_wh).
        e = _first_number(eng, ("energy",))
        if e is not None:
            out.append(Reading("energy.arc.card", "power", float(e),
                               "mJ", t, "card"))
            return out
        p = _first_number(eng, ("power",))
        if p is not None:
            out.append(Reading("power.arc.card", "power", float(p),
                               "W", t, "card"))
        return out

    def meta(self) -> dict:
        try:
            b = self._choose()
        except Exception as exc:  # noqa: BLE001
            self._error = f"{type(exc).__name__}: {exc}"
            b = None
        return {
            "backend": b,
            "hwmon_dir": str(self._hwmon_dir) if self._hwmon_dir else None,
            "error": self._error,
            "note": getattr(self, "_note", None),
            "verified": False,  # UNVERIFIED until user probe output
        }


def _readlink(path: Path) -> str | None:
    try:
        return str(path.resolve())
    except OSError:
        return None


def _stem_key(stem: str) -> str:
    m = re.search(r"(\d+)", stem)
    return m.group(1) if m else stem


def _run_json(cmd: list[str], timeout: float) -> object | None:
    if not shutil.which(cmd[0]):
        return None
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (subprocess.TimeoutExpired, OSError):
        return None
    if r.returncode != 0 or not r.stdout.strip():
        return None
    try:
        return json.loads(r.stdout)
    except json.JSONDecodeError:
        # intel_gpu_top may emit NDJSON; take first valid object line
        for line in r.stdout.splitlines():
            try:
                return json.loads(line)
            except json.JSONDecodeError:
                continue
        return None


def _first_number(obj: object, keys: tuple[str, ...]) -> float | None:
    if isinstance(obj, dict):
        for k in keys:
            v = obj.get(k)
            if isinstance(v, (int, float)):
                return float(v)
        for v in obj.values():
            r = _first_number(v, keys)
            if r is not None:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = _first_number(v, keys)
            if r is not None:
                return r
    return None
