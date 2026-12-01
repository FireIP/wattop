"""CSV logging: stale sources write blank, not an aged cached watt."""

import csv

from wattop.export.csv import PowerCsv
from wattop.pipeline import build_group


def test_stale_source_written_blank(fake_sysfs, tmp_path):
    from wattop.sampler import Sampler

    sampler = Sampler(build_group(str(fake_sysfs)))
    sampler.snapshot()
    sampler.group.cells()  # ensure populated

    out = tmp_path / "p.csv"
    log = PowerCsv(out)
    log.write(sampler.group)
    log.close()
    with open(out, newline="") as fh:
        header = next(csv.reader(fh))
    assert any(h.startswith("cpu:") for h in header)

    # age one pipeline past stale_after; its watt column must be blank
    pkg = next(p for p in sampler.group.pipelines
               if p.source_id.startswith("cpu:"))
    pkg.latest_t -= 1000.0
    out2 = tmp_path / "p2.csv"
    log2 = PowerCsv(out2)
    log2.write(sampler.group)
    log2.close()
    with open(out2, newline="") as fh:
        rows = list(csv.reader(fh))
    hdr, data = rows[0], rows[1]
    cpu_col = hdr.index(next(h for h in hdr if h.startswith("cpu:")))
    assert data[cpu_col] == ""     # stale -> blank, not a cached number
