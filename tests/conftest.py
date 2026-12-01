"""Fake-sysfs tree builders used across tests.

Synthetic layouts modelled on documented powercap/hwmon conventions. The real
target host layout (from the user's probe) will replace/extend these; until
then every fixture here is synthetic.
"""

from __future__ import annotations

from pathlib import Path

import pytest


def _w(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def make_rapl_tree(root: Path, *, dram: bool = True, readable: bool = True,
                   pl1_w: int = 140, pkg_energy: int = 5_000_000_000,
                   dram_energy: int = 800_000_000) -> None:
    """<root>/class/powercap/intel-rapl:0 (package-0) [+ :0:memory:0 (dram)]."""
    base = root / "class" / "powercap"
    pkg = base / "intel-rapl:0"
    _w(pkg / "name", "package-0\n")
    _w(pkg / "max_energy_range_uj", "262143999999\n")
    _w(pkg / "constraint_0_power_limit_uw", f"{pl1_w * 1_000_000}\n")
    _w(pkg / "constraint_1_power_limit_uw", f"{pl1_w * 1_250_000}\n")
    if readable:
        _w(pkg / "energy_uj", str(pkg_energy) + "\n")
    else:
        # root-only emulation: a directory at energy_uj makes read_text()
        # raise IsADirectoryError (an OSError) even when tests run as root.
        (pkg / "energy_uj").parent.mkdir(parents=True, exist_ok=True)
        (pkg / "energy_uj").mkdir()
    if dram:
        dram_dir = base / "intel-rapl:0:memory:0"
        _w(dram_dir / "name", "dram\n")
        _w(dram_dir / "max_energy_range_uj", "262143999999\n")
        _w(dram_dir / "energy_uj", str(dram_energy) + "\n")


def make_xe_hwmon(
    root: Path,
    *,
    name: str = "xe",
    pci: str = "0000:19:00.0",
    energy: bool = True,
    power_instant: bool = False,
    temp: bool = True,
    fan: bool = False,
) -> Path:
    """hwmon node for the Arc: name=xe, device symlink -> PCI, energy1_input."""
    hw = root / "class" / "hwmon" / "hwmon5"
    _w(hw / "name", name + "\n")
    # device symlink: emulate readlink resolve -> .../pci0000:19/0000:19:00.0
    dev = hw / "device"
    target = root / "devices" / "pci0000:19" / pci
    target.mkdir(parents=True, exist_ok=True)
    if dev.exists() or dev.is_symlink():
        dev.unlink()
    dev.symlink_to(target, target_is_directory=True)
    if energy:
        _w(hw / "energy1_input", "12345678\n")
        _w(hw / "energy1_label", "card power\n")
    if power_instant:
        _w(hw / "power1_input", "18400000\n")
    _w(hw / "power1_max", "190000000\n")
    if temp:
        _w(hw / "temp1_input", "39000\n")
        _w(hw / "temp1_label", "GPU\n")
    if fan:
        _w(hw / "fan1_input", "820\n")
    return hw


def make_coretemp(root: Path, pkg_temp: int = 48_000) -> Path:
    hw = root / "class" / "hwmon" / "hwmon1"
    _w(hw / "name", "coretemp\n")
    _w(hw / "temp1_input", f"{pkg_temp}\n")
    _w(hw / "temp1_label", "Package id 0\n")
    _w(hw / "temp1_crit", "100000\n")
    return hw


def make_nvme(root: Path, composite: int = 38_000) -> Path:
    hw = root / "class" / "hwmon" / "hwmon3"
    _w(hw / "name", "nvme\n")
    _w(hw / "temp1_input", f"{composite}\n")
    _w(hw / "temp1_label", "Composite\n")
    return hw


def make_superio(root: Path, *, with_power: bool = False, labelled_volts: bool = True) -> Path:
    hw = root / "class" / "hwmon" / "hwmon7"
    _w(hw / "name", "it8728\n")
    _w(hw / "in0_input", "12000\n")   # mV (needs label to be shown)
    _w(hw / "temp1_input", "35000\n")
    if labelled_volts:
        _w(hw / "in0_label", "+12V\n")
    if with_power:
        _w(hw / "power1_input", "45000000\n")
        _w(hw / "power1_label", "GPU PWR\n")
    return hw


@pytest.fixture
def fake_sysfs(tmp_path: Path) -> Path:
    """A fully populated synthetic host: rapl pkg+dram, xe hwmon, coretemp,
    nvme, Super-I/O. Returns the sysroot path."""
    make_rapl_tree(tmp_path)
    make_xe_hwmon(tmp_path, energy=True, temp=True)
    make_coretemp(tmp_path)
    make_nvme(tmp_path)
    make_superio(tmp_path)
    return tmp_path
