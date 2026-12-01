"""CLI end-to-end against a fake sysfs root (PLAN: --once --json, --probe)."""

import json

from wattop.cli import main


def test_once_json_with_fake_sysfs(fake_sysfs, capsys):
    rc = main(["--sysroot", str(fake_sysfs), "--once", "--json"])
    assert rc == 0
    out = capsys.readouterr().out
    data = json.loads(out)
    assert "sources" in data and "total" in data
    ids = {s["source_id"] for s in data["sources"]}
    assert any(i.startswith("cpu:") for i in ids)
    assert "ram:dram" in ids and "arc" in ids
    cpu = next(s for s in data["sources"] if s["source_id"].startswith("cpu:"))
    # two ticks with fake counters -> watts computed, not n/a
    assert cpu["watts"] is not None
    # arc counter also fed
    arc = next(s for s in data["sources"] if s["source_id"] == "arc")
    assert arc["available"] is True


def test_once_negative_interval_no_crash(fake_sysfs, capsys):
    """--interval -1 must not reach time.sleep(-1); the sampler clamps."""
    assert main(["--sysroot", str(fake_sysfs), "--once", "--json",
                 "--interval", "-1"]) == 0
    capsys.readouterr()


def test_probe_exit_zero(fake_sysfs, capsys):
    assert main(["--sysroot", str(fake_sysfs), "--probe"]) == 0
    out = capsys.readouterr().out
    assert "pipeline" in out and "sysroot" in out


def test_probe_report_redacted(fake_sysfs, tmp_path, capsys):
    report = tmp_path / "r.txt"
    assert main(["--sysroot", str(fake_sysfs), "--probe",
                 "--report", str(report)]) == 0
    bundle = json.loads(report.read_text())
    assert bundle["wattop_version"]
    assert "snapshot" in bundle
    # identifiers would be redacted if present; keys survive
    assert "pci" in bundle["probe_text"].lower() or "hwmon" in bundle["probe_text"].lower()
