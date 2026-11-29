"""Rendering profiles (PLAN 9): ascii vs unicode, 16/256/truecolor.

The target's local screen is a Linux VT console: no truecolor, 16 colours,
fonts often lack braille. Auto-select ascii when TERM=linux.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

BLOCK = " \u2581\u2582\u2583\u2584\u2585\u2586\u2587\u2588"


@dataclass
class Profile:
    charset: str          # ascii | unicode
    colors: str           # 16 | 256 | truecolor
    bar_chars: str
    graph_blocks: str
    dot: str
    dash: str
    sep: str

    @property
    def unicode(self) -> bool:
        return self.charset == "unicode"


_ASCII = Profile(
    charset="ascii", colors="16",
    bar_chars="#.",
    graph_blocks=" .:-=+*#%@",
    dot="o", dash="-", sep="-",
)
_UNICODE = Profile(
    charset="unicode", colors="256",
    bar_chars="\u2588\u2591",      # full / light shade
    graph_blocks=" \u2581\u2582\u2583\u2584\u2585\u2586\u2587\u2588",
    dot="\u2022", dash="\u2500", sep="\u2500",
)


def pick_profile(charset: str = "auto", colors: str = "auto") -> Profile:
    term = os.environ.get("TERM", "").lower()
    cs = charset
    if cs == "auto":
        cs = "ascii" if term == "linux" else "unicode"
    prof = _UNICODE if cs == "unicode" else _ASCII
    if colors != "auto":
        prof = Profile(**{**prof.__dict__, "colors": colors})
    return prof


def bar(fraction: float | None, width: int, profile: Profile,
        over: bool = False) -> str:
    if fraction is None:
        return "-" * width
    on, off = profile.bar_chars[0], profile.bar_chars[1]
    if fraction > 1.0:  # overshoot beyond PL1/limit: clamp bar, keep marker
        fraction = 1.0
        over = True
    n = max(0, min(width, round(fraction * width)))
    return (on * n + off * (width - n)) + ("!" if over else "")


def sparkline(values: list[float], width: int, profile: Profile,
              lo: float | None = None, hi: float | None = None) -> str:
    """One-row block sparkline scaled to [lo, hi]."""
    blocks = profile.graph_blocks
    if not values:
        return ""
    lo = min(values) if lo is None else lo
    hi = max(values) if hi is None else hi
    if hi - lo < 1e-9:
        hi = lo + 1.0
    step = (hi - lo) / (len(blocks) - 1)
    # downsample/pad to width
    if len(values) >= width:
        idx = [round(i * (len(values) - 1) / (width - 1)) for i in range(width)]
    else:
        idx = list(range(len(values))) + [len(values) - 1] * (width - len(values))
    out = []
    for i in idx:
        v = values[i]
        level = int((v - lo) / step)
        level = max(0, min(len(blocks) - 1, level))
        out.append(blocks[level])
    return "".join(out)
