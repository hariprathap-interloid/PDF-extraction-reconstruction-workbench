"""Region segmentation: side-by-side columns and blocks (reading order).

Text fragments are first grouped into horizontal *strips*: fragments whose
vertical extents overlap belong to the same strip. Interleaved columns (lines of
the left and right column at different baselines) therefore end up in one
strip, while lines of a single column stay separate strips.

A strip with a vertical gutter (an x-range no fragment covers, at least as
wide as the text size) starts a *run*; following strips join the run while
they leave at least one of its gutters empty. A run whose regions hold more
than one line of text becomes a region band: one cell per column, each
segmented again (nested columns). Everything else is plain flow.

Everything here is inferred from geometry.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from typing import Union

MAX_DEPTH = 3
BOX_ASCENT = 0.7  # em above the baseline used for strip overlap (kept < typical line pitch)
BOX_DESCENT = 0.15
MIN_GUTTER = 6.0  # points
GUTTER_EM = 1.0  # gutter width >= this x median text size


@dataclass
class FlowItem:
    spans: list  # list[layout.Span]


@dataclass
class Region:
    x0: float
    x1: float
    items: list["Item"] = field(default_factory=list)


@dataclass
class RegionsItem:
    regions: list[Region]


Item = Union[FlowItem, RegionsItem]


# A detected table (tables.GridTable, ``is_table``) takes part as one solid box.


def _is_box(s) -> bool:
    return getattr(s, "is_table", False)


def _top(s) -> float:
    return s.y0 if _is_box(s) else s.baseline - BOX_ASCENT * s.size


def _bottom(s) -> float:
    return s.y1 if _is_box(s) else s.baseline + BOX_DESCENT * s.size


def strips(spans: list) -> list[list]:
    out: list[list] = []
    bottom = None
    for s in sorted(spans, key=lambda s: (_top(s), s.x0)):
        if out and _top(s) < bottom:
            out[-1].append(s)
            bottom = max(bottom, _bottom(s))
        else:
            out.append([s])
            bottom = _bottom(s)
    return out


def gutters(spans: list, min_gap: float) -> list[tuple[float, float]]:
    """x-ranges between the fragments' horizontal coverage, at least min_gap wide."""
    ivs = sorted((s.x0, s.x1) for s in spans)
    merged: list[list[float]] = []
    for a, b in ivs:
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return [(p[1], q[0]) for p, q in zip(merged, merged[1:]) if q[0] - p[1] >= min_gap]


def _shrink(g: tuple[float, float], spans: list, min_width: float) -> list[tuple[float, float]]:
    """The parts of gutter g that the strip's fragments leave empty, at least
    min_width wide (ragged column edges narrow a gutter instead of closing it;
    a wide gap in a header line can contain the real column gutter)."""
    covered = sorted((max(g[0], s.x0), min(g[1], s.x1)) for s in spans if s.x0 < g[1] and s.x1 > g[0])
    free, x = [], g[0]
    for a, b in covered:
        if a > x:
            free.append((x, a))
        x = max(x, b)
    if x < g[1]:
        free.append((x, g[1]))
    return [f for f in free if f[1] - f[0] >= min_width]


def _min_gap(spans: list) -> float:
    sizes = [s.size for s in spans if not _is_box(s)]
    return max(MIN_GUTTER, GUTTER_EM * statistics.median(sizes)) if sizes else MIN_GUTTER


def _baselines(spans: list) -> set[float]:
    return {round((s.y1 if _is_box(s) else s.baseline) * 2) / 2 for s in spans}


def _partition(spans: list, cuts: list[tuple[float, float]]) -> list[list]:
    parts: list[list] = [[] for _ in range(len(cuts) + 1)]
    for s in spans:
        k = sum(1 for g in cuts if s.x0 >= g[1] - 0.5)
        parts[k].append(s)
    return parts


def segment(spans: list, stats=None, depth: int = 0) -> list[Item]:
    if not spans:
        return []
    if depth >= MAX_DEPTH or len(spans) < 2:
        return [FlowItem(list(spans))]
    st = strips(spans)
    items: list[Item] = []
    flow: list = []

    def flush() -> None:
        if flow:
            items.append(FlowItem(list(flow)))
            flow.clear()

    i = 0
    while i < len(st):
        common = gutters(st[i], _min_gap(st[i]))
        if not common:
            flow.extend(st[i])
            i += 1
            continue
        j = i + 1
        keep_w = max(4.0, 0.5 * _min_gap(st[i]))
        while j < len(st):
            keep = [part for g in common for part in _shrink(g, st[j], keep_w)]
            if not keep:
                break
            common = keep
            j += 1
        run = [s for strip in st[i:j] for s in strip]
        parts = [p for p in _partition(run, common) if p]
        if len(parts) >= 2 and len(_baselines(run)) >= 2:
            flush()
            regions = [Region(min(s.x0 for s in p), max(s.x1 for s in p), segment(p, stats, depth + 1)) for p in parts]
            items.append(RegionsItem(sorted(regions, key=lambda r: r.x0)))
            if stats is not None:
                stats["region-bands"] += 1
                stats["regions"] += len(regions)
            i = j
        else:
            flow.extend(st[i])
            i += 1
    flush()
    return items
