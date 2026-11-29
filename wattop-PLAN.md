# PLAN.md: `wattop`, an nvtop-style TUI for power draw (and a few friends)

Revision 3. Changes from earlier revisions are listed in section 15.

## 1. Goal

Build a terminal UI, in the style of `nvtop`, that shows live power draw for these sources and their sum:

1. CPU package (Intel RAPL)
2. RAM (RAPL `dram` domain)
3. Intel Arc B580 (xe driver)
4. NVIDIA RTX 2070 (NVML)

The UI also shows a **Total (measured sensors)** line, history graphs, min/avg/max/peak values and cumulative energy.

In addition, a separate **Sensors panel** shows common auxiliary readings (temperatures, fans, clocks, utilization, throttle state). These never feed the power total.

Primary target: one specific host (section 2). The tool must work over SSH **and** on the local Linux VT console (no X11, no Wayland, no cloud dependencies). **The implementing agent has no access to that host** (section 2.1).

### Non-goals
- It does not measure real wall power. The total covers the listed sensors only. It excludes PSU loss, fans, disks, motherboard and peripherals.
- It is not a general system monitor. Auxiliary sensors are limited to what is cheap to read (section 6).
- Optional (phase 5): a configurable "base platform offset" and a calibrated "estimated wall" line, and a smart-plug reading as a fifth, ground-truth line.

## 2. Target host (facts to verify, not to hard-code)

| Item | Value |
|---|---|
| Machine | Fujitsu CELSIUS workstation, mainboard D3498-U1 |
| CPU | Intel Core i9-7920X (Skylake-X, single socket) |
| RAM | 32 GB |
| GPU 0 | Intel Arc B580, PCI `0000:19:00.0` (xe driver expected) |
| GPU 1 | NVIDIA RTX 2070, PCI `65:00.0` |
| OS | Ubuntu 26.04 Server, kernel 7.0.x |
| NVIDIA | driver 595-server-open, nvidia-container-toolkit installed |
| Display | the monitor shows only a Linux VT console; remote use is via SSH |

Notes:
- Older spare cards (Quadro P600/P1000) may be installed later. Never hard-code the GPU list. Enumerate NVML devices and let config select or exclude them.
- The PCI addresses above are for matching and for the docs. The code must discover devices, and the probe (section 12, phase 0) must confirm them.
- Expected from the hardware, to be confirmed by the probe: RAPL exposes `package-0` and `dram` (server-derived uncore), and probably no useful `core`/`uncore` subdomains.

## 2.1 Development model (the implementing agent cannot reach the host)

The agent develops and tests on a machine that has no Arc, no RTX 2070 and no RAPL. The user is the hardware bridge.

Rules for the agent:
- Never assume a hardware-dependent fact. If a path, file name or unit is not confirmed by probe output, implement it defensively (try several candidates, record what was tried) and mark it `UNVERIFIED` in code comments and docs until the user confirms it.
- Build and test everything against fakes: fake sysfs trees, mocked NVML, recorded command output. All tests must pass with no hardware and no root.
- Defer hardware-dependent decisions. Implement every Arc backend behind one interface and choose at runtime (or by config); the first real run on the host decides.
- Make the tool self-diagnosing. `wattop --probe` prints what was found and what was tried. `wattop --probe --report out.txt` writes a bundle (probe dump plus the tool's own discovery results) that the user can send back. Hostname, serial numbers, UUIDs and MAC addresses are redacted by default.
- No network access at runtime.
- Never claim that something works on the host. Only the user's validation checklist (`docs/HOST-VALIDATION.md`) establishes that.

Round trips between agent and user:
1. The agent delivers `scripts/probe.sh` first. The user runs it on the workstation and returns `host-probe.txt`.
2. The agent seeds the fixtures from it, writes `docs/arc-b580-power.md` and picks the default Arc backend.
3. The agent delivers a wheel plus the `packaging/` files. The user installs it, runs `wattop --probe --report`, and returns the report.
4. After each phase the user runs the matching part of `docs/HOST-VALIDATION.md` and returns pass/fail with pasted output or a screenshot.

Delivery: the agent builds a pure-Python wheel (`python -m build`). The user installs it with `pipx install ./wattop-*.whl` or `uv tool install ./wattop-*.whl`. The agent never gets sudo on the host. System-level files (tmpfiles rule, units) are applied by the user from the README.

## 3. Language and stack

Decision: **Python (>= 3.11) + Textual + nvidia-ml-py**. Do not pin 3.12; Ubuntu 26.04 ships a newer system Python.

- Install natively with `uv` or `pipx`, from a wheel the agent builds and the user copies to the host. This tool needs raw sysfs, NVML and DRI access; a container adds friction for a TUI. A Dockerfile is optional and only sensible for the Prometheus exporter (phase 4).
- Dependencies: `textual`, `nvidia-ml-py`, `psutil` (CPU utilization and memory only), `tomllib` (stdlib). Keep the list short.
- No Rust port planned. Revisit only if measured overhead is a problem, which is unlikely at 1 Hz.

## 4. Architecture

```
+------------------+   +----------------+   +--------------------+
|  Sampler         |-->|  Ring buffers  |-->|  TUI (Textual)     |
|  (tick scheduler,|   |  per sensor    |   |  power table,      |
|   1 worker/source|   |  + energy      |   |  graphs, sensors   |
+------------------+   |  accumulators  |   +--------------------+
        |              +----------------+            |
   Source plugins                              Exporters (opt.)
   Power:  RaplSource, NvmlSource, ArcSource   - CSV / JSON lines
   Aux:    HwmonScanner, NvmlAux, CpuProcSource - Prometheus /metrics
   Later:  IpmiSource (only if a BMC exists), SmartPlugSource
```

### 4.1 Data model

```python
@dataclass
class Reading:
    sensor_id: str          # e.g. "power.cpu.pkg0", "temp.nvme0.composite"
    kind: Literal["power", "temp", "fan", "volt", "freq", "util", "mem", "flag"]
    value: float | None
    unit: str               # "W", "C", "rpm", "V", "MHz", "%", "B", ""
    t_mono: float           # time.monotonic() at read
    scope: str              # "package", "board", "card", ... shown in UI/docs
    estimated: bool = False

class Source(Protocol):
    name: str
    def available(self) -> bool: ...
    def sample(self) -> list[Reading]: ...   # may return several readings
    def meta(self) -> dict: ...              # device name, path/command used, limits
```

### 4.2 Rules
- Each source runs independently, so one failure or slow call cannot block the others.
- Every reading carries an age. A reading older than 3 sample intervals is **stale**: greyed out in the UI and excluded from the total, which is then marked "partial".
- A missing or failing source shows `n/a`. It is excluded from the total, and the total is marked "partial".
- Default sample interval is 1 s, configurable from 0.25 s to 10 s, with optional per-source overrides (e.g. a slower Arc interval to limit device wake-ups).
- **The sampler never pauses.** The `p` key freezes the display only. Counter baselines must stay valid (see 7.1).
- The total for a tick is the sum of the latest non-stale power readings. Total energy is the sum of the per-source energy accumulators, never a separate integration of the total.

## 5. Power sources

### 5.1 CPU and RAM: RAPL via powercap sysfs
- Path: `/sys/class/powercap/intel-rapl:*/` with `name`, `energy_uj`, `max_energy_range_uj`, `constraint_*_power_limit_uw`.
- Domains: `package-N` (CPU), `dram` (RAM). `core`/`uncore` only if present and only as optional detail.
- Always use powercap sysfs, **never raw MSRs**. The kernel handles energy-unit quirks on server-class parts.
- Multi-socket: sum all `package-*` domains. This host is single-socket, but keep the code general.
- Limits for bars: `constraint_0_power_limit_uw` (long term, PL1) as the nominal limit. Turbo can exceed it (PL2, `constraint_1`), so clamp the bar at 100% and show the overshoot as a marker, not as an error.
- If `dram` is absent, show RAM as `n/a`. Optional static estimate (about 0.3-0.4 W/GB DDR4), labelled "estimated", **off by default**. Expected to be unnecessary on this CPU.

**Permissions.** On current kernels `energy_uj` is root-only (PLATYPUS mitigation).
- v1 approach: members of a `powermon` group get read access via **systemd-tmpfiles** (primary) because sysfs modes reset at every boot:
  ```
  # /etc/tmpfiles.d/wattop-rapl.conf
  z /sys/class/powercap/intel-rapl*/energy_uj 0440 root powermon -
  ```
  Make sure the RAPL module is loaded before tmpfiles runs (e.g. `/etc/modules-load.d/intel-rapl.conf` with `intel_rapl_msr`). **Verify after a reboot.** If the files are root-only again, fall back to a small oneshot systemd unit (`packaging/wattop-perms.service`) that runs after module load and applies the same chmod/chgrp.
- A udev rule is a documented fallback only.
- Later hardening (not v1): a tiny privileged helper that serves values over a Unix socket.
- The agent has no access to the host and no sudo. It ships these files in `packaging/` plus the exact install and rollback commands in the README. The user applies them.

### 5.2 RTX 2070: NVML
- `nvidia-ml-py`. Enumerate all devices; match by UUID or PCI bus ID, never by index.
- Power: use the total-energy counter `nvmlDeviceGetTotalEnergyConsumption` (mJ, supported on Turing) for energy and interval-averaged watts. Fall back to `nvmlDeviceGetPowerUsage` (mW, smoothed) if the counter is unsupported.
- Also read: power limit (`GetPowerManagementLimit`), temperature, fan speed, utilization, memory used, graphics/memory clocks, current throttle reasons (`GetCurrentClocksThrottleReasons`).
- NVML calls run in their own worker with a timeout. A hung call marks the source stale instead of freezing the UI.
- Test fallback: parse `nvidia-smi --query-gpu=power.draw --format=csv,noheader,nounits`.

### 5.3 Arc B580: spike first (riskiest part)
Battlemage uses the **xe** driver. Candidate interfaces, in order of preference. Implement all of them behind one `ArcSource` interface and choose at runtime or by config. Which one works is **confirmed from the user-supplied probe output**, not assumed (section 2.1).

1. **xe hwmon.** Find the hwmon node whose `device` symlink resolves to the Arc's PCI address (`0000:19:00.0`) and whose `name` is `xe`. Do not match by driver name alone. Look for `energy*_input` (µJ) with `energy*_label`, `power*_input` (µW), `power*_max`/`power*_cap` (µW). Prefer energy counters and compute deltas, as with RAPL. Newer kernels may also expose `temp*_input` and `fan*_input`; use them in the Sensors panel if present.
2. **`xpu-smi`** (Intel XPU Manager), if installed. Use its JSON or `dump` output.
3. **`intel_gpu_top -J`**. Support for xe is newer and patchier than for i915; treat it as a last resort and only if the probe shows it works.
4. ~~perf PMU energy events~~: dropped (the i915 events are not expected on xe).

Quick sanity check before the spike: see whether the installed `nvtop` already reports power for the Arc.

Notes:
- Reading hwmon may wake the card from runtime suspend. Offer `--arc-interval` and document the effect.
- The hwmon value may be "card" or "package" power. Its definition can differ from NVML's board power. Show the scope in the UI footer and in `docs/arc-b580-power.md`.

Deliverable: `docs/arc-b580-power.md`, written by the agent from the user's probe output, with the exact path or command that works, kernel and driver versions, scope of the number, and idle vs load figures. If nothing reports power, ship v1 with the Arc as `n/a` and file the gap.

### 5.4 Board-level sensors (spike only)
The user suspects the D3498-U1 board can measure GPU power by itself. Not known. The probe must answer:
- Does the Super-I/O hwmon chip (loaded via `lm-sensors`/`sensors-detect`) expose any `power*` or `curr*` channels, or only `in*` voltages and temperatures? Voltages alone cannot give power.
- Is there a BMC? Check `ipmitool mc info` and `/dev/ipmi0`. Most CELSIUS towers have **no** iRMC, so do not assume phase 5 via IPMI.

## 6. Auxiliary sensors (phase 2b, optional, never part of the total)

Design: one generic **`HwmonScanner`** walks `/sys/class/hwmon/*/` and exposes every `temp*_input`, `fan*_input`, `in*_input`, `curr*_input` and `power*_input` with its `*_label`, grouped by chip name. This covers most items below with almost no per-sensor code.

| Group | Source | Notes |
|---|---|---|
| CPU temperatures | `coretemp` hwmon | package + per core |
| CPU utilization, frequency | `/proc/stat` (psutil), cpufreq | |
| CPU thermal throttling | `/sys/devices/system/cpu/cpu*/thermal_throttle/*_count` | show as flag when the count rises |
| RAM used / available | `/proc/meminfo` (psutil) | |
| DIMM temperatures | `jc42` / `spd5118` hwmon, if present | hidden if absent |
| NVMe temperatures | `nvme` hwmon (`Composite`) | |
| Board / chipset temperatures, fans, voltages | Super-I/O hwmon | voltages shown only when labelled |
| NVIDIA extras | NVML | temp, fan, utilization, VRAM, clocks, throttle reasons (power cap / thermal) |
| Arc extras | xe hwmon | temp, fan if exposed; clocks/VRAM only if cheap |

Rules:
- A missing sensor is hidden, not an error. Stale values are greyed out.
- Per-sensor min/max only. No energy integration.
- Key `s` toggles the panel. Extras are logged to a separate CSV file (`--log-sensors`).
- Colour-only alert marker when a temperature exceeds its hwmon `temp*_crit`/`_max`, or when NVML reports power-cap or thermal throttling. Throttle state is the most useful extra, because it explains power plateaus.
- Anything that needs a new dependency, root, or vendor tooling is out of scope for this phase.

## 7. Correctness rules

### 7.1 Counters (RAPL, NVML energy, xe hwmon energy)
- Watts = delta(energy) / delta(t). Use `time.monotonic()` for delta(t).
- Handle wrap with `max_energy_range_uj`. At ~200 W a 32-bit RAPL counter wraps in a few minutes, so the sampler must never stop (rule in 4.2).
- Discard the first sample (no baseline). Discard a negative delta not explained by wrap, and any delta that implies an implausible power (e.g. > 3x the configured limit), for example after suspend/resume. Count discards and show them in a debug view.
- Never use instantaneous reads where a counter exists.

### 7.2 Energy
- Per-source energy is integrated from **counter deltas** where available. For sources with watts only, integrate watts x dt (trapezoid).
- Total energy = sum of per-source energy. Reset on `r`.

### 7.3 Bars and limits
- Per-source bar scaled to that source's limit (RAPL PL1, NVML power limit, hwmon cap). Clamp at 100%, mark overshoot.

## 8. Sanity and calibration
- Compare sums at idle and under load against an external meter or smart plug, if available.
- Log (sensor sum, wall W) pairs to CSV and fit `wall ~ a * sum + b` for the optional "estimated wall" line.
- Unit tests for counter wrap, delta maths, discard rules and energy integration with synthetic sequences.

## 9. TUI design (nvtop-like)

```
 wattop 0.1   interval 1.0s   [q]uit [p]ause [+/-] interval [g] graph [s] sensors [l] log
 ----------------------------------------------------------------------------
  Source             Now     Avg     Max    Limit   Bar
  CPU  (pkg-0)     42.1 W  38.0 W  96.3 W  140 W   [#####.........]
  RAM  (dram)       6.2 W   6.0 W   9.1 W    -     [#.............]
  GPU0 Arc B580    18.4 W  17.9 W 142.0 W  190 W   [##............]
  GPU1 RTX 2070    14.0 W  13.5 W 175.3 W  175 W   [#.............]
  ----------------------------------------------------------------------------
  TOTAL (sensors)  80.7 W  75.4 W 290.2 W            (partial: no)
  [optional] est. wall (offset +35 W, eff 0.90)   128.5 W
 ----------------------------------------------------------------------------
  History (last 5 min):  CPU / RAM / Arc / RTX / total
  ...
 ----------------------------------------------------------------------------
  Sensors:  CPU 48C  NVMe 38C  RTX 41C 0%  Arc 39C   fan1 820rpm   throttle: none
 ----------------------------------------------------------------------------
  Energy since start: 0.034 kWh    Session cost @ 0.xx EUR/kWh: 0.01 EUR
  Scopes: CPU=package, RAM=dram domain, Arc=<card|package, per probe>, RTX=board
```

Features:
- Colour per source, consistent across table and graph.
- History graph: stacked area plus a total line, with a lines-only mode (`g`).
- Cumulative energy (Wh/kWh) per source and total. Optional price per kWh, in EUR by default.
- Keys: `q` quit, `p` pause display, `+`/`-` interval, `g` graph mode, `s` sensors panel, `r` reset min/max/energy, `e` toggle estimated wall.
- Terminal-size-aware layout that degrades to a compact one-line mode (`--oneline`).

### Rendering profiles (host-critical)
The local screen is a Linux VT console: no truecolor, a 16-colour palette, and a font that often lacks braille glyphs.
- Profiles: `unicode` (braille/block graphs, 256/truecolor) and `ascii` (plain characters, 16 colours).
- Auto-select `ascii` when `TERM=linux`; override with `--charset ascii|unicode` and `--colors 16|256|truecolor`.
- Test both profiles: over SSH from a modern terminal, and on the physical console.

## 10. CLI and config

```
wattop                       # TUI
wattop --probe               # print discovered sources, sensors, paths and scopes, then exit
wattop --probe --report r.txt # same, plus a redacted bundle to send back to the developer
wattop --once --json         # single snapshot
wattop --log power.csv       # CSV logging in parallel with the TUI
wattop --log-sensors aux.csv # auxiliary sensors CSV
wattop --interval 0.5
wattop --charset ascii
wattop --offset 35 --psu-eff 0.9
wattop --exporter :9101      # Prometheus /metrics (phase 4)
```

Config file at `~/.config/wattop/config.toml`:
```toml
interval = 1.0
base_offset_w = 35
psu_efficiency = 0.90
price_per_kwh = 0.35

[sources]
cpu = "auto"
ram = "auto"
arc = "auto"            # or an explicit hwmon path / "xpu-smi"
nvidia = "auto"         # "auto" = all devices; or a list of UUIDs / PCI IDs
nvidia_exclude = []

[intervals]             # optional per-source overrides
arc = 2.0

[sensors]
enabled = true
```

## 11. Project layout

```
wattop/
  pyproject.toml
  README.md
  PLAN.md
  scripts/
    probe.sh                  # phase-0 host probe, writes docs/host-probe.txt
  src/wattop/
    __init__.py
    app.py                    # Textual app, rendering profiles
    model.py                  # Reading, ring buffers, stats, energy accumulators
    sampler.py                # tick scheduler, per-source workers, stale handling
    sources/
      base.py
      rapl.py
      nvml.py                 # power + aux in one device handle
      arc.py                  # xe hwmon / xpu-smi / intel_gpu_top backends
      hwmon.py                # generic HwmonScanner (aux sensors)
      cpu_proc.py             # utilization, freq, memory, throttle counters
      ipmi.py                 # later, only if a BMC exists
      plug.py                 # later
    export/
      csv.py
      prometheus.py
  tests/
    test_counter_wrap.py
    test_discard_rules.py
    test_energy_integration.py
    test_partial_total.py
    test_hwmon_discovery.py
    fixtures/                 # fake sysfs trees: synthetic first, then the real (redacted) probe dump
  packaging/
    wattop-rapl.conf          # systemd-tmpfiles rule (primary)
    wattop-perms.service      # oneshot fallback
    99-wattop-rapl.rules      # udev fallback
    wattop-exporter.service   # optional
  docs/
    host-probe.txt            # raw probe output from the target host
    arc-b580-power.md
    HOST-VALIDATION.md        # step-by-step checklist the user runs on the workstation
```

## 12. Milestones

Each phase ends with its acceptance criterion met. Criteria that mention the host are confirmed by the user through `docs/HOST-VALIDATION.md`, not by the agent. Phases 1 and 2 may start against fakes while phase 0 waits for the user's probe output; Arc-specific work is finalized when that output arrives.

| Phase | Scope | Done when |
|---|---|---|
| 0. Probe and spikes (0.5-1 day plus one user round trip) | Agent writes `scripts/probe.sh` and a `docs/HOST-VALIDATION.md` skeleton. **User** runs the probe on the workstation and returns the output. Agent analyses it, answers the open questions in section 14 and decides the Arc backend. | `docs/host-probe.txt` (from the user) and `docs/arc-b580-power.md` exist with commands that worked; the user has verified the RAPL permission approach after a reboot |
| 1. Data layer (1-2 days) | `Source` interface, RAPL + NVML + Arc sources, sampler with stale handling, ring buffers, energy accumulators, unit tests on fake sysfs | All tests pass without hardware; the user confirms on the host that `wattop --once --json` prints all power values and the total, and that `wattop --probe --report` produces a usable report |
| 2. TUI v1 (1-2 days) | Table, bars, total row, keybindings, partial-total handling, `ascii` and `unicode` profiles | Automated TUI tests pass in both rendering profiles; the user confirms it looks and behaves like nvtop at 1 s refresh, on SSH and on the physical console |
| 2b. Aux sensors (0.5-1 day) | `HwmonScanner`, NVML extras, CPU/mem extras, Sensors panel, throttle markers | Panel shows only sensors that exist; no sensor error crashes or blocks the UI |
| 3. Graphs and energy (1 day) | Stacked history, per-source Wh counters, CSV logging | 1-hour run shows stable values and a correct kWh figure |
| 4. Export (0.5-1 day) | Prometheus `/metrics`, Grafana dashboard JSON | Values visible in Grafana |
| 5. Ground truth (optional) | Smart-plug source (Tasmota/Shelly/HA REST); IPMI only if the probe found a BMC; calibration fit | Estimated-wall line is within an agreed error of the meter |
| 6. Packaging | `pipx`/`uv` install, tmpfiles rule, README | Fresh Ubuntu install works from the README |

### Phase 0: `scripts/probe.sh` contents
The script only reads. It writes everything into one text file and prints each command it runs. It must run without root and without network. Items that need root are skipped by default and run only with `--sudo`; the output says which were skipped. Missing tools (nvtop, xpu-smi, intel_gpu_top, ipmitool, lm-sensors) are noted, not treated as errors. Hostname, serials, UUIDs and MAC addresses are redacted unless `--no-redact` is given. The user runs it on the workstation and returns the file.
```bash
uname -a; cat /etc/os-release
lscpu | head -30
lspci -nnk | grep -A3 -E 'VGA|3D|Display'
ls -l /sys/class/drm/card*/device/driver
for h in /sys/class/hwmon/hwmon*; do
  echo "== $h: $(cat $h/name) -> $(readlink -f $h/device)"
  ls $h
  for f in $h/{temp,fan,in,curr,power,energy}*_{input,label,max,cap,crit}; do
    [ -r "$f" ] && echo "$f = $(cat $f 2>/dev/null)"
  done
done
for d in /sys/class/powercap/intel-rapl*; do
  echo "== $d: $(cat $d/name)"; ls -l $d/energy_uj $d/constraint_*_power_limit_uw 2>&1
done
nvidia-smi -q -d POWER,TEMPERATURE,CLOCK,PERFORMANCE 2>&1 | head -120
nvtop -s 2>&1 | head -40          # if installed
intel_gpu_top -J -s 1000 -n 3 2>&1 | head -50           # if installed; may need --sudo
xpu-smi discovery 2>&1 | head -40                       # if installed
ipmitool mc info 2>&1 | head; ls /dev/ipmi* 2>&1
sensors 2>&1 | head -60            # if lm-sensors installed
```
The (redacted) output becomes the seed for the fake-sysfs test fixtures. Until it arrives, fixtures are hand-written from documented powercap/hwmon conventions and marked synthetic.

## 13. Risks and mitigations

| Risk | Mitigation |
|---|---|
| Arc B580 exposes no power sensor on the installed kernel/driver | Phase-0 spike; fall back to `xpu-smi`; ship with `n/a` and a clear message |
| RAPL needs root; tmpfiles rule not applied at boot | tmpfiles + module-load ordering, verify after reboot, oneshot unit fallback; document the security trade-off |
| No DRAM domain on this CPU | Show `n/a`, or an optional labelled estimate (off by default) |
| Sensors measure different things (package vs board power) | Label each source's scope in the UI and docs; never present the total as wall power |
| Counter baseline lost (pause, suspend, long stall) | Sampler never pauses; discard first/negative/implausible deltas; count discards |
| Sampling-interval jitter skews watts | Monotonic timestamps and energy-counter deltas |
| NVML calls block in a low-power state | Own worker with timeout; mark the source stale |
| Idle GPU wake-ups from polling (especially the Arc) | Sensible default intervals; per-source intervals |
| Garbled graphs on the Linux VT console | `ascii` profile, auto-selected for `TERM=linux`, tested on the physical console |
| Hard-coded device lists break when cards are added or removed | Enumerate and match by UUID / PCI address |
| Aux-sensor scope creep | Section 6 rules: cheap, optional, hidden when absent, never in the total |
| Agent cannot test on the host | Fakes and fault injection in CI; defensive multi-candidate discovery; `--probe --report`; user-run validation checklist; hardware facts marked `UNVERIFIED` until confirmed |
| Probe output ambiguous or incomplete | Probe is read-only and repeatable; `--probe` shows what was tried; the user can rerun with `--sudo` or `--no-redact` |

## 14. Testing strategy

### Agent side (no hardware, no root, runs in CI)
- Unit: counter wrap, discard rules, delta/time maths, energy integration, partial-total and stale logic.
- Fake-sysfs fixtures, first hand-written from documented powercap/hwmon conventions, later replaced or extended by the real probe dump. Test hwmon discovery against several layouts (xe-like, coretemp, nvme, Super-I/O with and without labels), so that a surprise on the real host degrades to `n/a`, not a crash.
- Mock NVML stub, including failure modes: unsupported energy counter, timeout, device disappears.
- Fault injection: unreadable file (EACCES), file vanishes, counter wrap, huge delta, hung source. Assert that the UI shows `n/a` or stale and that the total is marked "partial".
- TUI tests with Textual's `run_test()` / pilot (optionally snapshot tests) for both rendering profiles at several sizes, including 80x24.
- CI matrix: Python 3.11 up to the newest available.

### User side (on the workstation), documented in `docs/HOST-VALIDATION.md`
- Idle, CPU stress (`stress-ng`), RTX load (a CUDA job visible in `nvidia-smi`), Arc load (an OpenCL/oneAPI or Vulkan workload), combined load. Compare with an external meter if available.
- One-hour run with several display pauses; check the kWh total.
- Rendering check over SSH and on the physical console.
- Reboot test for the tmpfiles permissions.
- Each item gives the exact command, what to look for, and what to send back.

### Open questions (answered by the user-run probe in phase 0)
1. Which hwmon files does the xe driver expose for the B580 on this kernel (`energy*_input`, `power*_*`, temps, fan), and what do they measure?
2. Does the RAPL `dram` domain exist, and does the tmpfiles rule survive a reboot?
3. Does the D3498-U1 Super-I/O hwmon expose any `power*`/`curr*` channels, or only voltages and temperatures?
4. Is there a BMC at all (`ipmitool mc info`)?
5. Does `nvtop` or `xpu-smi` already report the Arc's power here?

Resolved decisions: Python dependency is acceptable (native install via `uv`/`pipx`); v1 stays a pure TUI plus `--log`. A long-lived service is only considered if daily kWh accounting is wanted later, and then as a separate sampler process feeding the exporter.

## 15. Changes from revision 1
- Added the host facts table and made discovery by PCI address/UUID mandatory.
- Added the auxiliary sensors design (section 6) and phase 2b.
- Added Linux VT console rendering profiles.
- Sampler never pauses; added discard rules for first, negative and implausible deltas.
- NVML now uses the energy counter; all NVIDIA devices are enumerated.
- Arc: xe hwmon is the primary path; `intel_gpu_top` demoted; perf PMU dropped; match hwmon by PCI address; per-source interval to limit wake-ups.
- RAPL permissions: systemd-tmpfiles as primary, with module-load ordering and a oneshot fallback; udev demoted.
- Stale handling generalized from NVML to all sources.
- Phase 0 is now a concrete `probe.sh` whose output seeds the test fixtures; `--probe` CLI mode added.
- iRMC/IPMI is no longer assumed; most CELSIUS towers lack a BMC. Smart plug is the realistic ground truth.
- Python version no longer pinned to 3.12; native install; Rust re-evaluation dropped.
- Added a board-level (Super-I/O) power channel question to the spike.

### Changes in revision 3
- Added section 2.1: the implementing agent cannot reach the host, so development runs against fakes and the user acts as the hardware bridge.
- Phase 0 is now a user-in-the-loop round trip; host-related acceptance criteria are confirmed by the user.
- Added `wattop --probe --report` (redacted), `docs/HOST-VALIDATION.md`, wheel-based delivery, and a rule to mark unconfirmed hardware facts `UNVERIFIED`.
- `probe.sh` runs without root by default (`--sudo` opt-in) and redacts identifiers.
- Testing split into agent-side (fakes, fault injection, TUI tests, CI matrix) and user-side validation.
- Added two risks: agent cannot test on the host; ambiguous probe output.
