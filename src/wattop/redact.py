"""Identifier redaction for report bundles (PLAN 2.1).

`wattop --probe --report out.txt` must be safe to email. Hostname, serial
numbers, UUIDs, MAC addresses and machine/boot IDs are redacted by default.
The hostile-input contract: after redact(), none of these may survive.
Deliberately KEPT: PCI addresses (`0000:19:00.0`), hwmon/powercap paths,
device node names (`nvme0`, `hwmon3`), and decimal counter values (energy_uj
etc.) — the developer needs those.

Limitation (documented): a bare hostname line is only redacted when the
caller passes `hostname=` (the CLI knows it via socket.gethostname()). The
pattern heuristics cover labelled forms ("Serial Number:", "hostname: x").
"""

from __future__ import annotations

import re

_MAC = re.compile(
    r"\b(?:[0-9a-fA-F]{2}[:-]){5}[0-9a-fA-F]{2}\b"        # colon/dash pairs
    r"|\b[0-9a-fA-F]{4}\.[0-9a-fA-F]{4}\.[0-9a-fA-F]{4}\b")  # Cisco dots
#: GPU-/MIG- prefixed and plain 8-4-4-4-12 UUIDs
_UUID = re.compile(
    r"\b(?:GPU-|MIG-)?[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}"
    r"-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
#: machine-id: an isolated 32-hex run (probe text has no legitimate decimal
#: that long; energy_uj ranges are <= 12 digits)
_MACHINE_ID = re.compile(
    r"(?<![0-9a-fA-F])[0-9a-fA-F]{32}(?![0-9a-fA-F])")
#: WWID/EUI/nvme-id: 16-hex runs, or 12+ hex runs containing a letter
_LONG_HEX = re.compile(
    r"\b(?=(?:[0-9a-fA-F]{16}(?![0-9a-fA-F]))|(?=[0-9a-fA-F]*[a-fA-F])"
    r"[0-9a-fA-F]{12,})[0-9a-fA-F]+\b")
#: labelled identifier lines (dmidecode, hostname, machine id ...)
_LABELLED = re.compile(
    r"(?i)\b(serial(?:\s+number)?|product(?:\s+name)?|board\s+serial"
    r"|chassis(?:\s+(?:serial|number|version))?|machine(?:\s*-?\s*id)?"
    r"|hostname|nodename|host\s*name)(\s*[:=]\s*)(\S[^\r\n]*)"
)
#: nvme device/model strings carrying a serial or EUI: nvme_<vendor>_<serial>,
#: nvme-eui.<hex>. Requires a digit/uppercase in the tail so lowercase path
#: segments like "nvme-subsystem" survive.
_NVME_DEV = re.compile(
    r"\b(nvme[\w.]*)([_-])(?=[A-Za-z0-9._-]{8,}(?![\w]))"
    r"([A-Za-z0-9._-]*[\dA-Z][A-Za-z0-9._-]{7,})")


def redact(text: str, hostname: str | None = None) -> str:
    """Replace identifiers with [REDACTED-*]. Pass the machine hostname to
    sweep bare occurrences too (a lone `hostname` output line is otherwise
    undetectable by pattern alone)."""
    out = _MAC.sub("[REDACTED-MAC]", text)
    out = _UUID.sub("[REDACTED-UUID]", out)
    out = _MACHINE_ID.sub("[REDACTED-HEXID]", out)
    out = _LONG_HEX.sub("[REDACTED-HEXID]", out)
    out = _NVME_DEV.sub(r"\1\2[REDACTED-SERIAL]", out)
    out = _LABELLED.sub(r"\1\2[REDACTED]", out)
    if hostname and len(hostname) > 1:
        # hostnames are case-insensitive; match case-variant occurrences too
        out = re.sub(rf"(?<![\w-]){re.escape(hostname)}(?![\w-])",
                     "[REDACTED-HOST]", out, flags=re.IGNORECASE)
    return out
