"""Redaction hostile fixtures: the report must be safe to publish (PLAN 2.1)."""

from wattop.redact import redact

HOSTILE = """\
hostname: fujitsu-workstation-7
nodename : fujitsu-workstation-7
$ hostname
fujitsu-workstation-7
Product Name: CELSIUS H770
Serial Number: 12345ABC
Board Serial Number: J9K0L12345
Chassis Serial: CH5678
serial = ABCD1234
Machine ID: 28c8a3f5b2d14e6f9a0b1c2d3e4f5a6b
/etc/machine-id: 0123456789abcdef0123456789abcdef
UUID: GPU-5d238c8f-1a2b-3c4d-5e6f-778899aabbcc
MIG-GPU-5d238c8f-1a2b-3c4d-5e6f-778899aabbcc/1/0
ether 00:11:22:33:44:55 brd ff:ff:ff:ff:ff:ff
nvme_Samsung_SSD_970_EVO_S4EVNX0R812345 -> /dev/nvme0n1
nvme-eui.0025385501b1a22f
WWID: 600a0751102e1234567890abcdef1234
"""

MUST_KEEP = """\
0000:19:00.0
/sys/class/powercap/intel-rapl:0/energy_uj
262143999999
/sys/class/hwmon/hwmon3/nvme3/temp1_input
constraint_0_power_limit_uw = 140000000
energy1_input = 12345678
"""

HOST = "fujitsu-workstation-7"


def test_hostile_text_is_fully_redacted():
    out = redact(HOSTILE, hostname=HOST)
    for secret in (
        "fujitsu-workstation-7",
        "CELSIUS H770",
        "12345ABC",
        "J9K0L12345",
        "CH5678",
        "ABCD1234",
        "28c8a3f5b2d14e6f9a0b1c2d3e4f5a6b",
        "0123456789abcdef0123456789abcdef",
        "GPU-5d238c8f-1a2b-3c4d-5e6f-778899aabbcc",
        "5d238c8f",
        "00:11:22:33:44:55",
        "S4EVNX0R812345",
        "0025385501b1a22f",
        "600a0751102e1234567890abcdef1234",
    ):
        assert secret not in out, f"leaked: {secret}"
    assert "[REDACTED" in out


def test_developer_useful_data_survives():
    out = redact(MUST_KEEP, hostname=HOST)
    for needed in ("0000:19:00.0", "intel-rapl:0", "262143999999",
                   "hwmon3", "140000000", "12345678", "nvme3"):
        assert needed in out, f"over-redacted: {needed}"


def test_mac_and_host_case_variants():
    """Regression: dash/dot MAC forms and case-variant hostnames must not
    survive (they leaked with the original colon-only / case-sensitive rules)."""
    out = redact(
        "link 00-11-22-33-44-55\n"
        "bios aabb.ccdd.eeff\n"
        "MIG-GPU-5d238c8f-1a2b-3c4d-5e6f-778899aabbcc\n",
        hostname=HOST,
    )
    for secret in ("00-11-22-33-44-55", "aabb.ccdd.eeff", "5d238c8f"):
        assert secret not in out, f"leaked: {secret}"
    # hostname is case-insensitive: mixed-case occurrences are swept too
    out = redact("Host Fujitsu-Workstation-7 up", hostname=HOST)
    assert "Fujitsu-Workstation-7" not in out
    # but the colon-pair form must still match, and PCI addrs must survive
    assert "00:11:22:33:44:55" not in redact("ether 00:11:22:33:44:55")
    assert "0000:19:00.0" in redact("0000:19:00.0", hostname=HOST)


def test_bare_hostname_sweep():
    out = redact("topology: fujitsu-workstation-7 is mine", hostname=HOST)
    assert "fujitsu-workstation-7" not in out
    # without hostname, bare token cannot be detected (documented limitation)
    assert HOST in redact(f"topology: {HOST} is mine")


def test_report_bundle_round_trip(fake_sysfs, tmp_path, capsys):
    """Full --probe --report: bundle has no hostname in any field."""
    import json
    import socket

    from wattop.cli import main

    report = tmp_path / "r.txt"
    assert main(["--sysroot", str(fake_sysfs), "--probe",
                 "--report", str(report)]) == 0
    capsys.readouterr()
    text = report.read_text()
    host = socket.gethostname()
    if len(host) > 1 and host not in ("localhost",):
        assert host not in text
    assert json.loads(text)  # still valid JSON
