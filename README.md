# wattop

An [nvtop](https://github.com/genodelabs/nvtop)-style terminal UI for **power
draw** — and a few friends. Live power for CPU package and RAM (Intel RAPL),
an Intel Arc GPU (xe driver), and NVIDIA GPUs (NVML), plus their sum, history
graphs, min/avg/max, and cumulative energy. A separate **Sensors** panel shows
cheap auxiliary readings (temps, fans, clocks, utilization, throttle state)
that never feed the power total.

> **Not wall power.** The total covers the listed sensors only. It excludes
> PSU loss, fans, disks, motherboard and peripherals. An optional calibrated
> "estimated wall" line can be shown on top.

## Requirements

- Python ≥ 3.11
- Linux. `pyproject.toml` pins `textual`, `nvidia-ml-py`, `psutil` (stdlib
  `tomllib` for config). No network access at runtime.
- RAPL `energy_uj` is root-only on current kernels — grant read access to a
  `powermon` group (see below). NVIDIA needs no extra setup if NVML works.
- The Intel Arc backend depends on your kernel/driver; which interface works
  is host-specific. Run `wattop --probe` to see what was found and tried.

## Install (from the wheel the developer builds)

```bash
pipx install ./wattop-*.whl      # or: uv tool install ./wattop-*.whl
wattop --probe                    # confirm discovered sources before the TUI
wattop                            # TUI
```

From a checkout for development:

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
pytest                            # all tests run without hardware or root
```

## RAPL permissions (CPU + RAM power)

`energy_uj` is root-only (PLATYPUS mitigation). Give a `powermon` group read
access with **systemd-tmpfiles** (primary — sysfs modes reset each boot), so a
non-root `wattop` can read it:

```bash
sudo groupadd -f powermon
sudo usermod -aG powermon "$USER"
sudo cp packaging/wattop-rapl.conf /etc/tmpfiles.d/wattop-rapl.conf
sudo cp packaging/modules-load.d-intel-rapl.conf /etc/modules-load.d/intel-rapl.conf
sudo systemd-tmpfiles --create /etc/tmpfiles.d/wattop-rapl.conf
# log out/in for the group, then:
cat /sys/class/powercap/intel-rapl:0/energy_uj   # must be readable
```

**Verify after a reboot.** If `energy_uj` is root-only again, use the oneshot
fallback that applies the same chmod/chgrp after module load:

```bash
sudo cp packaging/wattop-perms.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now wattop-perms.service
```

A udev rule (`packaging/99-wattop-rapl.rules`) is a documented last-resort
fallback only.

**Rollback:**

```bash
sudo rm -f /etc/tmpfiles.d/wattop-rapl.conf /etc/modules-load.d/intel-rapl.conf
sudo systemctl disable --now wattop-perms.service 2>/dev/null || true
sudo rm -f /etc/systemd/system/wattop-perms.service
sudo rm -f /etc/udev/rules.d/99-wattop-rapl.rules
sudo udevadm control --reload && sudo udevadm trigger --subsystem-match=powercap 2>/dev/null || true
sudo gpasswd -d "$USER" powermon
```

> Security note: group-readable `energy_uj` leaks coarse activity timing to
> members of `powermon`. Keep that group minimal.

## Usage

```
wattop                          # TUI
wattop --probe                  # discovered sources, paths, scopes, then exit
wattop --probe --report r.txt   # same + a redacted bundle to send back
wattop --once --json            # single snapshot as JSON
wattop --log power.csv          # CSV logging alongside the TUI
wattop --log-sensors aux.csv    # auxiliary sensors CSV
wattop --interval 0.5           # 0.25 .. 10 s
wattop --arc-interval 2.0       # slower Arc sampling (limits card wake-ups)
wattop --charset ascii          # auto-selected for TERM=linux (VT console)
wattop --oneline                # compact one-line mode
wattop --offset 35 --psu-eff 0.9 --estimate-wall   # optional estimated wall
wattop --exporter :9101         # Prometheus /metrics
```

Keys: `q` quit · `p` pause display (sampling continues) · `+`/`-` interval ·
`g` graph mode · `s` sensors · `r` reset min/max/energy · `e` estimated wall.

### Config — `~/.config/wattop/config.toml`

```toml
interval = 1.0
base_offset_w = 35
psu_efficiency = 0.90
price_per_kwh = 0.35

[sources]
cpu = "auto"
ram = "auto"
arc = "auto"            # or an explicit hwmon path / "xpu-smi"
nvidia = "auto"         # "auto" = all; or a comma list of UUIDs / PCI IDs
nvidia_exclude = []

[intervals]             # optional per-source overrides
arc = 2.0

[sensors]
enabled = true
```

## Rendering profiles

The physical screen may be a Linux VT console (no truecolor, 16 colours, no
braille glyphs). `wattop` auto-selects the `ascii` profile when `TERM=linux`;
override with `--charset ascii|unicode` and `--colors 16|256|truecolor`.

## Prometheus exporter

```bash
wattop --exporter :9101
```

Exposes `wattop_watts{source}`, `wattop_energy_wh{source}`,
`wattop_total_watts`, `wattop_total_partial`, `wattop_aux{sensor,unit}`.
`--exporter :PORT` binds **loopback** only; for remote scraping pass the
interface explicitly, e.g. `--exporter 0.0.0.0:9101`.
Import `grafana/dashboard.json` for a ready dashboard. Optional user unit:
`packaging/wattop-exporter.service` (enable linger for a headless box).

## Testing without hardware

The whole suite runs with no GPU, no RAPL and no root: sources read sysfs
under a fake root (`WATTOP_SYSROOT`, or `--sysroot`), NVML is injected, and
Arc/xpu-smi/intel_gpu_top are exercised via recorded fixtures.

## Host validation

See `docs/HOST-VALIDATION.md` for the exact on-host checklists (idle / CPU
stress / RTX / Arc / combined load, 1-hour kWh, reboot permission test, and
the ascii/unicode rendering check on SSH and the physical console).
`docs/arc-b580-power.md` records what actually works for the Arc, filled in
from probe output.

## License

See `LICENSE`.
