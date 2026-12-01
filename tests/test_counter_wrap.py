"""Counter wrap + delta math (PLAN 7.1 / 8 unit tests)."""

from wattop.model import CounterDelta


def test_first_sample_has_no_baseline():
    d = CounterDelta(max_range=1000)
    assert d.update(100, t=0.0) is None
    assert d.discards == 0  # first sample is not a discard


def test_linear_delta_watts_and_joules():
    d = CounterDelta(max_range=1000, limit_w=200)
    assert d.update(100, t=0.0) is None
    iv = d.update(300, t=2.0)
    assert iv is not None
    assert iv.joules == 200
    assert abs(iv.watts - 100.0) < 1e-9


def test_wrap_adds_max_range():
    d = CounterDelta(max_range=1000, limit_w=1000)
    d.update(900, t=0.0)
    iv = d.update(100, t=1.0)   # wrapped: 100 + 1000 - 900 = 200
    assert iv is not None
    assert iv.joules == 200


def test_wrap_without_max_range_is_discarded():
    d = CounterDelta(max_range=None)
    d.update(900, t=0.0)
    assert d.update(100, t=1.0) is None
    assert d.discards == 1


def test_repeated_wraps_accumulate_correctly():
    # counter at 1000 max; energy grows 400/s; sample every 1s
    d = CounterDelta(max_range=1000, limit_w=1000)
    d.update(0, t=0.0)
    total = 0.0
    energy = 0
    for i in range(1, 6):
        energy = (energy + 400) % 1000
        iv = d.update(energy, t=float(i))
        assert iv is not None
        total += iv.joules
    assert total == 2000  # 5 * 400 across wraps


def test_midrange_reset_discarded_without_limit():
    """DRAM pipeline: max_range set, limit_w=None. A counter reset (module
    reload / resume) must re-baseline, not fabricate max_range/dt watts."""
    d = CounterDelta(max_range=2_147_483_647 * 1e-6)  # joules, 0xFFFFFFFF uJ
    assert d.update(1500.0, t=0.0) is None
    assert d.update(0.0, t=1.0) is None       # reset at ~70% of range
    assert d.discards == 1


def test_wrap_near_top_accepted_without_limit():
    """The same source with a genuine wrap (previous reading near the top)
    still accumulates."""
    d = CounterDelta(max_range=1000.0)        # no limit_w
    d.update(995.0, t=0.0)
    iv = d.update(3.0, t=1.0)                 # wrapped: 3 + 1000 - 995 = 8
    assert iv is not None and iv.joules == 8


def test_drop_beyond_max_range_discarded():
    d = CounterDelta(max_range=1000, limit_w=140)
    d.update(1200, t=0.0)                     # above reported range
    assert d.update(100, t=1.0) is None       # drop > max_range
    assert d.discards == 1


def test_zero_dt_discarded():
    d = CounterDelta(max_range=1000)
    d.update(100, t=5.0)
    assert d.update(200, t=5.0) is None
    assert d.discards == 1
