"""Prometheus exporter (PLAN phase 4): stdlib-only HTTP /metrics.

No runtime dependency beyond stdlib; run with --exporter :9101. Metric names:
  wattop_watts{source=...}        current interval-averaged power
  wattop_energy_wh{source=...}    per-source cumulative energy
  wattop_total_watts              sum over available sources
  wattop_total_partial 0|1        1 when the total excludes a source
  wattop_aux{sensor=...,unit=..}  auxiliary readings
"""

from __future__ import annotations

import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from ..pipeline import SourceGroup


def _label(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


class _Handler(BaseHTTPRequestHandler):
    group: SourceGroup = None  # type: ignore[assignment]
    aux_snapshot = staticmethod(lambda: {})

    def do_GET(self):  # noqa: N802
        if self.path.split("?")[0] not in ("/metrics", "/"):
            self.send_error(404)
            return
        body = self._render()
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _render(self) -> str:
        now = time.monotonic()
        lines = [
            "# HELP wattop_watts interval-averaged power draw",
            "# TYPE wattop_watts gauge",
        ]
        cells = self.group.cells(now)
        total = self.group.total(now)
        for c in cells:
            # only available (fresh) cells: a stale cached watt would keep
            # the gauge alive while the total already dropped that source
            if c.available and c.watts is not None:
                lines.append(f'wattop_watts{{source="{_label(c.source_id)}"}} {c.watts:.3f}')
        lines += [
            "# HELP wattop_energy_wh cumulative energy",
            "# TYPE wattop_energy_wh counter",
        ]
        for c in cells:
            lines.append(f'wattop_energy_wh{{source="{_label(c.source_id)}"}} {c.energy_wh:.5f}')
        lines += ["# TYPE wattop_total_watts gauge"]
        if total.watts is not None:
            lines.append(f"wattop_total_watts {total.watts:.3f}")
        lines.append(f"wattop_total_partial {1 if total.partial else 0}")
        lines += ["# TYPE wattop_aux gauge"]
        for sid, r in self.aux_snapshot().items():
            if r.value is None or r.kind == "power":
                continue
            lines.append(f'wattop_aux{{sensor="{_label(sid)}",unit="{_label(r.unit)}"}} {r.value:.3f}')
        return "\n".join(lines) + "\n"

    def log_message(self, *args):  # silence
        pass


def serve(
    group: SourceGroup,
    aux_snapshot,  # callable -> dict; MUST be a locked copy (Sampler.aux_snapshot)
    spec: str,
    block: bool = True,
) -> tuple[ThreadingHTTPServer, threading.Thread]:
    """spec like ':9101' or '127.0.0.1:9101'."""
    host, _, port = spec.rpartition(":")
    # ':PORT' binds loopback: power telemetry must not be exposed on every
    # interface without an explicit host in the spec (e.g. '0.0.0.0:9101')
    httpd = ThreadingHTTPServer(
        (host or "127.0.0.1", int(port)), _Handler)
    _Handler.group = group
    _Handler.aux_snapshot = aux_snapshot
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    if block:
        try:
            t.join()
        except KeyboardInterrupt:
            httpd.shutdown()
    return httpd, t
