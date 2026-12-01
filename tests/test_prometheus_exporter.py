"""Prometheus exporter end-to-end: /metrics over a real socket.

Pins the serve(group, aux_snapshot-callable, spec) API: the handler must
iterate Sampler.aux_snapshot() (locked copy), not the live dict.
"""

import urllib.request

from wattop.export.prometheus import serve
from wattop.pipeline import build_group
from wattop.sampler import Sampler


def test_stale_source_gauge_omitted(fake_sysfs):
    """wattop_watts must not keep reporting a stale cached watt as current
    while the total already dropped that source."""
    sampler = Sampler(build_group(str(fake_sysfs)))
    sampler.snapshot()
    pkg = next(p for p in sampler.group.pipelines
               if p.source_id.startswith("cpu:"))
    pkg.latest_t -= 1000.0            # age past stale_after
    body = _scrape(sampler)
    assert f'wattop_watts{{source="{pkg.source_id}"}}' not in body
    assert "wattop_total_watts" in body


def _scrape(sampler) -> str:
    import urllib.request

    httpd, _ = serve(sampler.group, sampler.aux_snapshot,
                     "127.0.0.1:0", block=False)
    port = httpd.server_address[1]
    try:
        return urllib.request.urlopen(
            f"http://127.0.0.1:{port}/metrics", timeout=5).read().decode()
    finally:
        httpd.shutdown()


def test_metrics_endpoint_serves_and_iterates_aux_snapshot(fake_sysfs):
    sampler = Sampler(build_group(str(fake_sysfs)))
    sampler.snapshot()              # populate cells + aux_latest
    httpd, _ = serve(sampler.group, sampler.aux_snapshot,
                     "127.0.0.1:0", block=False)   # port 0 -> ephemeral
    port = httpd.server_address[1]
    try:
        body = urllib.request.urlopen(
            f"http://127.0.0.1:{port}/metrics", timeout=5
        ).read().decode()
    finally:
        httpd.shutdown()
    # exposition format parses at Grafana/Prometheus level:
    assert "wattop_total_partial" in body
    assert "# TYPE wattop_watts gauge" in body
    assert "# TYPE wattop_energy_wh counter" in body
    # aux section exercised through the snapshot callable (fake_sysfs has
    # coretemp/nvme/superio readings; a broken cutover would 500 here)
    assert "wattop_aux{" in body
