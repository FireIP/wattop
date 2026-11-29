"""hwmon discovery against several fake layouts (PLAN 14)."""

from wattop.sources.arc import ArcSource
from wattop.sources.hwmon import HwmonScanner
from wattop.sources.rapl import RaplSource

from conftest import make_rapl_tree, make_superio, make_xe_hwmon


def test_arc_finds_xe_hwmon_by_name_and_pci(fake_sysfs):
    arc = ArcSource(root=str(fake_sysfs))
    assert arc.available()
    assert arc._choose() == "hwmon"
    assert arc._hwmon_dir.name == "hwmon5"


def test_arc_energy_reading_and_cap(fake_sysfs):
    arc = ArcSource(root=str(fake_sysfs))
    rs = arc.sample()
    energy = [r for r in rs if r.sensor_id == "energy.arc.card"]
    assert len(energy) == 1
    assert energy[0].unit == "uJ"
    assert energy[0].value == 12345678
    caps = [r for r in rs if r.sensor_id == "limit.arc.card"]
    assert caps and abs(caps[0].value - 190.0) < 1e-9  # uW -> W
    temps = [r for r in rs if r.kind == "temp"]
    assert temps and abs(temps[0].value - 39.0) < 1e-9


def test_arc_prefers_energy_over_instant(tmp_path):
    make_xe_hwmon(tmp_path, energy=True, power_instant=True)
    arc = ArcSource(root=str(tmp_path))
    rs = arc.sample()
    assert any(r.sensor_id == "energy.arc.card" for r in rs)
    assert not any(r.sensor_id == "power.arc.card" for r in rs)


def test_arc_instant_power_when_no_energy(tmp_path):
    make_xe_hwmon(tmp_path, energy=False, power_instant=True)
    arc = ArcSource(root=str(tmp_path))
    rs = arc.sample()
    p = [r for r in rs if r.sensor_id == "power.arc.card"]
    assert p and abs(p[0].value - 18.4) < 1e-9  # 18400000 uW


def test_arc_absent_is_unavailable_not_crash(tmp_path):
    make_xe_hwmon(tmp_path)  # pci match exists but energy missing is fine
    (tmp_path / "class/hwmon/hwmon5/energy1_input").unlink()
    # still finds the node (it exists); energy absent -> empty power readings
    arc = ArcSource(root=str(tmp_path))
    rs = arc.sample()
    assert not any(r.sensor_id.startswith(("energy.arc", "power.arc")) for r in rs)


def test_arc_backend_off():
    arc = ArcSource(backend="off")
    assert not arc.available()
    assert arc.sample() == []


def test_hwmon_scanner_groups_and_labels(fake_sysfs):
    sc = HwmonScanner(root=str(fake_sysfs))
    rs = sc.sample()
    ids = {r.sensor_id: r for r in rs}
    assert any("coretemp" in k for k in ids)         # CPU temps
    assert any("nvme" in k for k in ids)             # NVMe composite
    # unlabelled voltage hidden; +12V labelled shown
    volt = [r for r in rs if r.kind == "volt"]
    assert any(abs(r.value - 12.0) < 1e-9 for r in volt)
    # crit propagated
    crits = [r for r in rs if r.sensor_id.endswith(".crit")]
    assert any("coretemp" in c.sensor_id for c in crits)


def test_hwmon_superio_power_only_when_present(tmp_path):
    make_superio(tmp_path, with_power=False)
    sc = HwmonScanner(root=str(tmp_path))
    assert not [r for r in sc.sample() if r.kind == "power"]
    make_superio(tmp_path, with_power=True)
    sc2 = HwmonScanner(root=str(tmp_path))
    pw = [r for r in sc2.sample() if r.kind == "power"]
    assert pw and abs(pw[0].value - 45.0) < 1e-9  # 45000000 -> 45 W


def test_rapl_discovery_domains(fake_sysfs):
    rapl = RaplSource(root=str(fake_sysfs))
    names = {d.name for d in rapl.discover()}
    assert "package-0" in names and "dram" in names
    assert rapl.domain_limits()["package-0"] == 140.0


def test_rapl_dram_absent(tmp_path):
    make_rapl_tree(tmp_path, dram=False)
    rapl = RaplSource(root=str(tmp_path))
    names = {d.name for d in rapl.discover()}
    assert "dram" not in names


def test_missing_dirs_degrade(tmp_path):
    # empty sysroot: nothing crashes
    assert RaplSource(root=str(tmp_path)).sample() == []
    assert HwmonScanner(root=str(tmp_path)).sample() == []
    assert not ArcSource(root=str(tmp_path)).available()
