"""Running headers and footers: text repeated at the same place on most pages.

Seeds are spans whose text (digits masked) and size repeat at the same
baseline (within 1 pt; footers measured from the page bottom) on at least
half of the pages (and at least 2), in the top or bottom 12% of the page.
On each page the band is every span that overlaps the seed lines
vertically, so per-page text on the same baseline (a chapter name next to
the page number) goes with it. Whether a band can really leave the body is
decided per page by the caller (``split_page``): it needs a gap to the body,
and no body object may overlap its text, because Word draws the whole
header/footer layer below the body's objects (measured).

Digits that change from page to page and equal the page number become a
PAGE field; a constant equal to the page count, next to a PAGE field, becomes
NUMPAGES.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field

BAND = 0.12  # share of the page height searched at the top and bottom
TOL = 1.0  # baseline tolerance across pages (points)
MIN_GAP = 4.0  # band to body (points)
_DIGITS = re.compile(r"\d+")


def _hp(size: float) -> float:
    return max(1.0, round(size * 2) / 2)


def _mask(text: str) -> str:
    return _DIGITS.sub("#", " ".join(text.split()))


def _top(s) -> float:
    return s.baseline - s.ascent()


def _bottom(s) -> float:
    return s.baseline + s.descent()


@dataclass
class Running:
    """Seed spans per page index and band kind; spans get their fields set."""

    seeds: dict[int, dict[str, list]] = field(default_factory=lambda: defaultdict(lambda: defaultdict(list)))


def find_running(pages: list[list], heights: list[float], stats: Counter) -> Running:
    """pages: the horizontal text spans of each page (index = page order)."""
    out = Running()
    n = len(pages)
    if n < 2:
        return out
    need = max(2, math.ceil(n / 2))
    groups: dict[tuple, list[tuple[int, object]]] = defaultdict(list)
    for i, spans in enumerate(pages):
        H = heights[i]
        for s in spans:
            kind = "header" if s.baseline < BAND * H else "footer" if s.baseline > (1 - BAND) * H else None
            if kind:
                groups[(kind, _mask(s.text), _hp(s.size))].append((i, s))
    for (kind, _, _), items in groups.items():
        pos = (lambda i, s: s.baseline) if kind == "header" else (lambda i, s: heights[i] - s.baseline)
        items = sorted(items, key=lambda it: pos(*it))
        clusters: list[list] = []
        for it in items:
            if clusters and pos(*it) - pos(*clusters[-1][-1]) <= TOL:
                clusters[-1].append(it)
            else:
                clusters.append([it])
        for c in clusters:
            by_page: dict[int, object] = {}
            for i, s in c:
                by_page.setdefault(i, s)  # one per page
            if len(by_page) < need:
                continue
            _fields(by_page, n, stats)
            for i, s in by_page.items():
                out.seeds[i][kind].append(s)
    return out


def _fields(by_page: dict[int, object], n: int, stats: Counter) -> None:
    """Page numbers in one repeated span become fields (span.fields: (start, end, instr))."""
    runs = {i: list(_DIGITS.finditer(s.text)) for i, s in by_page.items()}
    counts = {len(r) for r in runs.values()}
    if len(counts) != 1:
        return
    k_n = counts.pop()
    page_k: set[int] = set()
    for k in range(k_n):
        vals = {i: runs[i][k].group() for i in runs}
        if len(set(vals.values())) > 1 and all(int(v) == i + 1 for i, v in vals.items()):
            page_k.add(k)
    if not page_k:
        return
    for k in range(k_n):
        vals = {i: runs[i][k].group() for i in runs}
        instr = None
        if k in page_k:
            lens = {len(v) for v in vals.values()}
            padded = any(v.startswith("0") for v in vals.values()) and len(lens) == 1
            instr = f'PAGE \\# "{"0" * lens.pop()}"' if padded else "PAGE"
        elif len(set(vals.values())) == 1 and int(next(iter(vals.values()))) == n:
            instr = "NUMPAGES"
        if instr:
            for i, s in by_page.items():
                m = runs[i][k]
                s.fields.append((m.start(), m.end(), instr))
                stats["page-fields"] += 1


@dataclass
class Band:
    kind: str  # header | footer
    spans: list
    y0: float  # text extent (line boxes)
    y1: float


def page_bands(running: Running, i: int, spans: list) -> list[Band]:
    """The header/footer bands of page i: all spans overlapping its seed lines."""
    bands = []
    for kind, seeds in running.seeds.get(i, {}).items():
        y0, y1 = min(_top(s) for s in seeds), max(_bottom(s) for s in seeds)
        members = [s for s in spans if _top(s) < y1 - 0.1 and _bottom(s) > y0 + 0.1]
        y0, y1 = min(y0, *(_top(s) for s in members)), max(y1, *(_bottom(s) for s in members))
        bands.append(Band(kind, members, y0, y1))
    return bands


def separated(b: Band, body_spans: list, tables: list) -> tuple[float, float] | None:
    """The zone a band owns ([0, mid-gap] for a header, [mid-gap, H] for a footer,
    as (lo, hi) with hi/lo open-ended as +-inf), or None when the band touches the body."""
    tops = [_top(s) for s in body_spans] + [t.y0 for t in tables]
    bottoms = [_bottom(s) for s in body_spans] + [t.y1 for t in tables]
    if not tops:
        return None
    if b.kind == "header":
        if min(tops) < b.y1 + MIN_GAP:
            return None
        return (-math.inf, (b.y1 + min(tops)) / 2)
    if max(bottoms) > b.y0 - MIN_GAP:
        return None
    return ((max(bottoms) + b.y0) / 2, math.inf)


def box(o) -> tuple[float, float, float, float]:
    """Page box of a floating object (a text box's frame is unrotated)."""
    r = getattr(o, "rotation", 0.0) % 180
    if 45 < r < 135:
        cx, cy = o.x + o.w / 2, o.y + o.h / 2
        return (cx - o.h / 2, cy - o.w / 2, cx + o.h / 2, cy + o.w / 2)
    return (o.x, o.y, o.x + o.w, o.y + o.h)


def inside(o, zone: tuple[float, float]) -> bool:
    b = box(o)
    return b[1] >= zone[0] - 0.01 and b[3] <= zone[1] + 0.01


def covers(o, band: Band) -> bool:
    """A body object over the band's text would hide it (the header/footer layer is drawn first)."""
    b = box(o)
    return any(b[0] < s.x1 and s.x0 < b[2] and b[1] < _bottom(s) and _top(s) < b[3] for s in band.spans)
