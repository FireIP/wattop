#!/usr/bin/env bash
# wattop phase-0 host probe (wattop-PLAN.md section 12).
#
# Read-only: never modifies the system, never touches the network.
# Runs without root by default; root-only items are attempted where
# possible and listed as skipped unless --sudo is given.
# Missing tools are noted, never fatal. Always exits 0.
#
# Usage:
#   scripts/probe.sh [-o FILE] [--sudo] [--no-redact]
#
# Output default: docs/host-probe.txt (relative to the repo root,
# gitignored). Hostname, serial numbers, UUIDs and MAC addresses are
# redacted unless --no-redact is given.
set -u

VERSION="probe.sh v1 (wattop phase 0)"

usage() {
  cat <<'EOF'
wattop phase-0 host probe — read-only, no network, no root by default.

Usage: probe.sh [-o FILE] [--sudo] [--no-redact] [-h]
  -o FILE        write output to FILE (default: <repo>/docs/host-probe.txt)
  --sudo         run root-requiring items through sudo
  --no-redact    do not redact hostname, serials, UUIDs, MAC addresses
EOF
}

OUT=""
USE_SUDO=0
REDACT=1
while [ $# -gt 0 ]; do
  case "$1" in
    -o)   [ $# -ge 2 ] || { echo "probe.sh: -o needs an argument" >&2; exit 2; }; OUT="$2"; shift 2 ;;
    -o=*) OUT="${1#-o=}"; shift ;;
    --sudo)     USE_SUDO=1; shift ;;
    --no-redact) REDACT=0; shift ;;
    -h|--help)  usage; exit 0 ;;
    *) echo "probe.sh: unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [ -z "$OUT" ]; then
  OUT="$SCRIPT_DIR/../docs/host-probe.txt"
fi
mkdir -p "$(dirname "$OUT")" 2>/dev/null || true

SUDO=""
if [ "$USE_SUDO" -eq 1 ]; then
  if command -v sudo >/dev/null 2>&1; then
    SUDO="sudo"
  else
    echo "probe.sh: --sudo given but sudo is not installed; continuing without root" >&2
    USE_SUDO=0
  fi
fi

have() { command -v "$1" >/dev/null 2>&1; }

# ---------------------------------------------------------------------------
# Redaction (hostname, serials, UUIDs, MAC addresses), stdin -> stdout.
# HN holds the raw hostname (may be empty); redaction of it is skipped if so.
# ---------------------------------------------------------------------------
HN="$(hostname 2>/dev/null || true)"

redact() {
  local -a sed_args=(-E
    # UUIDs, incl. NVML "GPU-<uuid>" / NVML-UUID= lines (prefix is kept)
    -e 's/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/REDACTED-UUID/g'
    # MAC addresses (colon, dash, or Cisco dotted form)
    -e 's/\b([0-9a-fA-F]{2}[:-]){5}[0-9a-fA-F]{2}\b/REDACTED-MAC/g' \
    -e 's/\b[0-9a-fA-F]{4}\.[0-9a-fA-F]{4}\.[0-9a-fA-F]{4}\b/REDACTED-MAC/g'
    # serial numbers ("Serial Number : 13225...", "serial=...")
    -e 's/(Serial([[:space:]]+Number)?[[:space:]]*[:=][[:space:]]*).*/\1REDACTED-SERIAL/I'
  )
  if [ -n "$HN" ]; then
    local hn_escaped
    hn_escaped="$(printf '%s' "$HN" | sed -E 's/[][\.^$*+?{}()|\\]/\\&/g')"
    sed_args+=(-e "s/${hn_escaped}/REDACTED-HOST/g")
  fi
  sed "${sed_args[@]}"
}

# Raw output goes to RAW; $OUT is produced from it at the end (redacted or not).
if [ "$REDACT" -eq 1 ]; then
  RAW="$(mktemp "${TMPDIR:-/tmp}/wattop-probe.XXXXXX")" || { echo "probe.sh: mktemp failed" >&2; exit 2; }
  trap 'rm -f "$RAW"' EXIT
else
  RAW="$OUT"
fi

# run <cmd...>: log the exact command, then run it, capturing stdout+stderr.
run() {
  printf '\n$ %s\n' "$*" >>"$RAW"
  bash -c "$*" >>"$RAW" 2>&1
  printf '[exit %d]\n' "$?" >>"$RAW"
}

# need <tool>: note a missing tool instead of failing.
need() {
  if ! have "$1"; then
    printf '\n$ # NOT INSTALLED: %s — item skipped, install it to collect this data\n' "$1" >>"$RAW"
    return 1
  fi
  return 0
}

sec() { printf '\n===== %s =====\n' "$1" >>"$RAW"; }

# ---------------------------------------------------------------------------
# Header
# ---------------------------------------------------------------------------
{
  printf 'wattop host probe — %s\n' "$VERSION"
  printf 'date: %s\n' "$(date -Is 2>/dev/null || true)"
  printf 'options: sudo=%s redact=%s\n' "$USE_SUDO" "$REDACT"
  printf 'This file may contain host-specific data. It is redacted by default;\n'
  printf 'it is written to a gitignored path in the repo. Do not commit it.\n'
} >>"$RAW"

# Items that need root: skipped (or degraded) unless --sudo is given.
if [ "$USE_SUDO" -eq 0 ]; then
  {
    printf '\n===== SKIPPED ITEMS (needs root) =====\n'
    printf -- '- powercap energy_uj / constraint_*_power_limit_uj VALUES: listed and\n'
    printf    '  permission bits shown (ls -l), values only if world-readable.\n'
    printf    '  Rerun with --sudo to read them.\n'
    printf -- '- intel_gpu_top -J: skipped. Rerun with --sudo.\n'
    printf '\nItems needing optional tools are noted inline where the tool is missing.\n'
  } >>"$RAW"
fi

# ---------------------------------------------------------------------------
# System identification (PLAN §12)
# ---------------------------------------------------------------------------
sec "system"
run "uname -a"
run "cat /etc/os-release"
run "hostname"
if need lscpu; then run "lscpu | head -30"; fi

sec "pci-gpus"
if need lspci; then run "lspci -nnk | grep -A3 -E 'VGA|3D|Display'"; fi
run "ls -l /sys/class/drm/card*/device/driver"

# ---------------------------------------------------------------------------
# Full hwmon walk (temp/fan/in/curr/power/energy)
# ---------------------------------------------------------------------------
sec "hwmon"
shopt -s nullglob
hwmon_found=0
for h in /sys/class/hwmon/hwmon*; do
  hwmon_found=1
  {
    printf '\n== %s: %s -> %s\n' "$h" "$(cat "$h/name" 2>/dev/null)" "$(readlink -f "$h/device" 2>/dev/null)"
    ls "$h" 2>&1
  } >>"$RAW"
  for f in "$h"/{temp,fan,in,curr,power,energy}*_{input,label,max,cap,crit}; do
    [ -r "$f" ] && printf '%s = %s\n' "$f" "$(cat "$f" 2>/dev/null)" >>"$RAW"
  done
done
[ "$hwmon_found" -eq 0 ] && printf 'no /sys/class/hwmon/hwmon* entries found\n' >>"$RAW"

# ---------------------------------------------------------------------------
# powercap / RAPL walk, with permission bits for energy_uj
# ---------------------------------------------------------------------------
sec "powercap"
powercap_found=0
unreadable=0
for d in /sys/class/powercap/intel-rapl*; do
  powercap_found=1
  {
    printf '\n== %s: %s\n' "$d" "$(cat "$d/name" 2>/dev/null)"
    ls -l "$d/energy_uj" "$d"/constraint_*_power_limit_uw 2>&1
  } >>"$RAW"
  # Values: world-readable ones work without root; root-gated ones are
  # reported as unreadable (and covered by the SKIPPED header note).
  for v in "$d/energy_uj" "$d"/constraint_*_power_limit_uw; do
    [ -e "$v" ] || continue
    if [ -r "$v" ]; then
      printf '%s = %s\n' "$v" "$(cat "$v" 2>/dev/null)" >>"$RAW"
    elif [ -n "$SUDO" ]; then
      run "$SUDO cat $v"
    else
      printf '%s = UNREADABLE (needs root or the wattop powermon group; rerun with --sudo)\n' "$v" >>"$RAW"
      unreadable=$((unreadable + 1))
    fi
  done
done
if [ "$powercap_found" -eq 0 ]; then
  printf 'no /sys/class/powercap/intel-rapl* entries found (module intel_rapl_msr not loaded?)\n' >>"$RAW"
fi
if [ "$USE_SUDO" -eq 0 ] && [ "$unreadable" -gt 0 ]; then
  printf '\n%d powercap value file(s) were unreadable without root — rerun with --sudo.\n' "$unreadable" >>"$RAW"
fi

# ---------------------------------------------------------------------------
# Vendor tools (optional; noted when missing; timeouts guard against hangs)
# ---------------------------------------------------------------------------
sec "nvidia-smi"
if need nvidia-smi; then
  run "timeout 30 nvidia-smi -q -d POWER,TEMPERATURE,CLOCK,PERFORMANCE 2>&1 | head -120"
fi

sec "nvtop"
if need nvtop; then
  run "timeout 30 nvtop -s 2>&1 | head -40"
fi

sec "intel_gpu_top"
if need intel_gpu_top; then
  if [ -n "$SUDO" ]; then
    run "$SUDO timeout 30 intel_gpu_top -J -s 1000 -n 3 2>&1 | head -50"
  else
    printf '\n$ # SKIPPED: intel_gpu_top usually needs root for perf access — rerun with --sudo\n' >>"$RAW"
  fi
fi

sec "xpu-smi"
if need xpu-smi; then
  if [ -n "$SUDO" ]; then
    run "$SUDO timeout 30 xpu-smi discovery 2>&1 | head -40"
  else
    run "timeout 30 xpu-smi discovery 2>&1 | head -40"
    printf '# if the output above shows a permission error, rerun with --sudo\n' >>"$RAW"
  fi
fi

sec "ipmi"
{
  printf '\n$ ls -l /dev/ipmi*\n' >>"$RAW"
  ls -l /dev/ipmi* >>"$RAW" 2>&1
  printf '[exit %d]\n' "$?" >>"$RAW"
}
if need ipmitool; then
  if [ -n "$SUDO" ]; then
    run "$SUDO timeout 30 ipmitool mc info 2>&1 | head"
  else
    run "timeout 30 ipmitool mc info 2>&1 | head"
    printf '# if the output above shows a permission error, rerun with --sudo\n' >>"$RAW"
  fi
fi

sec "lm-sensors"
if need sensors; then
  run "timeout 30 sensors 2>&1 | head -60"
fi

sec "done"
printf 'probe finished; tools missing are noted as NOT INSTALLED, root-gated items as SKIPPED/UNREADABLE.\n' >>"$RAW"

# ---------------------------------------------------------------------------
# Redact and deliver
# ---------------------------------------------------------------------------
if [ "$REDACT" -eq 1 ]; then
  redact <"$RAW" >"$OUT"
else
  : # RAW is $OUT already
fi

echo "wattop probe output written to: $OUT"
[ "$REDACT" -eq 1 ] && echo "(hostname/serials/UUIDs/MACs redacted; use --no-redact to keep them)"
exit 0
