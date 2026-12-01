# Arc B580 power — how (and whether) to read it on this host

> **Status: SKELETON — every hardware fact below is `UNVERIFIED`.**
> This document gets filled in by the developer from the user's
> `docs/host-probe.txt` (phase 0, PLAN §12 round trip 2). Do not treat
> any path, version, or figure below as confirmed until it is rewritten
> with probe evidence. Placeholders use `<UNVERIFIED: ...>`.

## Host facts (from probe, pending)

| Item | Value | Source |
|---|---|---|
| Kernel | `<UNVERIFIED: uname -r from probe>` | probe §system |
| OS | `<UNVERIFIED: /etc/os-release>` | probe §system |
| Xe driver version | `<UNVERIFIED>` | probe §pci-gpus (`lspci -nnk`) + drm driver symlink |
| GPU PCI address | `0000:19:00.0` (expected; confirm) | PLAN §2, probe §pci-gpus |
| Bound driver | `<UNVERIFIED: xe or i915 or vfio>` | probe `ls -l /sys/class/drm/card*/device/driver` |

## Chosen backend

Decision (PLAN §5.3, one of: xe hwmon / xpu-smi / intel_gpu_top / n-a):

- **Backend: `UNVERIFIED`** — chosen from probe sections §hwmon, §xpu-smi,
  §intel_gpu_top once the output arrives.
- Does `nvtop` already report Arc power here? `UNVERIFIED` (probe §nvtop)
- Does `xpu-smi` report power? `UNVERIFIED` (probe §xpu-smi)

## Backend 1: xe hwmon (primary candidate)

hwmon node (matched by `device` symlink resolving to the Arc PCI address
AND `name == xe`, never by driver name alone):

- Path: `<UNVERIFIED: /sys/class/hwmon/hwmonN>` (probe §hwmon)
- `cat name` = `<UNVERIFIED: expect "xe">`

Exposed files (probe §hwmon walk):

| File | Raw value at idle | Raw value at load | Unit | UNVERIFIED |
|---|---|---|---|---|
| `energy1_input` | `<UNVERIFIED>` | `<UNVERIFIED>` | µJ | Y |
| `energy1_label` | `<UNVERIFIED: e.g. "energy1">` | — | — | Y |
| `power1_input` | `<UNVERIFIED>` | `<UNVERIFIED>` | µW | Y |
| `power1_max` / `power1_cap` | `<UNVERIFIED>` | `<UNVERIFIED>` | µW | Y |
| `temp1_input` | `<UNVERIFIED>` | `<UNVERIFIED>` | m°C | Y |
| `fan1_input` | `<UNVERIFIED: present?>` | — | rpm | Y |

Notes:
- `<UNVERIFIED: which energy/power indices exist; is there more than one
  power channel (e.g. card vs package)?>`
- If no `energy*_input` exists, watts come from `power*_input` directly
  (smoothed) — record that here. `<UNVERIFIED>`

## Scope of the number

The hwmon reading may be **card** (board) power or **package** power; the
definition can differ from NVML's board power (PLAN §5.3). This must be
stated in the UI footer and here.

- Measured scope: `<UNVERIFIED: card | package | unknown>`
- Evidence: `<UNVERIFIED: idle delta under a known workload vs nvidia-smi
  comparison, label of the sensor, Intel driver notes>`

## Idle / load figures (fill from a validation round)

| State | Arc reading | Cross-check |
|---|---|---|
| Idle | `<UNVERIFIED: X W>` | `<UNVERIFIED: nvtop/xpu-smi>` |
| OpenCL/Vulkan load | `<UNVERIFIED: X W>` | `<UNVERIFIED>` |

## Runtime suspend / wake-ups

Reading hwmon may wake the card from runtime suspend (PLAN §5.3).

- Does the card use runtime suspend here? `<UNVERIFIED: check
  /sys/bus/pci/devices/0000:19:00.0/power/runtime_status on the host>`
- Mitigation shipped: `--arc-interval` (default `<UNVERIFIED: 1 or 2 s>`).

## Fallback decision

If **nothing** reports power on this kernel/driver: v1 ships the Arc as
`n/a` with a clear message, and the gap is filed here:

- `<UNVERIFIED: decision + which probe sections proved it>`
