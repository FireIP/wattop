"""Config file (TOML) at ~/.config/wattop/config.toml (PLAN 10)."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Config:
    interval: float = 1.0
    base_offset_w: float = 0.0
    psu_efficiency: float = 1.0
    price_per_kwh: float = 0.0
    charset: str = "auto"            # auto | ascii | unicode
    colors: str = "auto"             # auto | 16 | 256 | truecolor
    arc_interval: float | None = None
    arc_backend: str = "auto"
    nvidia: str = "auto"             # "auto" or uuid/pci list (comma str)
    nvidia_exclude: str = ""
    sensors_enabled: bool = True

    def per_source_intervals(self) -> dict[str, float]:
        out: dict[str, float] = {}
        if self.arc_interval:
            out["arc"] = self.arc_interval
        return out

    def _split(self, value: str) -> list[str]:
        return [s.strip() for s in value.split(",") if s.strip()]

    @property
    def nvidia_include_list(self) -> list[str] | None:
        if self.nvidia.strip().lower() in ("auto", "all", ""):
            return None
        return self._split(self.nvidia)

    @property
    def nvidia_exclude_list(self) -> list[str]:
        return self._split(self.nvidia_exclude)


def config_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config"))
    return Path(base) / "wattop" / "config.toml"


def load_config(path: Path | None = None) -> Config:
    """Load config.toml; unknown keys are ignored, missing file -> defaults."""
    cfg = Config()
    p = path or config_path()
    try:
        data = tomllib.loads(p.read_text())
    except (OSError, tomllib.TOMLDecodeError):
        return cfg
    # malformed values (wrong TOML type, non-numeric) degrade to defaults:
    # a config typo must not crash the tool.
    for k in ("interval", "base_offset_w", "psu_efficiency", "price_per_kwh"):
        if k in data:
            try:
                setattr(cfg, k, float(data[k]))
            except (ValueError, TypeError):
                pass
    for k in ("charset", "colors"):
        if k in data and isinstance(data[k], str):
            setattr(cfg, k, data[k])
    src = data.get("sources", {})
    if "arc" in src:
        v = str(src["arc"]).strip().lower()
        cfg.arc_backend = "hwmon" if v.startswith("/") else v
    if "nvidia" in src:
        cfg.nvidia = str(src["nvidia"])
    if "nvidia_exclude" in src:
        ex = src["nvidia_exclude"]
        cfg.nvidia_exclude = ",".join(map(str, ex)) if isinstance(ex, list) else str(ex)
    iv = data.get("intervals", {})
    if "arc" in iv:
        try:
            cfg.arc_interval = float(iv["arc"])
        except (ValueError, TypeError):
            pass
    sens = data.get("sensors", {})
    if "enabled" in sens:
        cfg.sensors_enabled = bool(sens["enabled"])
    return cfg
