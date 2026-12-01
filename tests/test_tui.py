"""TUI tests: compose_screen in ascii + unicode at 80x24, plus a Textual
pilot test for keybindings and refresh (PLAN 9 / 14)."""

import time

import pytest

from wattop.config import Config
from wattop.model import Reading
from wattop.pipeline import PowerPipeline, SourceGroup
from wattop.render import bar, pick_profile, sparkline
from wattop.sampler import Sampler
from wattop.screen import ScreenState, compose_screen


def _populated_sampler(monkeypatch):
    """A sampler with fake clock advanced across two ticks so watts exist."""
    clock = {"t": 100.0}
    import wattop.pipeline as pl
    monkeypatch.setattr(pl.time, "monotonic", lambda: clock["t"])
    pipelines = [
        PowerPipeline(source_id="cpu:package-0", label="CPU (pkg-0)",
                      source=_Static(), energy_sensor="energy.rapl.package-0",
                      counter_unit="uJ", max_range=262_144_000_000, limit_w=140),
        PowerPipeline(source_id="ram:dram", label="RAM (dram)",
                      source=_Static(), energy_sensor="energy.rapl.dram",
                      counter_unit="uJ", max_range=262_144_000_000),
        PowerPipeline(source_id="arc", label="GPU0 Arc",
                      source=_Static(), energy_sensor="energy.arc.card",
                      counter_unit="uJ", limit_w=190),
    ]
    g = SourceGroup(pipelines=pipelines)
    s = Sampler(g)

    def feed(uj, t):
        clock["t"] = t
        now = clock["t"]
        grouped = {
            "cpu:package-0": {"energy.rapl.package-0": [
                Reading("energy.rapl.package-0", "power", uj[0], "uJ", now, "package")]},
            "ram:dram": {"energy.rapl.dram": [
                Reading("energy.rapl.dram", "power", uj[1], "uJ", now, "dram")]},
            "arc": {"energy.arc.card": [
                Reading("energy.arc.card", "power", uj[2], "uJ", now, "card")]},
        }
        g.tick(grouped)

    feed((1_000_000, 100_000, 200_000), 100.0)   # baseline
    feed((42_000_000, 6_200_000, 18_000_000), 101.0)  # ~41W/6.1W/17.8W
    return s


class _Static:
    name = "static"
    def available(self): return True
    def sample(self): return []
    def meta(self): return {}


def test_ascii_profile_widths(monkeypatch):
    s = _populated_sampler(monkeypatch)
    prof = pick_profile("ascii", "16")
    for width in (60, 80, 120):
        lines = compose_screen(s, prof, ScreenState(), width=width)
        text = "\n".join(lines)
        assert "CPU (pkg-0)" in text
        assert "TOTAL" in text
        assert "42" in text or "41" in text        # cpu watts appear
        assert "#" in text                          # ascii bar uses hashes
        assert "[q]uit" in text                     # key hints present
        assert len(lines) >= 12
        assert all(len(row) <= width for row in lines)


def test_unicode_profile_widths(monkeypatch):
    s = _populated_sampler(monkeypatch)
    prof = pick_profile("unicode", "256")
    for width in (60, 80, 120):
        lines = compose_screen(s, prof, ScreenState(), width=width)
        text = "\n".join(lines)
        assert "CPU (pkg-0)" in text
        assert "TOTAL" in text
        assert "\u2588" in text or "\u2591" in text  # unicode shade chars
        assert all(len(row) <= width for row in lines)


def test_missing_source_partial(monkeypatch):
    """A pipeline with no readings -> n/a + total marked partial."""
    clock = {"t": 10.0}
    import wattop.pipeline as pl
    monkeypatch.setattr(pl.time, "monotonic", lambda: clock["t"])
    g = SourceGroup(pipelines=[
        PowerPipeline(source_id="cpu", label="CPU", source=_Static(),
                      energy_sensor="energy.rapl.package-0"),
        PowerPipeline(source_id="arc", label="Arc", source=_Static(),
                      energy_sensor="energy.arc.card"),  # never fed -> n/a
    ])
    s = Sampler(g)
    g.tick({"cpu": {"energy.rapl.package-0": [
        Reading("energy.rapl.package-0", "power", 1e6, "uJ", 10.0, "p")]}})
    clock["t"] = 11.0
    g.tick({"cpu": {"energy.rapl.package-0": [
        Reading("energy.rapl.package-0", "power", 2e6, "uJ", 11.0, "p")]}})
    lines = compose_screen(s, pick_profile("ascii"), ScreenState(), width=80)
    text = "\n".join(lines)
    assert "n/a" in text
    assert "partial" in text


def _partial_sampler(monkeypatch):
    """CPU producing watts; Arc never fed -> total.partial always true."""
    clock = {"t": 10.0}
    import wattop.pipeline as pl
    monkeypatch.setattr(pl.time, "monotonic", lambda: clock["t"])
    g = SourceGroup(pipelines=[
        PowerPipeline(source_id="cpu", label="CPU", source=_Static(),
                      energy_sensor="energy.rapl.package-0",
                      counter_unit="uJ", max_range=1e12, limit_w=140),
        PowerPipeline(source_id="arc", label="Arc", source=_Static(),
                      energy_sensor="energy.arc.card"),
    ])
    s = Sampler(g)
    g.tick({"cpu": {"energy.rapl.package-0": [
        Reading("energy.rapl.package-0", "power", 1e6, "uJ", 10.0, "p")]}})
    clock["t"] = 11.0
    g.tick({"cpu": {"energy.rapl.package-0": [
        Reading("energy.rapl.package-0", "power", 2e6, "uJ", 11.0, "p")]}})
    return s


def test_partial_total_fits_narrow_width(monkeypatch):
    """Regression: the TOTAL (partial) row lacked [:width]; with the default
    arc=n/a wiring any <=60-col terminal wrapped the row and broke alignment."""
    s = _partial_sampler(monkeypatch)
    prof = pick_profile("ascii")
    for width in (50, 60, 80):
        lines = compose_screen(s, prof, ScreenState(), width=width)
        assert all(len(row) <= width for row in lines), (width, lines)
        total = [r for r in lines if "TOTAL" in r][0]
        assert "partial" in total, total   # marker not clipped either


def test_paused_header_visible_at_80(monkeypatch):
    """Regression: PAUSED was appended after 76 header chars and [:width]
    left 'PA' at 80 cols."""
    s = _populated_sampler(monkeypatch)
    lines = compose_screen(s, pick_profile("ascii"), ScreenState(paused=True),
                           width=80)
    assert "PAUSED" in lines[0]


def test_stale_source_bar_is_empty(monkeypatch):
    """Regression: a stale cell showed a filled bar + overshoot marker while
    Now read n/a."""
    s = _partial_sampler(monkeypatch)
    stale_cpu = next(p for p in s.group.pipelines if p.source_id == "cpu")
    stale_cpu.latest_watts = 199.0    # over the 140 W limit -> would show "!"
    stale_cpu.latest_t = -1e9         # ancient timestamp -> stale
    lines = compose_screen(s, pick_profile("ascii"), ScreenState(), width=80)
    cpu_line = [r for r in lines if "CPU" in r][0]
    assert "n/a" in cpu_line
    assert "####" not in cpu_line     # no filled bar while Now is n/a
    assert "!" not in cpu_line        # no overshoot marker either


def test_display_text_palette_depth(monkeypatch):
    """--colors picks the SGR depth (regression: the axis was dead code):
    16 -> basic ANSI names, 256 -> color() codes, truecolor -> hex."""
    from wattop.app import WattopApp

    s = _populated_sampler(monkeypatch)
    for colors, expect in (("16", "cyan"), ("256", "color(51)"),
                           ("truecolor", "#00d7ff")):
        app = WattopApp(sampler=s, cfg=Config(charset="ascii", colors=colors))
        text = app._display_text([" CPU (pkg-0)    41.0W", " ----"])
        styles = {span.style for span in text.spans}
        assert expect in styles, (colors, styles)


def test_bar_rendering_clamps_overshoot():
    prof = pick_profile("ascii")
    b = bar(2.0, 10, prof)          # 200% of limit
    assert b.count("#") == 10       # clamped to full
    assert b.endswith("!")          # overshoot marker


def test_sparkline_width_and_bounds():
    prof = pick_profile("ascii")
    s = sparkline([1, 2, 3, 2, 1], 20, prof)
    assert len(s) == 20
    assert sparkline([], 20, prof) == ""
    flat = sparkline([5, 5, 5], 8, prof)
    assert len(flat) == 8            # constant series still renders


@pytest.mark.asyncio
@pytest.mark.parametrize("charset,colors", [("ascii", "16"), ("unicode", "256")])
@pytest.mark.parametrize("size", [(80, 24), (120, 30)])
async def test_textual_pilot_renders_and_keys(charset, colors, size):
    """Real Textual pilot: mounts, renders table, responds to p/s/r keys.

    Runs in both rendering profiles (ascii/16 and unicode/256) at 80x24 and
    120x30. Uses the real clock (a frozen time.monotonic would freeze asyncio).
    """
    from textual.widgets import Static

    from wattop.app import WattopApp

    pipelines = [
        PowerPipeline(source_id="cpu:package-0", label="CPU (pkg-0)",
                      source=_Static(), energy_sensor="energy.rapl.package-0",
                      counter_unit="uJ", max_range=262_144_000_000, limit_w=140),
    ]
    g = SourceGroup(pipelines=pipelines)
    s = Sampler(g)
    now = time.monotonic()
    g.tick({"cpu:package-0": {"energy.rapl.package-0": [
        Reading("energy.rapl.package-0", "power", 1_000_000, "uJ", now, "p")]}})
    time.sleep(0.6)
    g.tick({"cpu:package-0": {"energy.rapl.package-0": [
        Reading("energy.rapl.package-0", "power", 42_000_000, "uJ",
               time.monotonic(), "p")]}})

    app = WattopApp(sampler=s, cfg=Config(charset=charset, colors=colors))
    async with app.run_test(size=size) as pilot:
        await pilot.pause()
        await pilot.pause()
        # the table actually rendered into the display widget
        rendered = str(app.query_one("#display", Static).render())
        assert "CPU (pkg-0)" in rendered
        assert "TOTAL" in rendered
        # markup must not eat the key-hint brackets (Textual style tags)
        assert "[q]uit" in rendered and "[p]ause" in rendered
        # profile-specific bar glyphs present in the render
        if charset == "ascii":
            assert "#" in rendered
        else:
            assert "\u2588" in rendered or "\u2591" in rendered
        # pause key freezes display state
        await pilot.press("p")
        assert app.state.paused is True
        await pilot.press("p")
        assert app.state.paused is False
        # sensors toggle
        await pilot.press("s")
        assert app.state.show_sensors is False
        # graph toggle
        await pilot.press("g")
        assert app.state.graph_lines_only is True
        # reset zeroes the min/max/avg stats the table shows
        await pilot.press("r")
        await pilot.pause()
        assert s.group.pipelines[0].stats.count == 0
        # +/- retimes the refresh timer (regression: it kept old cadence)
        await pilot.press("plus")
        await pilot.pause()
        assert app.sampler.interval == 0.75
        assert app._refresh_interval == 0.75
        # source lines are colourised per source (PLAN 9 palette)
        spans = app.query_one("#display", Static).render().spans
        assert spans, "no per-source styling applied"
    # after exit, sampler stopped
    assert not s._thread.is_alive()


@pytest.mark.asyncio
async def test_pause_freezes_oneline_output():
    """Regression: --oneline re-read live totals behind the PAUSED banner,
    so the display kept updating while state.paused was True."""
    import time as _t

    from textual.widgets import Static

    from wattop.app import WattopApp

    class S:
        name = "s"
        def available(self): return True
        def sample(self): return []
        def meta(self): return {}

    g = SourceGroup(pipelines=[PowerPipeline(
        source_id="cpu", label="CPU", source=S(),
        energy_sensor="e", counter_unit="uJ", max_range=1e12, limit_w=140)])
    s = Sampler(g)
    app = WattopApp(sampler=s, cfg=Config(), oneline=True)
    async with app.run_test(size=(80, 24)) as pilot:
        now = _t.monotonic()
        g.tick({"cpu": {"e": [Reading("e", "power", 1e6, "uJ", now, "p")]}})
        await pilot.pause()
        await pilot.press("p")           # freeze first (latches on next refresh)
        app._refresh()
        content = str(app.query_one("#display", Static).render())
        # plausible live change: +1 J over ~1 s = 1 W (small deltas survive
        # the plausibility rule; a huge one would be discarded and prove
        # nothing). on_mount already started the sampler.
        _t.sleep(1.05)
        g.tick({"cpu": {"e": [Reading("e", "power", 2e6, "uJ",
                                      _t.monotonic(), "p")]}})
        app._refresh()
        assert str(app.query_one("#display", Static).render()) == content
        # resume: the display must actually move now -> proves the fixture
        # changed the total and the freeze was real, not a static render
        await pilot.press("p")
        app._refresh()
        moved = str(app.query_one("#display", Static).render())
        assert moved != content and "1 W" in moved
