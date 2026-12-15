"""Table detection from vector paths (M2).

Paths become *edges*:
  - stroked horizontal/vertical line segments and the sides of stroked rectangles
    (ruled borders, styled by the stroke);
  - filled rectangles thinner than THIN points (rules drawn as fills, as Chrome
    does), styled by the fill;
  - the sides of larger filled rectangles (cell and row fills) as *soft* edges:
    they delimit cells but draw no border.
Curves, polygons and rounded rectangles are not table material (M3 shapes).

Edges that touch or cross, horizontal edges on one line, and stacked horizontal
edges with the same extent (row separators) are grouped. A group becomes a grid:
rows from its horizontal edge positions, columns from its vertical edge
positions - or, when it has no inner vertical edge (rules between rows only),
from the x-gaps the text inside leaves free. A unit boundary without an edge
merges cells (w:gridSpan across, w:vMerge down).

A group is kept as a table only if it has at least 2 columns and text in at
least 2 cells; decorative bars, underlines, checkboxes and digit boxes stay
shapes (M3). Everything here is inferred from geometry.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field

from .model import Border
from .regions import gutters

THIN = 2.5  # filled rectangles thinner than this are rules (points)
TOL = 2.0  # snapping / touching tolerance (points)
STACK_GAP = 60.0  # max distance between stacked row separators (points)
COVER = 0.5  # an edge bounds a unit when it covers this share of its side
FILL_COVER = 0.8  # a fill shades a cell when it covers this share of it
BACKGROUND = 0.5  # fills covering more of the page than this are page backgrounds
STRIP = 4.0  # an empty filled strip this thin along a table side is that side's border
MIN_FILL_OPACITY = 0.5  # fainter fills are shadows/tints, not cell fills (shapes, M3)


def _v(P: dict, k: str, default=None):
    x = P.get(k)
    if isinstance(x, dict) and "value" in x:
        return x["value"]
    return default if x is None else x


@dataclass
class Edge:
    o: str  # "h" | "v"
    pos: float  # y for h, x for v
    a: float  # start along the edge
    b: float  # end along the edge
    border: Border | None  # None: soft edge (side of a fill), no border drawn
    src: str


@dataclass
class Fill:
    x0: float
    y0: float
    x1: float
    y1: float
    color: str  # RRGGBB
    seq: int
    src: str


@dataclass
class TCell:
    r: int
    c: int
    span: int
    vmerge: str | None = None  # restart | continue
    borders: dict = field(default_factory=dict)
    shading: str | None = None
    spans: list = field(default_factory=list)
    align: str = "left"  # left | right | center: shared by the column's one-line cells


@dataclass
class GridTable:
    """A detected table. Also stands in for its text in region segmentation
    (``is_table``): it is one solid box there."""

    xs: list[float]
    ys: list[float]
    rows: list[list[TCell]]
    columns_from: str  # rules | text
    header_rows: int = 0
    path_ids: set = field(default_factory=set)
    is_table: bool = True

    @property
    def x0(self) -> float:
        return self.xs[0]

    @property
    def x1(self) -> float:
        return self.xs[-1]

    @property
    def y0(self) -> float:
        return self.ys[0]

    @property
    def y1(self) -> float:
        return self.ys[-1]

    @property
    def spans(self) -> list:
        return [s for row in self.rows for c in row for s in c.spans]


# ------------------------------------------------------------------ edges


def _hex(color) -> str | None:
    if not color:
        return None
    if isinstance(color, str):
        return color.lstrip("#").upper()
    if len(color) == 3:
        return "".join(f"{max(0, min(255, round(c * 255))):02X}" for c in color)
    return None


def _over_white(color: str, opacity: float) -> str:
    """A translucent colour as it shows on a white page (inferred)."""
    if opacity >= 0.999:
        return color
    rgb = [int(color[i : i + 2], 16) for i in (0, 2, 4)]
    return "".join(f"{round(c * opacity + 255 * (1 - opacity)):02X}" for c in rgb)


def _clip_box(e: dict, clips: dict) -> tuple[float, float, float, float] | None:
    box = None
    for cid in e.get("clip_ids") or []:
        c = clips.get(cid)
        if c is None:
            continue
        b = c["bbox"]
        box = b if box is None else (max(box[0], b[0]), max(box[1], b[1]), min(box[2], b[2]), min(box[3], b[3]))
    return box


def page_edges(paths: list[dict], clips: dict, page_w: float, page_h: float) -> tuple[list[Edge], list[Fill], list[Fill]]:
    """Edges and rectangle fills of a page, plus every opaque filled shape
    (rounded cards too) as an underlay: what shows through gaps between fills."""
    edges: list[Edge] = []
    fills: list[Fill] = []
    under: list[Fill] = []
    page_area = page_w * page_h
    for e in paths:
        P = e["properties"]
        items = _v(P, "items", []) or []
        kinds = {it[0] for it in items}
        paint = _v(P, "paint", "") or ""
        clip = _clip_box(e, clips)
        cx0, cy0, cx1, cy1 = clip if clip else (-1e9, -1e9, 1e9, 1e9)
        sid = e["id"]
        f_op = float(_v(P, "fill_opacity", 1.0) or 0)
        ucol = _hex(_v(P, "fill_hex") or _v(P, "fill_color"))
        if "fill" in paint and ucol and f_op >= MIN_FILL_OPACITY:
            bx0, by0, bx1, by1 = e["bbox"]
            bx0, by0, bx1, by1 = max(bx0, cx0), max(by0, cy0), min(bx1, cx1), min(by1, cy1)
            if bx1 > bx0 and by1 > by0 and (bx1 - bx0) * (by1 - by0) < BACKGROUND * page_area:
                under.append(Fill(bx0, by0, bx1, by1, _over_white(ucol, f_op), e.get("seqno") or 0, sid))
        if not items or kinds - {"l", "re"}:
            continue  # curves etc.: shapes, not table rules

        def add(o: str, pos: float, a: float, b: float, border: Border | None) -> None:
            lo, hi = (cx0, cx1) if o == "h" else (cy0, cy1)
            plo, phi = (cy0, cy1) if o == "h" else (cx0, cx1)
            a, b = max(min(a, b), lo), min(max(a, b), hi)
            if b - a > 0.5 and plo - TOL <= pos <= phi + TOL:
                edges.append(Edge(o, pos, a, b, border, sid))

        s_op = float(_v(P, "stroke_opacity", 1.0) or 0)
        if "stroke" in paint and s_op > 0.05:
            color = _over_white(_hex(_v(P, "stroke_hex") or _v(P, "stroke_color")) or "000000", s_op)
            dashes = _v(P, "dashes") or []
            style = "dashed" if dashes and str(dashes) not in ("[] 0", "[]") else "single"
            bd = Border(width=float(_v(P, "line_width", 1.0) or 1.0), color=color, style=style)
            for it in items:
                if it[0] == "l":
                    (px, py), (qx, qy) = it[1], it[2]
                    if abs(py - qy) <= 0.5:
                        add("h", (py + qy) / 2, px, qx, bd)
                    elif abs(px - qx) <= 0.5:
                        add("v", (px + qx) / 2, py, qy, bd)
                else:
                    x0, y0, x1, y1 = it[1]
                    add("h", y0, x0, x1, bd)
                    add("h", y1, x0, x1, bd)
                    add("v", x0, y0, y1, bd)
                    add("v", x1, y0, y1, bd)
        if "fill" in paint and kinds == {"re"} and f_op > 0.05:
            color = _hex(_v(P, "fill_hex") or _v(P, "fill_color"))
            if not color:
                continue
            color = _over_white(color, f_op)
            for it in items:
                x0, y0, x1, y1 = it[1]
                x0, y0, x1, y1 = max(x0, cx0), max(y0, cy0), min(x1, cx1), min(y1, cy1)
                w, h = x1 - x0, y1 - y0
                if w <= 0 or h <= 0:
                    continue
                if min(w, h) <= THIN:
                    bd = Border(width=min(w, h), color=color)
                    if w >= h:
                        edges.append(Edge("h", (y0 + y1) / 2, x0, x1, bd, sid))
                    else:
                        edges.append(Edge("v", (x0 + x1) / 2, y0, y1, bd, sid))
                elif w * h < BACKGROUND * page_area and f_op >= MIN_FILL_OPACITY:
                    fills.append(Fill(x0, y0, x1, y1, color, e.get("seqno") or 0, sid))
                    edges += [
                        Edge("h", y0, x0, x1, None, sid),
                        Edge("h", y1, x0, x1, None, sid),
                        Edge("v", x0, y0, y1, None, sid),
                        Edge("v", x1, y0, y1, None, sid),
                    ]
    return edges, fills, under


# ------------------------------------------------------------- grouping


def _connected(p: Edge, q: Edge) -> bool:
    if p.o != q.o:
        h, v = (p, q) if p.o == "h" else (q, p)
        return h.a - TOL <= v.pos <= h.b + TOL and v.a - TOL <= h.pos <= v.b + TOL
    if abs(p.pos - q.pos) <= TOL and p.a <= q.b + TOL and q.a <= p.b + TOL:
        return True  # same line
    # stacked row separators of one table (drawn rules, not fill sides): same extent, near each other
    return p.o == "h" and p.border is not None and q.border is not None and abs(p.a - q.a) <= TOL and abs(p.b - q.b) <= TOL and abs(p.pos - q.pos) <= STACK_GAP


def _groups(edges: list[Edge]) -> list[list[Edge]]:
    parent = list(range(len(edges)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(edges)):
        for j in range(i + 1, len(edges)):
            if _connected(edges[i], edges[j]):
                a, b = find(i), find(j)
                if a != b:
                    parent[a] = b
    out: dict[int, list[Edge]] = {}
    for i, e in enumerate(edges):
        out.setdefault(find(i), []).append(e)
    return list(out.values())


def _cluster(vals: list[float]) -> list[float]:
    out: list[list[float]] = []
    for v in sorted(vals):
        if out and v - out[-1][-1] <= TOL:
            out[-1].append(v)
        else:
            out.append([v])
    return [statistics.fmean(c) for c in out]


def _snap(vals: list[float], edges: list[Edge]) -> list[float]:
    """Grid positions on the drawn rules: a position that clusters a rule's centre
    with nearby fill sides takes the rule's centre."""
    out = []
    for v in vals:
        styled = [e.pos for e in edges if e.border is not None and abs(e.pos - v) <= TOL]
        out.append(statistics.fmean(styled) if styled else v)
    return out


def _cover(edges: list[Edge], pos: float, lo: float, hi: float) -> tuple[float, Edge | None]:
    """Share of [lo, hi] covered by edges at pos, and the styled edge covering most."""
    ivs, best, best_len = [], None, 0.0
    for e in edges:
        if abs(e.pos - pos) > TOL:
            continue
        a, b = max(e.a, lo), min(e.b, hi)
        if b > a:
            ivs.append((a, b))
            if e.border is not None and b - a > best_len:
                best, best_len = e, b - a
    if hi - lo <= 0:
        return 0.0, None
    tot, end = 0.0, lo
    for a, b in sorted(ivs):
        a = max(a, end)
        if b > a:
            tot += b - a
            end = b
    return tot / (hi - lo), best


def _fill_at(fills: list[Fill], x0: float, y0: float, x1: float, y1: float) -> Fill | None:
    """Topmost fill covering most of the rectangle."""
    area = (x1 - x0) * (y1 - y0)
    best = None
    for f in fills:
        ox = min(f.x1, x1) - max(f.x0, x0)
        oy = min(f.y1, y1) - max(f.y0, y0)
        if area > 0 and ox > 0 and oy > 0 and ox * oy >= FILL_COVER * area and (best is None or f.seq > best.seq):
            best = f
    return best


def _gap_rules(fills: list[Fill], under_all: list[Fill]) -> list[Edge]:
    """Rules drawn as a thin gap between two fills, through which a fill of
    another colour underneath shows (a common way HTML renderers draw borders)."""
    out: list[Edge] = []
    for f in fills:
        for g in fills:
            for o in ("h", "v"):
                gap = (g.y0 - f.y1) if o == "h" else (g.x0 - f.x1)
                if not 0.2 < gap <= THIN:
                    continue
                a, b = (max(f.x0, g.x0), min(f.x1, g.x1)) if o == "h" else (max(f.y0, g.y0), min(f.y1, g.y1))
                if b - a <= 2 * TOL:
                    continue
                box = (a, f.y1, b, g.y0) if o == "h" else (f.x1, a, g.x0, b)
                under = _fill_at([u for u in under_all if u.seq < min(f.seq, g.seq) and u.color not in (f.color, g.color)], *box)
                if under is not None:
                    pos = (f.y1 + g.y0) / 2 if o == "h" else (f.x1 + g.x0) / 2
                    out.append(Edge(o, pos, a, b, Border(width=gap, color=under.color), under.src))
    return out


def _center(s) -> tuple[float, float]:
    return (s.x0 + (s.x1_trim or s.x1)) / 2, s.baseline - 0.3 * s.size


# ---------------------------------------------------------------- tables


def _build(group: list[Edge], fills: list[Fill], under: list[Fill], spans: list, stats) -> GridTable | None:
    H = [e for e in group if e.o == "h"]
    V = [e for e in group if e.o == "v"]
    if not H:
        return None
    ys = _cluster([e.pos for e in H])
    x0 = min([e.a for e in H] + [e.pos for e in V])
    x1 = max([e.b for e in H] + [e.pos for e in V])
    y0, y1 = min([e.pos for e in H] + [e.a for e in V]), max([e.pos for e in H] + [e.b for e in V])
    if ys[0] - y0 > TOL:
        ys.insert(0, y0)
    if y1 - ys[-1] > TOL:
        ys.append(y1)
    if len(ys) < 2 or x1 - x0 < 10:
        return None
    inside = [s for s in spans if x0 <= _center(s)[0] <= x1 and ys[0] <= _center(s)[1] <= ys[-1]]
    if len(inside) < 2:
        return None
    local = [f for f in fills if f.x0 >= x0 - TOL and f.x1 <= x1 + TOL and f.y0 >= ys[0] - TOL and f.y1 <= ys[-1] + TOL]
    gap_edges = _gap_rules(local, under)
    H += [e for e in gap_edges if e.o == "h"]
    V += [e for e in gap_edges if e.o == "v"]
    ys = _snap(ys, H)
    vx = [x for x in _snap(_cluster([e.pos for e in V]), V) if x0 + TOL < x < x1 - TOL]
    if vx:
        xs, columns_from = [x0, *vx, x1], "rules"
    else:
        size = statistics.median(s.size for s in inside)
        gaps = gutters(inside, max(6.0, size))
        xs, columns_from = [x0, *[(a + b) / 2 for a, b in gaps], x1], "text"

    # an empty filled strip along a side (a card's edge or accent bar) is that side's border
    strips: dict[str, Border] = {}
    cxs = [_center(s)[0] for s in inside]
    cys = [_center(s)[1] for s in inside]
    for side in ("left", "right", "top", "bottom"):
        v, idx, inner = (xs, 0, 1) if side == "left" else (xs, -1, -2) if side == "right" else (ys, 0, 1) if side == "top" else (ys, -1, -2)
        if len(v) < 3 or abs(v[inner] - v[idx]) > STRIP:
            continue
        lo, hi = sorted((v[idx], v[inner]))
        if any(lo <= c <= hi for c in (cxs if v is xs else cys)):
            continue
        f = _fill_at(local, lo, ys[0], hi, ys[-1]) if v is xs else _fill_at(local, xs[0], lo, xs[-1], hi)
        if f is None:
            continue
        # visible width: later fills (cells) may paint over the inner part of the strip
        later = [g for g in local if g.seq > f.seq and g is not f]
        if v is xs:
            later = [g for g in later if g.y0 < f.y1 and g.y1 > f.y0]
            edge_in = [g.x0 for g in later if lo < g.x0 < hi] if side == "left" else [g.x1 for g in later if lo < g.x1 < hi]
        else:
            later = [g for g in later if g.x0 < f.x1 and g.x1 > f.x0]
            edge_in = [g.y0 for g in later if lo < g.y0 < hi] if side == "top" else [g.y1 for g in later if lo < g.y1 < hi]
        width = hi - lo
        if edge_in:
            width = (min(edge_in) - lo) if side in ("left", "top") else (hi - max(edge_in))
        strips[side] = Border(width=max(0.25, width), color=f.color)
        v.pop(inner)  # the outer position stays: Word draws a border inside the cell
    # a rule above or below the table with nothing between it and the table (a
    # heading's underline joined as a row separator) is not part of the table
    while len(ys) > 2 and not any(ys[0] <= cy <= ys[1] for cy in cys) and _fill_at(local, xs[0], ys[0], xs[-1], ys[1]) is None:
        ys.pop(0)
        strips.pop("top", None)
        stats["table-empty-edge-rows-dropped"] += 1
    while len(ys) > 2 and not any(ys[-2] <= cy <= ys[-1] for cy in cys) and _fill_at(local, xs[0], ys[-2], xs[-1], ys[-1]) is None:
        ys.pop()
        strips.pop("bottom", None)
        stats["table-empty-edge-rows-dropped"] += 1
    nr, nc = len(ys) - 1, len(xs) - 1
    if nc < 2:
        # one column: only a list of rows separated by drawn rules (a card of
        # label/value rows), not a framed paragraph or an underlined heading
        rows_with_text = {sum(1 for y in ys[1:-1] if cy >= y) for cy in cys}
        ruled = any(_cover([e for e in H if e.border is not None], y, xs[0], xs[-1])[0] >= COVER for y in ys[1:-1])
        if nr < 2 or len(rows_with_text) < 2 or not ruled:
            return None

    # boundaries between grid units
    def ruled_v(r: int, c: int) -> bool:
        return 0 <= r < nr and _cover(V, xs[c], ys[r], ys[r + 1])[0] >= COVER

    def vb(r: int, c: int) -> bool:  # boundary left of column c in row r
        if c == 0 or c == nc or columns_from == "text" or ruled_v(r, c):
            return True
        # a row without any inner vertical rule (a gap row in a form) keeps the column
        # boundaries of the rows above and below (borderless) where no text crosses
        # them, so a cell spanning those rows can merge down through it. A missing
        # rule in a row that has other rules is a deliberate merge.
        if not any(ruled_v(r, k) for k in range(1, nc)) and ruled_v(r - 1, c) and ruled_v(r + 1, c):
            return not any(s.x0 < xs[c] - TOL and s.x1_trim > xs[c] + TOL and ys[r] <= _center(s)[1] <= ys[r + 1] for s in inside)
        return False

    def hb(r: int, c: int) -> bool:  # boundary above row r in column c
        if r == 0 or r == nr:
            return True
        return _cover(H, ys[r], xs[c], xs[c + 1])[0] >= COVER

    rows: list[list[TCell]] = []
    owner: dict[tuple[int, int], TCell] = {}
    for r in range(nr):
        row: list[TCell] = []
        c = 0
        while c < nc:
            k = c + 1
            while k < nc and not vb(r, k):
                k += 1
            cell = TCell(r, c, k - c)
            above = owner.get((r - 1, c))
            if above is not None and above.c == c and above.span == cell.span and not any(hb(r, j) for j in range(c, k)):
                cell.vmerge = "continue"
                if above.vmerge is None:
                    above.vmerge = "restart"
            row.append(cell)
            for j in range(c, k):
                owner[(r, j)] = cell
            c = k
        rows.append(row)

    # text to cells (a vertically merged cell's text goes to its first row)
    first: dict[int, TCell] = {}
    for row in rows:
        for cell in row:
            if cell.vmerge == "continue":
                first[id(cell)] = first[id(owner[(cell.r - 1, cell.c)])]
            else:
                first[id(cell)] = cell
    crossing = 0
    for s in inside:
        cx, cy = _center(s)
        r = max(0, min(nr - 1, sum(1 for y in ys[1:-1] if cy >= y)))
        c = max(0, min(nc - 1, sum(1 for x in xs[1:-1] if cx >= x)))
        cell = first[id(owner[(r, c)])]
        cell.spans.append(s)
        if s.x0 < xs[cell.c] - TOL or s.x1_trim > xs[cell.c + cell.span] + TOL:
            crossing += 1
    filled = sum(1 for row in rows for c in row if c.spans)
    if filled < 2:
        return None
    if crossing > 0.25 * len(inside):
        stats["table-candidates-rejected-text-crosses-cells"] += 1
        return None

    _column_alignment(rows, xs, nc)

    # borders and shading per Word cell (its own row part)
    for row in rows:
        for cell in row:
            r, c, k = cell.r, cell.c, cell.c + cell.span
            sides = {
                "top": (H, ys[r], xs[c], xs[k]),
                "bottom": (H, ys[r + 1], xs[c], xs[k]),
                "left": (V, xs[c], ys[r], ys[r + 1]),
                "right": (V, xs[k], ys[r], ys[r + 1]),
            }
            for side, (es, pos, lo, hi) in sides.items():
                share, e = _cover(es, pos, lo, hi)
                cell.borders[side] = e.border if (e is not None and share >= COVER) else None
            for side, outer in (("left", c == 0), ("right", k == nc), ("top", r == 0), ("bottom", r == nr - 1)):
                if outer and side in strips:
                    cell.borders[side] = strips[side]
            best = _fill_at(local, xs[c], ys[r], xs[k], ys[r + 1])
            cell.shading = best.color if best else None

    t = GridTable(xs=xs, ys=ys, rows=rows, columns_from=columns_from)
    t.path_ids = {
        e.src
        for e in group
        if (e.o == "h" and ys[0] - TOL <= e.pos <= ys[-1] + TOL) or (e.o == "v" and e.a < ys[-1] - TOL and e.b > ys[0] + TOL)
    } | {f.src for f in local if f.y0 < ys[-1] - TOL and f.y1 > ys[0] + TOL}
    stats["table-strip-borders"] += len(strips)
    stats["table-gap-rules"] += len(gap_edges)
    shaded = [bool(c.shading) for c in rows[0]]
    if nr >= 3 and all(shaded) and any(not c.shading or c.shading != rows[0][0].shading for c in rows[1]):
        t.header_rows = 1
    stats["tables"] += 1
    stats["table-cells"] += sum(len(r) for r in rows)
    stats[f"tables-columns-from-{columns_from}"] += 1
    stats["table-merged-cells"] += sum(1 for row in rows for c in row if c.span > 1 or c.vmerge)
    if crossing:
        stats["table-text-crossing-cells"] += crossing
    return t


def _one_line(cell: TCell) -> bool:
    return bool(cell.spans) and max(s.baseline for s in cell.spans) - min(s.baseline for s in cell.spans) <= 0.3 * min(s.size for s in cell.spans)


def _column_alignment(rows: list[list[TCell]], xs: list[float], nc: int) -> None:
    """Right-aligned (numbers) or centred columns: the one-line cells of a
    column share their right edge or centre but not their left edge."""
    for c in range(nc):
        cells = [cell for row in rows for cell in row if cell.c == c and cell.span == 1 and _one_line(cell)]
        if len(cells) < 2:
            continue
        lefts = [min(s.x0 for s in cell.spans) - xs[c] for cell in cells]
        rights = [xs[c + 1] - max(s.x1_trim for s in cell.spans) for cell in cells]
        centers = [(min(s.x0 for s in cell.spans) + max(s.x1_trim for s in cell.spans)) / 2 - (xs[c] + xs[c + 1]) / 2 for cell in cells]
        # edges in PDFs are not exact (character spacing after the last glyph,
        # rounding): the shared edge varies much less than the other one
        size = statistics.median(s.size for cell in cells for s in cell.spans)
        spread = {k: max(v) - min(v) for k, v in (("left", lefts), ("right", rights), ("center", centers))}
        if spread["left"] <= 1.0:
            continue
        ok = [k for k in ("right", "center") if spread[k] <= 0.5 * size and spread[k] * 2 <= spread["left"]]
        if not ok:
            continue
        align = ok[0]  # right first: numeric columns
        for cell in cells:
            cell.align = align


def find_tables(paths: list[dict], clips: dict, spans: list, page_w: float, page_h: float, stats) -> tuple[list[GridTable], list]:
    """Tables on one page, and the spans that are not inside one."""
    edges, fills, under = page_edges(paths, clips, page_w, page_h)
    if not edges:
        return [], spans
    tables: list[GridTable] = []
    taken: set[int] = set()
    groups = sorted(_groups(edges), key=lambda g: -len(g))
    for g in groups:
        free = [s for s in spans if id(s) not in taken]
        t = _build(g, fills, under, free, stats)
        if t is None:
            continue
        # a group overlapping a table already found is not a second table
        if any(t.x0 < o.x1 and o.x0 < t.x1 and t.y0 < o.y1 and o.y0 < t.y1 for o in tables):
            continue
        tables.append(t)
        taken |= {id(s) for s in t.spans}
    return tables, [s for s in spans if id(s) not in taken]
