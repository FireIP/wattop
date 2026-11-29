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


def test_zero_dt_discarded():
    d = CounterDelta(max_range=1000)
    d.update(100, t=5.0)
    assert d.update(200, t=5.0) is None
    assert d.discards == 1
