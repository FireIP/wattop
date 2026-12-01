"""Fault injection: EACCES, vanished file, huge delta, hung source (PLAN 14).

The UI/sampler must degrade to n/a / stale / partial, never crash.
"""

import time

from wattop.model import Reading
from wattop.pipeline import PowerPipeline, SourceGroup
from wattop.sampler import Sampler
from wattop.sources.base import read_int_file

from conftest import make_rapl_tree, make_xe_hwmon


def test_unreadable_energy_shows_na(fake_sysfs, monkeypatch):
    """energy_uj unreadable (e.g. root-only, emulated by a directory) -> that
    domain drops out of readings (UI shows n/a), other domains survive."""
    energy = fake_sysfs / "class/powercap/intel-rapl:0/energy_uj"
    energy.unlink()
    energy.mkdir()  # read_text() now raises IsADirectoryError (an OSError)

    from wattop.sources.rapl import RaplSource

    rapl = RaplSource(root=str(fake_sysfs))
    ids = [r.sensor_id for r in rapl.sample()]
    assert "energy.rapl.package-0" not in ids   # unreadable -> dropped
    assert "energy.rapl.dram" in ids            # readable -> kept


def test_unreadable_energy_marks_source_unavailable(tmp_path):
    """available()/meta() must probe readability, not existence: root-only
    energy_uj passes exists() (stat works) but fails the read."""
    make_rapl_tree(tmp_path, dram=False, readable=False)

    from wattop.sources.rapl import RaplSource

    rapl = RaplSource(root=str(tmp_path))
    assert rapl.available() is False
    assert rapl.meta()["domains"][0]["energy_uj_readable"] is False


def test_read_int_file_swallows_errors(tmp_path):
    good = tmp_path / "x"
    good.write_text("42")
    assert read_int_file(good) == 42
    assert read_int_file(tmp_path / "missing") is None
    bad = tmp_path / "bad"
    bad.write_text("not-an-int")
    assert read_int_file(bad) is None


def test_vanished_file_mid_run_degrades(fake_sysfs):
    from wattop.sources.rapl import RaplSource

    rapl = RaplSource(root=str(fake_sysfs))
    assert rapl.sample()  # first sample has readings
    (fake_sysfs / "class/powercap/intel-rapl:0/energy_uj").unlink()
    ids = [r.sensor_id for r in rapl.sample()]
    assert "energy.rapl.package-0" not in ids  # dropped, no exception


def test_huge_delta_discarded_keeps_total_sane(fake_sysfs, monkeypatch):
    import wattop.pipeline as pl

    clock = {"t": 0.0}
    monkeypatch.setattr(pl.time, "monotonic", lambda: clock["t"])
    make_rapl_tree(fake_sysfs, pl1_w=140)
    group = _group(fake_sysfs)
    p = group.pipelines[0]  # cpu
    # feed a suspend-sized jump after a baseline
    p.tick({"energy.rapl.package-0": [
        Reading("energy.rapl.package-0", "power", 1e6, "uJ", 0.0, "package")]})
    clock["t"] = 1.0
    p.tick({"energy.rapl.package-0": [
        Reading("energy.rapl.package-0", "power", 1e12, "uJ", 1.0, "package")]})
    assert p.delta.discards >= 1
    # latest_watts unchanged from a plausible value; implausible one rejected
    assert p.latest_watts is None or p.latest_watts < 3 * 140


def test_hung_source_marked_stale_not_freeze(fake_sysfs):
    class Hung:
        name = "hung"
        def available(self): return True
        def sample(self):
            time.sleep(5)   # longer than the sampler timeout
            return []
        def meta(self): return {}

    p = PowerPipeline(source_id="arc", label="Arc", source=Hung())
    g = SourceGroup(pipelines=[p], stale_after=0.5)
    s = Sampler(g, interval=0.25, source_timeout=0.2)
    s.start()
    time.sleep(0.7)
    cells = g.cells()
    assert cells[0].stale is True            # never produced a value
    assert s.errors.get("arc") == "timeout"  # recorded, others unaffected
    s.stop()


def test_one_slow_source_does_not_block_others(fake_sysfs):
    make_xe_hwmon(fake_sysfs)

    class Slow:
        name = "slow"
        def available(self): return True
        def sample(self):
            time.sleep(1)
            return []
        def meta(self): return {}

    from wattop.sources.rapl import RaplSource
    from wattop.sources.arc import ArcSource

    cpu = PowerPipeline(source_id="cpu", label="CPU", source=RaplSource(root=str(fake_sysfs)),
                        energy_sensor="energy.rapl.package-0", counter_unit="uJ")
    arc = PowerPipeline(source_id="arc", label="Arc", source=ArcSource(root=str(fake_sysfs)),
                        energy_sensor="energy.arc.card", counter_unit="uJ")
    slow = PowerPipeline(source_id="slow", label="Slow", source=Slow())
    g = SourceGroup(pipelines=[cpu, arc, slow], stale_after=3.0)
    s = Sampler(g, interval=0.25, source_timeout=0.3)
    s.start()
    time.sleep(0.6)
    # cpu + arc produced readings and are fresh; slow is stale
    cells = {c.source_id: c for c in g.cells()}
    s.stop()
    assert cells["cpu"].available or cells["arc"].available
    assert cells["slow"].stale


def _group(root):
    from wattop.sources.rapl import RaplSource

    rapl = RaplSource(root=str(root))
    limits = rapl.domain_limits()
    ranges = rapl.domain_max_ranges()
    p = PowerPipeline(
        source_id="cpu:package-0", label="CPU", source=rapl,
        energy_sensor="energy.rapl.package-0", counter_unit="uJ",
        max_range=ranges.get("package-0"), limit_w=limits.get("package-0"),
    )
    return SourceGroup(pipelines=[p])
