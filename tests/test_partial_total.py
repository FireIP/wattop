"""Stale handling and partial-total logic (PLAN 4.2)."""

from wattop.model import PowerCell, aggregate_powers
from wattop.pipeline import PowerPipeline, SourceGroup


def _cell(sid, watts, stale=False):
    return PowerCell(source_id=sid, label=sid, watts=watts, t_mono=0.0,
                     stale=stale)


def test_all_available_not_partial():
    r = aggregate_powers([_cell("a", 10.0), _cell("b", 5.0)])
    assert r.watts == 15.0 and not r.partial


def test_missing_source_makes_partial_and_excluded():
    r = aggregate_powers([_cell("a", 10.0), _cell("b", None), _cell("c", 1.0)])
    assert r.watts == 11.0
    assert r.partial
    assert "b" in r.excluded and "b" not in r.contributing


def test_stale_excluded_from_total():
    r = aggregate_powers([_cell("a", 10.0), _cell("b", 5.0, stale=True)])
    assert r.watts == 10.0 and r.partial


def test_all_missing_total_is_none():
    r = aggregate_powers([_cell("a", None), _cell("b", None, stale=True)])
    assert r.watts is None
    assert r.excluded == ["a", "b"]  # nothing contributed -> excluded


def test_empty_group_total_none():
    assert aggregate_powers([]).watts is None


def test_group_cells_mark_stale_by_age():
    class Src:
        name = "s"
        def available(self): return True
        def sample(self): return []
        def meta(self): return {}
    p = PowerPipeline(source_id="cpu", label="CPU", source=Src(),
                      latest_watts=42.0, latest_t=1000.0)
    g = SourceGroup(pipelines=[p], stale_after=3.0)
    # now only 1s later -> fresh
    assert g.cells(now=1001.0)[0].stale is False
    # 10s later -> stale
    assert g.cells(now=1010.0)[0].stale is True


def test_no_readings_keeps_previous_latest_t():
    """A skipped tick must not falsely age the source (sampler never pauses)."""
    class Src:
        name = "s"
        def available(self): return True
        def sample(self): return []
        def meta(self): return {}
    p = PowerPipeline(source_id="cpu", label="CPU", source=Src())
    from wattop.model import Reading
    r = Reading("power.x", "power", 10.0, "W", 0.0, "pkg")
    p.tick({"power.x": [r]})
    t1 = p.latest_t
    p.tick({})  # nothing this tick
    assert p.latest_t == t1  # not overwritten
