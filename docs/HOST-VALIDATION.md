# HOST-VALIDATION.md — user-run checklist for the target workstation

You are the hardware bridge (PLAN §2.1): the developer cannot reach this
host. Only passing this checklist establishes that anything works.

How to use this file:

- Work through the section for the current phase, top to bottom.
- Each item gives: the exact command, what to expect, what to send back.
- "Send back" means: paste the command output into your reply, or attach
  the file if the item produces one. Screenshots are fine for the TUI.
- If an item fails, still send back the failing output and stop that
  section; later items may depend on it.

Placeholders to fill in on the host are written `<LIKE THIS>`.

---

## Phase 0 — probe

| # | Command | Expected | Send back |
|---|---|---|---|
| 0.1 | `scripts/probe.sh` | exits 0, prints the output path, creates `docs/host-probe.txt` (redacted) | the whole `docs/host-probe.txt` |
| 0.2 | `scripts/probe.sh --sudo -o /tmp/probe-sudo.txt` (only if 0.1 reported SKIPPED/UNREADABLE items) | root-gated items (powercap values, `intel_gpu_top`) now filled | `/tmp/probe-sudo.txt` |
| 0.3 | `grep -c REDACTED docs/host-probe.txt` | a number > 0 (proves redaction ran); the file contains no real hostname/serial/UUID/MAC | confirmation only |

Questions 0.1's output must answer (developer reads these from the dump,
no extra work for you): xe hwmon files on the B580 (open Q1), RAPL `dram`
domain (Q2), Super-I/O `power*`/`curr*` channels (Q3), BMC presence (Q4),
Arc power in `nvtop`/`xpu-smi` (Q5).

## Phase 1 — install and data layer

| # | Command | Expected | Send back |
|---|---|---|---|
| 1.1 | `pipx install ./wattop-*.whl` (or `uv tool install ./wattop-*.whl`) | installs without errors | full output if it fails |
| 1.2 | Install the permission files: `sudo cp packaging/wattop-rapl.conf /etc/tmpfiles.d/ && sudo cp packaging/modules-load.d-intel-rapl.conf /etc/modules-load.d/intel-rapl.conf && sudo groupadd -f powermon && sudo usermod -aG powermon $USER && sudo systemd-tmpfiles --create /etc/tmpfiles.d/wattop-rapl.conf` | no errors; `getent group powermon` shows your user (after re-login) | any error text |
| 1.3 | `ls -l /sys/class/powercap/intel-rapl*/energy_uj` | mode `0440`, group `powermon`, for both `intel-rapl:N` and `intel-rapl:N:package-0`/`:dram` nesting | the `ls -l` output |
| 1.4 | **Reboot, then** `cat /sys/class/powercap/intel-rapl:0/energy_uj` (as your normal user) | prints a number — tmpfiles rule survived the reboot. If it prints permission denied: enable the fallback (`sudo cp packaging/wattop-perms.service /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl enable --now wattop-perms.service`), reboot again, retest | pass/fail + `ls -l` output after reboot |
| 1.5 | `wattop --probe` | lists CPU pkg / dram / Arc / RTX sources with the paths used; missing ones show what was tried | full output |
| 1.6 | `wattop --probe --report /tmp/w.report.txt` | writes a redacted bundle | `/tmp/w.report.txt` |
| 1.7 | `wattop --once --json` | one JSON snapshot; all four power values present (Arc may be `null` if the phase-0 decision was `n/a`), total present | full output |

## Phase 2 — TUI

| # | Command | Expected | Send back |
|---|---|---|---|
| 2.1 | `wattop` (over SSH, modern terminal) | nvtop-like table updating at 1 s; bars, total row; keys `p` `+` `-` `g` `s` `r` work | screenshot |
| 2.2 | On the **physical VT console** (monitor attached, no X): `wattop --charset ascii` | readable, no garbage/box characters where the font lacks glyphs; auto-selection: also try plain `wattop` with `TERM=linux` | photo or screenshot (`showconsolefont` not needed) |
| 2.3 | `wattop --charset ascii --colors 16` (SSH) | no ANSI truecolor garbage in a 16-colour terminal | screenshot |

## Phase 2b — aux sensors

| # | Command | Expected | Send back |
|---|---|---|---|
| 2b.1 | `wattop`, press `s` | Sensors panel shows only sensors that exist (CPU temp, NVMe, board, NVIDIA/Arc extras); absent ones hidden, no `n/a` spam | screenshot |
| 2b.2 | `wattop --log-sensors /tmp/aux.csv` for 2 min, then `head -5 /tmp/aux.csv` | CSV with one column per aux sensor; no crash | first 5 lines |

## Phase 3 — graphs, energy, load comparison

Load scenarios — record `wattop --once --json` (or a screenshot of the
TOTAL line) for each, and compare against your external meter / smart
plug if you have one. `stress-ng` from apt; CUDA job = anything showing in
`nvidia-smi`; Arc load = an OpenCL/oneAPI/Vulkan workload; run each for
≥ 2 min and note the reading at the end of the plateau.

| # | Scenario | Expected | Send back |
|---|---|---|---|
| 3.1 | Idle (display off input, no load) | sensible idle sum (order: tens of W) | wattop value + meter value (if any) |
| 3.2 | CPU stress: `stress-ng --cpu $(nproc) --timeout 180` | CPU row rises toward its limit, overshoot marker if PL2 | same pair |
| 3.3 | RTX load (CUDA job visible in `nvidia-smi`) | RTX row tracks `nvidia-smi` power.draw within a few W | wattop value + `nvidia-smi --query-gpu=power.draw --format=csv` |
| 3.4 | Arc load (OpenCL/Vulkan) | Arc row rises (or stays `n/a` only if the phase-0 decision said so) | wattop value |
| 3.5 | Combined (CPU + RTX + Arc together) | total ≈ sum of rows; total marked `partial: no` unless a source is stale | wattop value + meter value |
| 3.6 | **1-hour run**: `wattop --interval 1 --log /tmp/hour.csv` for 1 h, pausing the display (`p`) several times | final kWh total ≈ your meter energy for the hour (± the excluded platform power); log has ~3600 rows; no crash | `/tmp/hour.csv`, final screenshot, meter kWh |

## Phase 4 — exporter

| # | Command | Expected | Send back |
|---|---|---|---|
| 4.1 | `systemctl --user enable --now wattop-exporter.service` then `curl -s localhost:9101/metrics | head -30` | Prometheus metrics for each sensor + total; no root needed | first 30 lines |

## Phase 5 — calibration (optional)

| # | Command | Expected | Send back |
|---|---|---|---|
| 5.1 | Log (sensor sum, wall W) pairs under the 3.1–3.5 scenarios (meter CSV) | fit `wall ~ a*sum + b`; `wattop --offset <b> --psu-eff <a>` puts the est. wall line within the agreed error of the meter | fit coefficients + residuals |

---

### Notes

- Never commit `docs/host-probe.txt`, `*.report.txt`, or meter CSVs — they
  are gitignored, keep it that way (public repo).
- `probe.sh` is read-only and repeatable; rerun it after any kernel or
  driver update and send the new file.
- If anything in the TUI shows `n/a` or a greyed (stale) reading where you
  expected a value, that is a finding: send the screenshot and the output
  of `wattop --probe` together.
