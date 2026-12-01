"""Textual app (PLAN 9): renders compose_screen() lines into a Static widget.

Layout is done in screen.py (testable without a terminal); this module only
owns the widget, the refresh timer, keybindings and CSV logging. `p` freezes
the *display*; the sampler never pauses.
"""

from __future__ import annotations

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.widgets import Static

from .render import Profile, pick_profile
from .screen import (COLOR_DEPTH, SOURCE_COLORS, SOURCE_PALETTE, ScreenState,
                     compose_screen)


class WattopApp(App[None]):
    CSS = """
    Screen { height: 1fr; }
    #display { height: 1fr; }
    """
    BINDINGS = [
        Binding("q", "quit", "Quit"),
        Binding("p", "pause", "Pause display"),
        Binding("plus", "faster", "Faster interval"),
        Binding("minus", "slower", "Slower interval"),
        Binding("g", "graph", "Graph mode"),
        Binding("s", "sensors", "Sensors panel"),
        Binding("r", "reset", "Reset min/max/energy"),
        Binding("e", "estimate", "Estimated wall"),
    ]

    def __init__(self, sampler, cfg, log_path=None, sensor_log_path=None,
                 oneline: bool = False, estimate_wall: bool = False) -> None:
        super().__init__()
        self.sampler = sampler
        self.cfg = cfg
        self.profile: Profile = pick_profile(cfg.charset, cfg.colors)
        self.state = ScreenState(
            show_estimate=estimate_wall,
            price_per_kwh=cfg.price_per_kwh,
            base_offset_w=cfg.base_offset_w,
            psu_efficiency=cfg.psu_efficiency,
        )
        self.oneline = oneline
        self._frozen_lines: list[str] | None = None
        self._timer = None
        self._refresh_interval = 1.0
        self._log = None
        self._sensor_log = None
        self._log_path = log_path
        self._sensor_log_path = sensor_log_path

    def compose(self) -> ComposeResult:
        yield Static("", id="display")

    def on_mount(self) -> None:
        if self._log_path:
            from .export.csv import PowerCsv

            self._log = PowerCsv(self._log_path)
        if self._sensor_log_path:
            from .export.csv import SensorCsv

            self._sensor_log = SensorCsv(self._sensor_log_path)
        self.sampler.start()
        self._restart_timer()
        self._refresh()

    def _restart_timer(self) -> None:
        if self._timer is not None:
            self._timer.stop()
        self._refresh_interval = max(self.sampler.interval, 0.25)
        self._timer = self.set_interval(self._refresh_interval, self._refresh)

    # -- refresh -------------------------------------------------------------
    def _refresh(self) -> None:
        try:
            width = self.size.width or 80
            if self._log:
                self._log.write(self.sampler.group)
            if self._sensor_log:
                self._sensor_log.write_readings(self.sampler.aux_snapshot())
            if self.state.paused and self._frozen_lines is not None:
                lines = self._frozen_lines
            else:
                lines = compose_screen(
                    self.sampler, self.profile, self.state, width=width,
                )
                if self.oneline:
                    lines = self._compact_one_line()
                if self.state.paused:
                    # freeze the FINAL lines: freezing pre-compaction lines
                    # let --oneline keep re-reading live totals behind the
                    # PAUSED banner
                    self._frozen_lines = lines
            self.query_one("#display", Static).update(self._display_text(lines))
        except Exception as exc:  # noqa: BLE001 - TUI must not crash the app
            self.query_one("#display", Static).update(
                Text(f"wattop render error: {exc}"))

    def _display_text(self, lines: list[str]) -> Text:
        """Colour source rows per source (PLAN 9: consistent across table
        and graph). Emitted SGR depth follows --colors: `16` uses basic ANSI
        names only (safe on the Linux VT console), `256` xterm-256 codes,
        `truecolor` hex."""
        depth = COLOR_DEPTH.get(self.profile.colors, 0)
        palette = [SOURCE_PALETTE[c][depth] for c in SOURCE_COLORS]
        styles = {p.label: palette[i % len(palette)]
                  for i, p in enumerate(self.sampler.group.pipelines)}
        text = Text()
        last = len(lines) - 1
        for i, line in enumerate(lines):
            body = line[1:] if line.startswith(" ") else line
            style = None
            best = -1
            for label, col in styles.items():   # longest label wins:
                if len(label) > best and body.startswith(label):
                    style, best = col, len(label)
            text.append(line, style=style)
            if i < last:
                text.append("\n")
        return text

    def _compact_one_line(self) -> list[str]:
        """--oneline: total + one sparkline, minimal."""
        total = self.sampler.group.total()
        tw = f"{total.watts:.0f} W" if total.watts is not None else "n/a"
        partial = " (partial)" if total.partial else ""
        return [f"wattop {tw}{partial}"]

    # -- actions -------------------------------------------------------------
    def action_pause(self) -> None:
        self.state.paused = not self.state.paused
        if not self.state.paused:
            self._frozen_lines = None

    def action_faster(self) -> None:
        self.cfg.interval = max(0.25, self.sampler.interval - 0.25)
        self.sampler.interval = self.cfg.interval
        self._restart_timer()
        self._refresh()

    def action_slower(self) -> None:
        self.cfg.interval = min(10.0, self.sampler.interval + 0.25)
        self.sampler.interval = self.cfg.interval
        self._restart_timer()
        self._refresh()

    def action_graph(self) -> None:
        if self.state.show_graph:
            self.state.graph_lines_only = not self.state.graph_lines_only
        else:
            self.state.show_graph = True
            self.state.graph_lines_only = False

    def action_sensors(self) -> None:
        self.state.show_sensors = not self.state.show_sensors

    def action_estimate(self) -> None:
        self.state.show_estimate = not self.state.show_estimate

    def action_reset(self) -> None:
        self.sampler.group.reset_stats()

    def on_unmount(self) -> None:
        self.sampler.stop()
        if self._log:
            self._log.close()
        if self._sensor_log:
            self._sensor_log.close()


if __name__ == "__main__":  # pragma: no cover
    from .cli import main

    raise SystemExit(main())
