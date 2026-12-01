"""Energy integration from counter deltas and trapezoid watts (PLAN 7.2)."""

from wattop.model import EnergyAccumulator


def test_counter_energy_is_sum_of_deltas():
    acc = EnergyAccumulator()
    acc.add_joules(100)
    acc.add_joules(50)
    assert acc.joules == 150
    assert abs(acc.wh - 150 / 3600) < 1e-9


def test_trapezoid_watts_dt():
    acc = EnergyAccumulator()
    acc.add_watts(100, 1.0)   # 100 J
    acc.add_watts(50, 2.0)    # 100 J
    assert acc.joules == 200


def test_negative_or_zero_ignored():
    acc = EnergyAccumulator()
    acc.add_joules(-5)
    acc.add_watts(100, 0.0)
    acc.add_watts(None, 1.0)
    acc.add_watts(-30, 1.0)   # negative instant watts ignored too
    assert acc.joules == 0


def test_reset_zeroes():
    acc = EnergyAccumulator()
    acc.add_joules(1000)
    acc.reset()
    assert acc.joules == 0


def test_kwh_conversion():
    acc = EnergyAccumulator()
    acc.add_joules(3_600_000)
    assert abs(acc.kwh - 1.0) < 1e-9
    assert abs(acc.wh - 1000.0) < 1e-6


def test_pipeline_counter_energy_matches_deltas(monkeypatch):
    """End-to-end: a counter pipeline integrates exactly the counter deltas."""
    import wattop.pipeline as pl
    from wattop.pipeline import PowerPipeline

    clock = {"t": 0.0}
    monkeypatch.setattr(pl.time, "monotonic", lambda: clock["t"])

    class CtrSource:
        name = "ctr"
        def __init__(self): self.v = 1_000_000  # uJ
        def available(self): return True
        def sample(self): return []
        def meta(self): return {}

    p = PowerPipeline(
        source_id="cpu", label="CPU", source=CtrSource(),
        energy_sensor="energy.rapl.package-0", counter_unit="uJ",
        max_range=262_144_000_000, limit_w=140,
    )
    from wattop.model import Reading

    def feed(uj, t):
        clock["t"] = t
        r = Reading("energy.rapl.package-0", "power", float(uj), "uJ", t, "package")
        p.tick({"energy.rapl.package-0": [r]})

    feed(1_000_000, 0.0)   # baseline, no watts
    feed(2_000_000, 1.0)   # +1 J over 1s = 1 W
    assert p.latest_watts is not None
    assert abs(p.latest_watts - 1.0) < 1e-6
    assert abs(p.energy.joules - 1.0) < 1e-9
    feed(3_000_000, 2.0)
    assert abs(p.energy.joules - 2.0) < 1e-9
