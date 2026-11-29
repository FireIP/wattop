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
