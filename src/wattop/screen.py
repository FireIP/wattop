"""Screen composition, independent of Textual.

`compose_screen()` turns sampler state into a list of styled lines; the Textual
app renders those into a Static widget, and tests assert against the plain
text (both rendering profiles, several sizes). Keeping composition out of
Textual keeps the layout testable without a terminal emulator.
"""

from __future__ import annotations

from dataclasses import dataclass

from .render import Profile, bar, sparkline
from .sampler import Sampler

SOURCE_COLORS = ["cyan", "magenta", "green", "yellow", "blue", "red"]

#: per-source palette by SGR depth: basic ANSI names (xterm-16), xterm-256
#: codes, truecolor hex of the same hues. `--colors 16` guarantees emitted
#: SGR contains no 256/truecolor bytes for Linux VT consoles
#: (docs/HOST-VALIDATION.md step 2.3).
SOURCE_PALETTE = {
    "cyan":    ("cyan",    "color(51)",  "#00d7ff"),
    "magenta": ("magenta", "color(201)", "#ff00ff"),
    "green":   ("green",   "color(46)",  "#00ff87"),
    "yellow":  ("yellow",  "color(226)", "#ffd75f"),
    "blue":    ("blue",    "color(33)",  "#5f87ff"),
    "red":     ("red",     "color(196)", "#ff5f5f"),
}
COLOR_DEPTH = {"16": 0, "256": 1, "truecolor": 2}


@dataclass
class ScreenState:
    paused: bool = False
    show_graph: bool = True
    graph_lines_only: bool = False
    show_sensors: bool = True
    show_estimate: bool = False
    price_per_kwh: float = 0.0
    base_offset_w: float = 0.0
    psu_efficiency: float = 1.0


def _fmt(v: float | None, unit: str = "W", w: int = 7, prec: int = 1) -> str:
    if v is None:
        return ("n/a").rjust(w)
    return f"{v:{w}.{prec}f}{unit}"


def compose_screen(
    sampler: Sampler,
    profile: Profile,
    state: ScreenState,
    width: int = 80,
    history_seconds: float = 300.0,
) -> list[str]:
    now = sampler.report()
    interval = now["interval"]
    lines: list[str] = []

    # header: when paused, replace the key-hint block (appending the banner
    # overflowed [:width] at 80 cols and showed only "PA")
    if state.paused:
        header = (f" wattop  interval {interval:.2f}s  "
                  f"PAUSED (sampling continues)  press [p] to resume")
    else:
        header = (f" wattop  interval {interval:.2f}s  "
                  f"[q]uit [p]ause [+/-]int [g]graph [s]sensors [r]eset")
    lines.append(header[:width])
    lines.append(profile.sep * width)

    cells = sampler.group.cells(now["t_mono"])
    total = sampler.group.total(now["t_mono"])

    if state.paused:
        # display frozen: sampler keeps running; UI keeps last cells
        pass

    # table
    label_w = max([len(c.label) for c in cells] + [12]) + 2
    table_w = width - 1
    # row = 1 (lead) + 3*9 (Now/Avg/Max) + 8 (Limit) + 2 (gap) + bar_w
    #       + 1 (overshoot '!') + 5 ("  n/a"); reserve the n/a + marker room.
    # floor 0: at very narrow widths the bar disappears but the markers
    # survive (a positive floor pushed the tail past [:width]).
    bar_w = max(0, width - label_w - 44)
    lines.append(f" {'Source':<{label_w}}{'Now':>9}{'Avg':>9}"
                 f"{'Max':>9}{'Limit':>8}  Bar".rstrip()[:width])
    for c in cells:
        avg = _avg(sampler, c.source_id)
        mx = _mx(sampler, c.source_id)
        # stale/no-reading: show "-" bar, no overshoot marker (Now shows n/a)
        frac = c.fraction if c.available else None
        barstr = bar(frac, bar_w, profile, c.over_limit if c.available else False)
        line = (f" {c.label:<{label_w}}"
                f"{_fmt(c.watts if c.available else None):>9}"
                f"{_fmt(avg):>9}{_fmt(mx):>9}")
        lim = f"{c.limit_w:.0f}" if c.limit_w else "-"
        line += f"{lim:>8}  {barstr}"
        if not c.available:
            line += "  n/a"
        lines.append(line.rstrip()[:width])
    lines.append(profile.sep * min(table_w, width))

    # total
    tw = _fmt(total.watts) if total.watts is not None else "    n/a"
    partial = " (partial)" if total.partial else ""
    tavg = _total_series_avg(sampler)
    # no Max/Limit blank columns (they'd push the " (partial)" marker past
    # the clip at narrow widths); Now/Avg stay column-aligned with the rows
    lines.append((f" {'TOTAL (sensors)':<{label_w}}{tw:>9}{_fmt(tavg):>9}"
                  f"  total{partial}")[:width])

    if state.show_estimate:
        est = None
        if total.watts is not None:
            eff = state.psu_efficiency or 1.0
            est = (total.watts + state.base_offset_w) / eff
        lines.append((f" {'est. wall':<{label_w}}{_fmt(est):>9}"
                      f"   (offset {state.base_offset_w:.0f} W, "
                      f"eff {state.psu_efficiency:.2f})")[:width])

    lines.append(profile.sep * min(table_w, width))

    # energy line
    energy = now["energy_wh"]
    kwh = energy / 1000.0
    cost = ""
    if state.price_per_kwh > 0 and energy:
        cost = f"  cost @ {state.price_per_kwh:.2f}/kWh: {kwh * state.price_per_kwh:.3f}"
    lines.append(f" Energy since start: {kwh:.4f} kWh{cost}"[:width])

    # scopes
    scopes = ", ".join(f"{c.source_id.split(':')[0]}={c.scope}" for c in cells)
    lines.append(f" Scopes: {scopes}"[:width])

    lines.append(profile.sep * min(table_w, width))

    # history
    if state.show_graph:
        lines.append(f" History (last {history_seconds / 60:.0f} min):"
                     f" per-source (g: lines-only)"[:width])
        gh_w = max(8, width - label_w - 8)
        lo_all, hi_all = 0.0, 1.0
        all_vals: list[float] = []
        for p in sampler.group.pipelines:
            vals = p.history.window(now["t_mono"], history_seconds)
            if vals:
                all_vals.extend(v for _, v in vals)
        if all_vals:
            hi_all = max(all_vals)
        for p in sampler.group.pipelines:
            vals = [v for _, v in p.history.window(now["t_mono"], history_seconds)]
            spark = sparkline(vals, gh_w, profile, lo_all, hi_all) if vals else ""
            lines.append(f" {p.label:<{label_w}}{spark}"[:width])
        if not state.graph_lines_only:
            stacked = _stacked_series(sampler, now["t_mono"], history_seconds)
            lines.append(f" {'total':<{label_w}}"
                         f"{sparkline(stacked, gh_w, profile, lo_all, hi_all)}"[:width])
        lines.append(profile.sep * min(table_w, width))

    # sensors panel
    if state.show_sensors:
        lines.append(" Sensors:"[:width])
        lines.extend(_sensors_lines(sampler, width, profile))
        lines.append(profile.sep * min(table_w, width))

    return lines


def _avg(sampler: Sampler, source_id: str) -> float | None:
    for p in sampler.group.pipelines:
        if p.source_id == source_id:
            return p.stats.avg
    return None


def _mx(sampler: Sampler, source_id: str) -> float | None:
    for p in sampler.group.pipelines:
        if p.source_id == source_id:
            return p.stats.max
    return None


def _total_series_avg(sampler: Sampler) -> float | None:
    return sampler.group.total_stats.avg


def _stacked_series(sampler: Sampler, now: float, seconds: float) -> list[float]:
    """Sum of pipeline histories aligned by index (equal cadence)."""
    series = [p.history.window(now, seconds) for p in sampler.group.pipelines]
    series = [s for s in series if s]
    if not series:
        return []
    n = min(len(s) for s in series)
    return [sum(s[-n + i][1] for s in series) for i in range(n)]


def _sensors_lines(sampler: Sampler, width: int, profile: Profile) -> list[str]:
    aux = sampler.aux_snapshot()
    if not aux:
        return ["  (no aux sensors found)"]
    groups: dict[str, list[str]] = {}
    for sid, r in aux.items():
        if r.value is None or sid.endswith(".crit"):
            continue
        chip = r.scope or sid.split(".")[1]
        groups.setdefault(chip, []).append(_fmt_sensor(r))
    out: list[str] = []
    for chip in sorted(groups):
        items = groups[chip]
        line = f"  {chip}: "
        for item in items:
            if len(line) + len(item) + 2 > width:
                out.append(line.rstrip())
                line = "    "
            line += item + "  "
        out.append(line.rstrip()[:width])
    return out[:6]


def _fmt_sensor(r) -> str:
    v = r.value
    if r.kind == "temp":
        return f"{r.sensor_id.split('.')[-1]} {v:.0f}C"
    if r.kind == "fan":
        return f"{r.sensor_id.split('.')[-1]} {v:.0f}rpm"
    if r.kind == "util":
        return f"{r.sensor_id.split('.')[-1]} {v:.0f}%"
    if r.kind == "flag":
        return "throttle" if v else ""
    return f"{v:.1f}{r.unit}"
