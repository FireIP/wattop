"""CLI (PLAN 10): TUI default; --probe, --once --json, --log, --exporter.

Env WATTOP_SYSROOT (or --sysroot) redirects all sysfs reads to a fake tree —
used by tests and for developing without hardware.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import sys
import time
from pathlib import Path

from . import __version__
from .config import Config, load_config
from .pipeline import build_group
from .redact import redact
from .sampler import Sampler


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="wattop", description=__doc__)
    p.add_argument("--version", action="version", version=f"wattop {__version__}")
    p.add_argument("--probe", action="store_true",
                   help="print discovered sources, paths and scopes, then exit")
    p.add_argument("--report", metavar="FILE",
                   help="with --probe: write a redacted report bundle")
    p.add_argument("--once", action="store_true",
                   help="single snapshot, then exit (exclusive with --probe)")
    p.add_argument("--json", action="store_true", help="JSON output (with --once)")
    p.add_argument("--log", metavar="CSV", help="log power CSV in parallel with TUI")
    p.add_argument("--log-sensors", metavar="CSV", help="log aux sensors CSV")
    p.add_argument("--interval", type=float, default=None, help="0.25..10 s")
    p.add_argument("--arc-interval", type=float, default=None)
    p.add_argument("--charset", choices=["auto", "ascii", "unicode"], default=None)
    p.add_argument("--colors", choices=["auto", "16", "256", "truecolor"], default=None)
    p.add_argument("--oneline", action="store_true", help="compact one-line mode")
    p.add_argument("--offset", type=float, default=None, help="base platform offset W")
    p.add_argument("--psu-eff", type=float, default=None, help="PSU efficiency 0..1")
    p.add_argument("--price", type=float, default=None, help="EUR per kWh")
    p.add_argument("--exporter", metavar=":PORT",
                   help="serve Prometheus /metrics (phase 4)")
    p.add_argument("--estimate-wall", action="store_true",
                   help="show estimated wall line (offset + psu-eff)")
    p.add_argument("--sysroot", default=None,
                   help="root for /sys lookups (fake sysfs for tests)")
    p.add_argument("--config", default=None, help="path to config.toml")
    return p


def merged_config(args: argparse.Namespace) -> Config:
    cfg = load_config(Path(args.config) if args.config else None)
    if args.interval is not None:
        cfg.interval = args.interval
    if args.arc_interval is not None:
        cfg.arc_interval = args.arc_interval
    if args.charset is not None:
        cfg.charset = args.charset
    if args.colors is not None:
        cfg.colors = args.colors
    if args.offset is not None:
        cfg.base_offset_w = args.offset
    if args.psu_eff is not None:
        cfg.psu_efficiency = args.psu_eff
    if args.price is not None:
        cfg.price_per_kwh = args.price
    return cfg


def make_sampler(args: argparse.Namespace, cfg: Config) -> Sampler:
    sysroot_path = args.sysroot or os.environ.get("WATTOP_SYSROOT", "/")
    group = build_group(
        sysroot_path,
        nvidia_include=cfg.nvidia_include_list,
        nvidia_exclude=cfg.nvidia_exclude_list,
        arc_backend=cfg.arc_backend,
        include_aux=cfg.sensors_enabled,
    )
    intervals = cfg.per_source_intervals()
    return Sampler(group, interval=cfg.interval, per_source=intervals)


def cmd_probe(args: argparse.Namespace, cfg: Config) -> int:
    sampler = make_sampler(args, cfg)
    sampler.snapshot()  # force discovery
    lines: list[str] = []
    lines.append(f"wattop {__version__} probe")
    lines.append(f"python {platform.python_version()} on {sys.platform}")
    lines.append(f"sysroot: {args.sysroot or os.environ.get('WATTOP_SYSROOT', '/')}")
    lines.append("")
    for p in sampler.group.pipelines:
        m = p.source.meta()
        lines.append(f"pipeline {p.source_id} ({p.label}) scope={p.scope}")
        lines.append(f"  available={p.available} limit_w={p.limit_w}")
        lines.append("  " + json.dumps(m, default=str))
    lines.append("")
    for a in sampler.group.aux:
        lines.append(f"aux {a.name}")
        lines.append("  " + json.dumps(a.meta(), default=str))
    rep = sampler.report()
    lines.append("")
    lines.append("snapshot: " + json.dumps(rep["total"]))
    lines.append("errors:   " + json.dumps(rep["errors"]))
    text = "\n".join(lines) + "\n"
    print(text, end="")
    if args.report:
        import socket

        host = socket.gethostname()
        bundle = {
            "wattop_version": __version__,
            "generated": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "probe_text": redact(text, hostname=host),
            "snapshot": json.loads(redact(json.dumps(rep), hostname=host)),
            "config": {
                "interval": cfg.interval, "base_offset_w": cfg.base_offset_w,
                "psu_efficiency": cfg.psu_efficiency,
                "price_per_kwh": cfg.price_per_kwh,
                "arc_backend": cfg.arc_backend,
            },
            "note": "identifiers redacted; PCI addresses and hwmon paths kept",
        }
        Path(args.report).write_text(json.dumps(bundle, indent=2) + "\n")
        print(f"report written: {args.report}")
    return 0


def cmd_once(args: argparse.Namespace, cfg: Config) -> int:
    sampler = make_sampler(args, cfg)
    rep = sampler.snapshot()
    # second tick so counter deltas produce watts (first tick = baseline)
    time.sleep(min(sampler.interval, 0.35))  # clamped interval, not raw cfg
    rep = sampler.snapshot()
    rep["wall_estimate_w"] = _wall_estimate(rep, cfg) if args.estimate_wall else None
    if args.json:
        print(json.dumps(rep, indent=2))
    else:
        for s in rep["sources"]:
            w = f"{s['watts']:8.1f} W" if s["watts"] is not None else "     n/a"
            print(f"{s['label']:<18} {w}  scope={s['scope']:<8} "
                  f"{'' if s['available'] else '[n/a]'} {s['note']}")
        t = rep["total"]
        tw = f"{t['watts']:.1f} W" if t["watts"] is not None else "n/a"
        print(f"{'TOTAL':<18} {tw}  partial={'yes' if t['partial'] else 'no'}")
    return 0


def _wall_estimate(rep: dict, cfg: Config) -> float | None:
    total = rep["total"]["watts"]
    if total is None:
        return None
    eff = cfg.psu_efficiency or 1.0
    return (total + cfg.base_offset_w) / eff


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cfg = merged_config(args)
    if args.probe and args.once:
        print("wattop: --probe and --once are mutually exclusive; using --probe",
              file=sys.stderr)
    if args.probe:
        return cmd_probe(args, cfg)
    if args.once:
        return cmd_once(args, cfg)
    if args.exporter:
        from .export.prometheus import serve

        sampler = make_sampler(args, cfg)
        sampler.start()
        httpd, _ = serve(sampler.group, sampler.aux_snapshot, args.exporter,
                         block=False)
        host = "localhost" if args.exporter.startswith(":") else ""
        print(f"exporter on http://{host}{args.exporter}/metrics (Ctrl-C to stop)")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            httpd.shutdown()
            sampler.stop()
        return 0
    from .app import WattopApp

    app = WattopApp(sampler=make_sampler(args, cfg), cfg=cfg,
                    log_path=args.log, sensor_log_path=args.log_sensors,
                    oneline=args.oneline, estimate_wall=args.estimate_wall)
    app.run()
    return 0
