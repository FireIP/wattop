"""CPU package and RAM (DRAM) power via powercap sysfs (PLAN 5.1).

Powercap only, never raw MSRs. Multi-socket: sum all package-* domains.
energy_uj is root-only on current kernels; the README ships a tmpfiles rule
that grants a `powermon` group read access.

Paths confirmed on the target host from probe output; until then every path
guess here is defensive and marked UNVERIFIED.
"""

from __future__ import annotations

import time
from pathlib import Path

from ..model import Reading
from .base import read_int_file, read_str_file, sysroot

POWERCAP_GLOBS = (
    "class/powercap/intel-rapl*",       # canonical
    "class/powercap/intel-rapl.0*",     # UNVERIFIED alternate naming
)


class Domain:
    """One RAPL domain (package-N, dram, core, uncore)."""

    def __init__(self, path: Path, name: str) -> None:
        self.path = path
        self.name = name            # package-0, dram, core-0, uncore, ...
        self.energy_path = path / "energy_uj"
        self.max_range = read_int_file(path / "max_energy_range_uj")
        # PL1 (long term) for bars/limits; constraint_1 is PL2 (burst).
        self.pl1_w = _limit_w(path, 0)
        self.pl2_w = _limit_w(path, 1)


class RaplSource:
    """Yields power.cpu.<domain> readings for package + dram domains."""

    name = "rapl"

    def __init__(self, root: str | None = None, include_subdomains: bool = False) -> None:
        self.root = sysroot(root)
        self.include_subdomains = include_subdomains
        self._domains: list[Domain] | None = None

    # -- discovery ---------------------------------------------------------
    def _powercap_base(self) -> Path | None:
        for glob in POWERCAP_GLOBS:
            matches = list(self.root.glob(glob))
            if matches:
                return self.root
        return None

    def discover(self) -> list[Domain]:
        """Enumerate readable intel-rapl domains."""
        base = self.root / "class" / "powercap"
        domains: list[Domain] = []
        try:
            entries = sorted(base.glob("intel-rapl*"))
        except OSError:
            return domains
        for d in entries:
            name = read_str_file(d / "name")
            if name is None:
                continue  # not a domain node, or unreadable name
            if not (d / "energy_uj").exists():
                continue  # the root "intel-rapl" node has no energy_uj
            if not self.include_subdomains and _is_subdomain(name):
                continue  # core/uncore optional detail
            domains.append(Domain(d, name))
        return domains

    # -- Source protocol ---------------------------------------------------
    def available(self) -> bool:
        if self._domains is None:
            self._domains = self.discover()
        return any((d.energy_path).exists() for d in self._domains)

    def sample(self) -> list[Reading]:
        if self._domains is None:
            self._domains = self.discover()
        t = time.monotonic()
        out: list[Reading] = []
        for d in self._domains:
            uj = read_int_file(d.energy_path)
            if uj is None:
                continue  # missing or EACCES -> this domain shows n/a
            out.append(Reading(
                sensor_id=f"energy.rapl.{d.name}",
                kind="power",
                value=float(uj),
                unit="uJ",
                t_mono=t,
                scope=_scope_for(d.name),
            ))
        return out

    def meta(self) -> dict:
        if self._domains is None:
            self._domains = self.discover()
        return {
            "backend": "powercap",
            "paths": [str(d.path) for d in self._domains],
            "domains": [
                {
                    "name": d.name,
                    "energy_uj_readable": (d.energy_path).exists(),
                    "max_energy_range_uj": d.max_range,
                    "pl1_w": d.pl1_w,
                    "pl2_w": d.pl2_w,
                }
                for d in self._domains
            ],
        }

    def domain_limits(self) -> dict[str, float | None]:
        if self._domains is None:
            self._domains = self.discover()
        return {d.name: d.pl1_w for d in self._domains}

    def domain_max_ranges(self) -> dict[str, int | None]:
        if self._domains is None:
            self._domains = self.discover()
        return {d.name: d.max_range for d in self._domains}


def _is_subdomain(name: str) -> bool:
    return name.startswith("core") or name.startswith("uncore")


def _scope_for(name: str) -> str:
    if name.startswith("package"):
        return "package"
    if name == "dram":
        return "dram"
    if name.startswith("core"):
        return "core"
    if name.startswith("uncore"):
        return "uncore"
    return name


def _limit_w(path: Path, constraint: int) -> float | None:
    uw = read_int_file(path / f"constraint_{constraint}_power_limit_uw")
    if uw is None or uw <= 0:
        # Some kernels use *_power_limit_uw only for index 0; treat 0 as unset.
        return None
    return uw / 1_000_000.0
