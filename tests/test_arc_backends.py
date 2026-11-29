"""Arc gpu-top backend: energy must take the counter path, not instant W
(regression: cumulative mJ counter trapezoid-integrated -> quadratic Wh)."""

import wattop.pipeline as pl
from wattop.model import Reading
from wattop.pipeline import PowerPipeline
from wattop.sources import arc as arc_mod
from wattop.sources.arc import ArcSource


def test_gpu_top_energy_emits_counter_not_watts(monkeypatch):
    monkeypatch.setattr(arc_mod, "_run_json",
                        lambda cmd, timeout: {"gpu": {"energy": 5_000_000}})
    src = ArcSource(backend="gpu-top")
    rs = src.sample()
    assert len(rs) == 1
    assert rs[0].sensor_id == "energy.arc.card"
    assert rs[0].unit == "mJ"
    assert not any(r.sensor_id == "power.arc.card" for r in rs)


def test_gpu_top_power_only_emits_instant(monkeypatch):
    monkeypatch.setattr(arc_mod, "_run_json",
                        lambda cmd, timeout: {"gpu": {"power": 18.4}})
    rs = ArcSource(backend="gpu-top").sample()
    assert rs[0].sensor_id == "power.arc.card" and rs[0].unit == "W"


def test_gpu_top_energy_accumulates_linearly(monkeypatch):
    """Counter path: energy grows with the counter delta, NOT with the
    counter magnitude (trapezoid of a mJ counter would explode)."""
    clock = {"t": 0.0}
    monkeypatch.setattr(pl.time, "monotonic", lambda: clock["t"])

    class Src:
        name = "s"
        def available(self): return True
        def sample(self): return []
        def meta(self): return {}

    p = PowerPipeline(source_id="arc", label="Arc", source=Src(),
                      energy_sensor="energy.arc.card", counter_unit="mJ")
    for t, mj in ((0.0, 5_000_000), (1.0, 15_000_000), (2.0, 25_000_000)):
        clock["t"] = t
        p.tick({"energy.arc.card": [
            Reading("energy.arc.card", "power", float(mj), "mJ", t, "card")]})
    # 10_000_000 mJ = 10_000 J per second -> 10 kW, 20 kJ total. Counter path
    # scales the delta by mJ->J; the pre-fix trapezoid path integrated the
    # raw ~25,000,000 "watts" and exploded energy_wh quadratically.
    assert p.latest_watts == 10_000.0
    assert abs(p.energy.joules - 20_000.0) < 1e-6
