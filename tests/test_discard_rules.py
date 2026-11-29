"""Discard rules: first, negative, implausible (PLAN 7.1)."""

from wattop.model import CounterDelta


def test_negative_delta_without_wrap_keeps_new_baseline():
    d = CounterDelta(max_range=None, limit_w=200)
    d.update(500, t=0.0)
    assert d.update(300, t=1.0) is None
    # baseline is now 300 @ t=1; a normal rise works
    iv = d.update(400, t=2.0)
    assert iv is not None and iv.joules == 100


def test_implausible_delta_discarded_then_recovers():
    # limit 100 W, implausible factor 3 -> anything > 300 W interval discarded
    d = CounterDelta(max_range=None, limit_w=100, implausible_factor=3.0)
    d.update(0, t=0.0)
    assert d.update(100_000, t=1.0) is None   # 100kW: implausible (suspend)
    assert d.discards == 1
    iv = d.update(100_050, t=2.0)             # 50 W over 1s: fine
    assert iv is not None and abs(iv.watts - 50.0) < 1e-9


def test_plausible_overshoot_under_factor_kept():
    d = CounterDelta(max_range=None, limit_w=100, implausible_factor=3.0)
    d.update(0, t=0.0)
    iv = d.update(250, t=1.0)                 # 250 W (2.5x) < 3x -> kept
    assert iv is not None and abs(iv.watts - 250.0) < 1e-9


def test_no_limit_means_no_plausibility_check():
    d = CounterDelta(max_range=None, limit_w=None)
    d.update(0, t=0.0)
    iv = d.update(1_000_000, t=1.0)
    assert iv is not None and iv.watts == 1_000_000


def test_live_discovered_limit_triggers_discard(monkeypatch):
    """A limit discovered via limit_sensor (not baked at construction) must
    activate the plausibility discard on later ticks (regression: the delta
    used to keep the constructor's None limit forever)."""
    import wattop.pipeline as pl
    from wattop.model import Reading
    from wattop.pipeline import PowerPipeline

    clock = {"t": 0.0}
    monkeypatch.setattr(pl.time, "monotonic", lambda: clock["t"])

    class Src:
        name = "s"
        def available(self): return True
        def sample(self): return []
        def meta(self): return {}

    p = PowerPipeline(source_id="gpu", label="GPU", source=Src(),
                      energy_sensor="energy.x", limit_sensor="limit.x",
                      counter_unit="J")   # no static limit_w
    r = lambda v, kind, t: Reading(kind + ".x", "power", v, "J" if kind == "energy" else "W", t, "b")  # noqa: E731

    # t=0: baseline + limit reading -> limit_w = 100
    clock["t"] = 0.0
    p.tick({"energy.x": [r(1000, "energy", 0.0)],
            "limit.x": [Reading("limit.x", "power", 100.0, "W", 0.0, "b")]})
    assert p.limit_w == 100.0 and p.delta.limit_w == 100.0
    # t=1: normal 50 W delta
    clock["t"] = 1.0
    p.tick({"energy.x": [r(1050, "energy", 1.0)]})
    assert p.latest_watts == 50.0
    # t=2: 40 kW jump (> 3x100 W) -> must be DISCARDED now that the live
    # limit is known; pre-fix it sailed through unchecked
    clock["t"] = 2.0
    p.tick({"energy.x": [r(41_050, "energy", 2.0)]})
    assert p.delta.discards == 1
    assert p.latest_watts == 50.0  # implausible interval ignored
