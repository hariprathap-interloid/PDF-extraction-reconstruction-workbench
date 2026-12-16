"""AI planner: a checked page description (description.py) -> Word blocks.

The description says what the page is made of (text, tables, figures, columns,
in reading order); every position and size comes from the extraction, and the
blocks are laid out with the same measured Word rules as the rule engine
(layout.layout_flow, layout.layout_table, the region tables of layout_items):

- text: flowing paragraphs (layout_flow);
- table: a Word table whose rows and cells are the description's; the grid
  lines lie between the cells' text, snapped to drawn rules and fill sides
  nearby, and borders and shading come from those rules and fills
  (tables._cover / _fill_at), like a ruled table found by the rules;
- figure: a paragraph as tall as the figure; the figure's text becomes text
  boxes and its graphics are anchored to that paragraph, so the figure moves
  when what is above it grows (a table filled with more rows);
- columns: a borderless one-row layout table, one cell per column.

Floating objects are anchored to the innermost column cell holding them
(measured: inside a cell Word positions an object from the cell's left edge
plus its left border, and from the anchor paragraph's top), so they move with
the column's content. Pages without a description use the rules.
"""

from __future__ import annotations

import statistics
from collections import Counter
from dataclasses import dataclass, field

from .. import layout
from ..floats import EPS as _EPS
from ..model import Anchored, Cell, Paragraph, Section, Table, TextBox
from ..running import page_bands
from ..tables import COVER, TOL, GridTable, TCell, _column_alignment, _cover, _fill_at, page_edges

SNAP = 8.0  # points: a rule or fill side this close to a computed grid line is that line
PAD = 3.0  # points around a table's text when no rule or fill bounds it
HANG = 12.0  # points an object may reach outside a column cell and still belong to it


@dataclass
class Container:
    """Where floating objects can be anchored: the page body or a column cell."""

    x0: float
    x1: float
    y0: float
    y1: float
    origin: float  # page x from which Word measures an anchored object's offset
    paragraphs: list[Paragraph] = field(default_factory=list)
    depth: int = 0
    spans: list = field(default_factory=list)  # its text (to settle objects between two columns)


class AIPlanner:
    name = "ai"

    def __init__(self, descriptions: dict[int, dict], units: dict[int, dict]):
        """descriptions: page number -> checked description; units: page number ->
        {piece id: prepare.Unit}. Spans are matched by id (the same extraction)."""
        self.descriptions = descriptions
        self.units = units
        self._tables: dict[int, dict[int, GridTable]] = {}  # page -> id(table block) -> table
        self.stats: Counter = Counter()

    # ------------------------------------------------------------- tables

    def _spans_by_unit(self, pno: int, spans: list) -> dict[str, list]:
        """Piece id -> this build's spans (span ids are stable per extraction)."""
        by_sid: dict[str, list] = {}
        for s in spans:
            by_sid.setdefault(s.id, []).append(s)
        out: dict[str, list] = {}
        for uid, u in self.units.get(pno, {}).items():
            got = []
            for s0 in u.spans:
                cands = by_sid.get(s0.id) or []
                # several spans share an element id when one was split (marker, gap)
                m = next((s for s in cands if abs(s.x0 - s0.x0) < 0.01 and abs(s.baseline - s0.baseline) < 0.01), None)
                if m is not None:
                    got.append(m)
            out[uid] = got
        return out

    def tables(self, pi: int, page: dict, paths: list, clips: dict, spans: list, W: float, H: float, stats: Counter):
        pno = page["number"]
        desc = self.descriptions.get(pno)
        if desc is None:
            return layout.find_tables(paths, clips, spans, W, H, stats)
        su = self._spans_by_unit(pno, spans)
        edges, fills, _ = page_edges(paths, clips, W, H)
        found: dict[int, GridTable] = {}
        taken: set[int] = set()
        for b in _leaves(desc["blocks"]):
            if b["type"] != "table":
                continue
            rows = [[[s for i in cell for s in su.get(i, [])] for cell in row] for row in b["rows"]]
            t = build_table(rows, b["header_rows"], edges, fills)
            if t is None:
                continue
            found[id(b)] = t
            taken |= {id(s) for s in t.spans}
            stats["ai-tables"] += 1
        self._tables[pno] = found
        return list(found.values()), [s for s in spans if id(s) not in taken]

    # ------------------------------------------------------------ section

    def section(self, page: dict, running, pi: int, spans: list, tables: list, floats: list, stats: Counter, kept: Counter) -> Section:
        pno = page["number"]
        desc = self.descriptions.get(pno)
        if desc is None:
            return layout._running_section(page, running, pi, spans, tables, floats, stats, kept)
        su = self._spans_by_unit(pno, spans)
        band_ids = {id(s) for b in page_bands(running, pi, spans) for s in b.spans}
        containers: list[Container] = []
        figures: list[tuple[Paragraph, list]] = []  # (figure paragraph, its text spans)
        page_spans = spans

        def build(page_: dict, items: list, st: Counter, frame=None) -> Section:
            body = {id(s) for s in items if not isinstance(s, GridTable)}
            plan = _resolve(desc["blocks"], su, self._tables.get(pno, {}), body)
            # text the rules kept in the body (a header band not clear of it) and
            # anything not in the description: its own text block, by position
            used = {id(s) for s in _plan_spans(plan)}
            loose = [s for s in items if not isinstance(s, GridTable) and id(s) not in used]
            if loose:
                plan.append(("text", loose))
                st["ai-loose-spans"] += len(loose)
            containers.clear()
            figures.clear()
            return _build_section(page_, plan, st, frame or [], floats, containers, figures)

        def anchor_body(section: Section, objs: list) -> None:
            from .prepare import page_units

            for para, fspans in figures:
                for u in page_units(fspans):
                    objs.append(_text_box(u.spans, st=stats))
            _anchor_nested(section, containers, objs)

        return layout._running_section(page, running, pi, spans, tables, floats, stats, kept, build=build, anchor_body=anchor_body)


def _leaves(blocks: list[dict]):
    for b in blocks:
        if b["type"] == "columns":
            for col in b["columns"]:
                yield from col
        else:
            yield b


# ------------------------------------------------------------------ tables


def _snap(v: float, cands: list[float], lo: float, hi: float) -> float:
    near = [c for c in cands if lo <= c <= hi]
    return min(near, key=lambda c: abs(c - v)) if near else v


def build_table(rows: list[list[list]], header_rows: int, edges: list, fills: list) -> GridTable | None:
    """rows: per row, per cell, the cell's spans."""
    rows = [r for r in rows if any(r)]
    if not rows:
        return None
    nr, nc = len(rows), max(len(r) for r in rows)
    rows = [r + [[] for _ in range(nc - len(r))] for r in rows]

    def top(s):
        return s.baseline - s.ascent()

    def bottom(s):
        return s.baseline + s.descent()

    all_spans = [s for r in rows for c in r for s in c]
    if not all_spans:
        return None
    H = [e for e in edges if e.o == "h"]
    V = [e for e in edges if e.o == "v"]
    x_lo, x_hi = min(s.x0 for s in all_spans), max(s.x1_trim for s in all_spans)
    y_lo, y_hi = min(top(s) for s in all_spans), max(bottom(s) for s in all_spans)
    hpos = [e.pos for e in H if e.a <= x_hi and e.b >= x_lo]
    vpos = [e.pos for e in V if e.a <= y_hi and e.b >= y_lo]

    # column lines: between the columns' text, on a rule or fill side if one is near
    xs = [_snap(x_lo - PAD, vpos, x_lo - SNAP - PAD, x_lo)]
    for c in range(1, nc):
        left = [s.x1_trim for r in rows for s in r[c - 1]]
        right = [s.x0 for r in rows for s in r[c]]
        if not left or not right:
            a = max(left) if left else (min(right) - 2 * PAD if right else xs[-1] + 1)
            b = min(right) if right else a + 2 * PAD
        else:
            a, b = max(left), min(right)
        m = (a + b) / 2 if b > a else (statistics.median(left) + statistics.median(right)) / 2
        lo, hi = (a, b) if b > a else (m - PAD, m + PAD)
        xs.append(max(xs[-1] + 1, _snap(m, vpos, lo, hi)))
    xs.append(max(xs[-1] + 1, _snap(x_hi + PAD, vpos, x_hi, x_hi + SNAP + PAD)))

    # row lines likewise
    tops = [min((top(s) for c in r for s in c), default=None) for r in rows]
    bots = [max((bottom(s) for c in r for s in c), default=None) for r in rows]
    gaps = [tops[r] - bots[r - 1] for r in range(1, nr) if tops[r] is not None and bots[r - 1] is not None and tops[r] > bots[r - 1]]
    half = min(PAD, statistics.median(gaps) / 2) if gaps else PAD
    ys = [_snap(y_lo - half, hpos, y_lo - SNAP - half, y_lo)]
    for r in range(1, nr):
        a, b = bots[r - 1], tops[r]
        if a is None or b is None:
            ys.append(ys[-1] + 1)
            continue
        m = (a + b) / 2
        lo, hi = (a, b) if b > a else (m - 1, m + 1)
        ys.append(max(ys[-1] + 1, _snap(m, hpos, lo, hi)))
    ys.append(max(ys[-1] + 1, _snap(y_hi + half, hpos, y_hi, y_hi + SNAP + half)))

    cells: list[list[TCell]] = []
    for r, row in enumerate(rows):
        out = []
        for c, sp in enumerate(row):
            tc = TCell(r, c, 1, spans=list(sp))
            sides = {
                "top": (H, ys[r], xs[c], xs[c + 1]),
                "bottom": (H, ys[r + 1], xs[c], xs[c + 1]),
                "left": (V, xs[c], ys[r], ys[r + 1]),
                "right": (V, xs[c + 1], ys[r], ys[r + 1]),
            }
            for side, (es, pos, lo, hi) in sides.items():
                share, e = _cover(es, pos, lo, hi)
                tc.borders[side] = e.border if (e is not None and share >= COVER) else None
            f = _fill_at(fills, xs[c], ys[r], xs[c + 1], ys[r + 1])
            tc.shading = f.color if f else None
            out.append(tc)
        cells.append(out)
    _column_alignment(cells, xs, nc)
    t = GridTable(xs=xs, ys=ys, rows=cells, columns_from="ai", header_rows=header_rows)
    x0, y0, x1, y1 = xs[0], ys[0], xs[-1], ys[-1]
    # the rules and fills the table's borders and shading stand for are not written again
    t.path_ids = {e.src for e in edges if e.border is not None and _within(e, x0, y0, x1, y1)} | {
        f.src for f in fills if f.x0 >= x0 - TOL and f.x1 <= x1 + TOL and f.y0 >= y0 - TOL and f.y1 <= y1 + TOL
    }
    return t


def _within(e, x0, y0, x1, y1) -> bool:
    if e.o == "h":
        return y0 - TOL <= e.pos <= y1 + TOL and e.a >= x0 - TOL and e.b <= x1 + TOL
    return x0 - TOL <= e.pos <= x1 + TOL and e.a >= y0 - TOL and e.b <= y1 + TOL


# ------------------------------------------------------------------ layout


def _resolve(blocks: list[dict], su: dict[str, list], tables: dict[int, GridTable], body: set[int]) -> list:
    """Description blocks -> ('text', spans) | ('table', GridTable) |
    ('figure', spans) | ('columns', [[...], ...]), keeping only body spans."""
    out = []
    for b in blocks:
        if b["type"] == "columns":
            cols = [_resolve(col, su, tables, body) for col in b["columns"]]
            cols = [c for c in cols if c]
            if len(cols) == 1:
                out += cols[0]
            elif cols:
                out.append(("columns", cols))
        elif b["type"] == "table":
            t = tables.get(id(b))
            if t is not None:
                out.append(("table", t))
        else:
            sp = [s for i in b["ids"] for s in su.get(i, []) if id(s) in body]
            if sp:
                out.append((b["type"], sp))
    return out


def _plan_spans(plan: list):
    for kind, x in plan:
        if kind == "columns":
            for col in x:
                yield from _plan_spans(col)
        elif kind == "table":
            yield from x.spans
        else:
            yield from x


def _extent(item) -> tuple[float, float, float, float]:
    kind, x = item
    if kind == "table":
        return x.x0, x.y0, x.x1, x.y1
    if kind == "columns":
        es = [_extent(i) for col in x for i in col]
        return min(e[0] for e in es), min(e[1] for e in es), max(e[2] for e in es), max(e[3] for e in es)
    return (
        min(s.x0 for s in x),
        min(s.baseline - s.ascent() for s in x),
        max(s.x1_trim for s in x),
        max(s.baseline + s.descent() for s in x),
    )


def _figure_band(spans: list, floats: list, x0: float, x1: float) -> tuple[float, float]:
    """The figure's height: its text, grown by the graphics in its column that
    overlap it (bars, axes)."""
    top = min(s.baseline - s.ascent() for s in spans)
    bot = max(s.baseline + s.descent() for s in spans)
    for _ in range(2):
        for o in floats:
            if isinstance(o, TextBox):
                continue
            if o.x >= x0 - HANG and o.x + o.w <= x1 + HANG and o.y < bot and o.y + o.h > top and o.h < 600:
                top, bot = min(top, o.y), max(bot, o.y + o.h)
    return top, bot


def _layout_plan(plan: list, left: float, right: float, y0: float | None, st: Counter, floats: list, cont: Container, containers: list, figures: list, depth: int = 0):
    """Lay out plan items top to bottom (by their top edge: reading order within
    a column is top to bottom). Returns (blocks, start, end)."""
    items = sorted(plan, key=lambda it: _extent(it)[1])
    if [id(i) for i in items] != [id(i) for i in plan]:
        st["ai-blocks-reordered"] += 1
    blocks: list = []
    cur, start = y0, y0
    for kind, x in items:
        if kind == "text":
            b, s0, end = layout.layout_flow(x, left, right, cur, st)
        elif kind == "table":
            b, s0, end = layout.layout_table(x, left, cur, st)
        elif kind == "figure":
            ftop, fbot = _figure_band(x, floats, left, right)
            b = []
            if cur is None:
                cur = ftop - layout.SPACER
            sp, used = layout._gap_spacer(ftop - cur)
            sp.y = cur
            b.append(sp)
            fp = Paragraph(runs=[], line=max(layout.MIN_SPACER, round((fbot - ftop) * 20) / 20), y=cur + used, source_ids=sorted({s.id for s in x}))
            b.append(fp)
            figures.append((fp, x))
            s0, end = cur, cur + used + fp.line
            st["ai-figures"] += 1
        else:  # columns
            b, s0, end = _layout_columns(x, left, right, cur, st, floats, containers, figures, depth)
        if start is None:
            start = s0
        blocks += b
        cont.paragraphs += [p for p in b if isinstance(p, Paragraph)]
        cont.spans += list(_plan_spans([(kind, x)]))
        cur = end
    return blocks, (start if start is not None else 0.0), (cur if cur is not None else 0.0)


def _layout_columns(cols: list, left: float, right: float, cur, st: Counter, floats: list, containers: list, figures: list, depth: int):
    """Side by side: a borderless one-row table (as layout_items does for regions)."""
    x0s = [min(_extent(i)[0] for i in col) for col in cols]
    order = sorted(range(len(cols)), key=lambda k: x0s[k])
    cols, x0s = [cols[k] for k in order], [x0s[k] for k in order]
    x0s[0] = max(left, min(x0s[0], x0s[0]))
    rights = x0s[1:] + [max(max(_extent(i)[2] for i in cols[-1]) + 2 * layout.SLACK, right)]
    # pass 1: where each column's content starts
    tops = []
    for col, a, b in zip(cols, x0s, rights):
        _, s0, _ = _layout_plan(col, a, b, None, Counter(), floats, Container(a, b, 0, 0, a), [], [], depth + 1)
        tops.append(s0)
    band_top = min(tops)
    blocks: list = []
    if cur is None:
        cur = band_top - layout.SPACER
    start = cur
    sp, used = layout._gap_spacer(band_top - cur)
    sp.y = cur
    blocks.append(sp)
    content_top = cur + used
    cells, ends, mine = [], [], []
    for col, a, b in zip(cols, x0s, rights):
        c = Container(a, b, content_top, content_top, a, depth=depth + 1)
        bl, _, end = _layout_plan(col, a, b, content_top, st, floats, c, containers, figures, depth + 1)
        if not bl:
            bl.append(layout._spacer())
            end += layout.SPACER
        elif isinstance(bl[-1], Table):
            bl.append(layout._spacer())
        c.y1 = end
        mine.append(c)
        cells.append(Cell(width=b - a, blocks=bl))
        ends.append(end)
    for c in mine:
        c.y1 = max(ends)
    containers += mine
    blocks.append(Table(widths=[c.width for c in cells], rows=[cells], indent=x0s[0] - left))
    st["layout-tables"] += 1
    st["ai-columns"] += 1
    return blocks, start, max(ends)


def _build_section(page: dict, plan: list, st: Counter, frame: list, floats: list, containers: list, figures: list) -> Section:
    x0b, y0b, x1b, y1b = page["cropbox"]
    width, height = x1b - x0b, y1b - y0b
    spans = list(_plan_spans(plan))
    if not plan or not spans:
        return Section(page["number"], width, height, 36, 36, 36, 36, [Paragraph(runs=[], line=12, y=36.0)])
    edge = [*spans, *frame]
    xs0 = [_extent(it)[0] for it in plan]
    margin_l = max(0.0, min([s.x0 for s in edge] + xs0))
    xs1 = [_extent(it)[2] for it in plan]
    margin_r = max(0.0, width - max([s.x1 for s in edge] + xs1) - 2 * layout.SLACK)
    root = Container(0.0, width, 0.0, height, margin_l)
    blocks, start, end = _layout_plan(plan, margin_l, width - margin_r, None, st, floats, root, containers, figures)
    if isinstance(blocks[-1], Table):
        blocks.append(layout._spacer())
        blocks[-1].y = end
        end += layout.SPACER
    containers.insert(0, root)
    margin_t = max(0.0, start)
    margin_b = max(0.0, min(36.0, height - end - 4.0))
    return Section(page["number"], width, height, margin_t, margin_b, margin_l, margin_r, blocks)


def _text_box(spans: list, st: Counter) -> TextBox:
    """A figure's label where it is: an unrotated text box exactly as wide as its text."""
    x0 = min(s.x0 for s in spans)
    x1 = max(s.x1_trim for s in spans)
    paras, top, bottom = layout.layout_flow(spans, x0, x1 + 2 * layout.SLACK, None, Counter())
    st["ai-figure-labels"] += 1
    return TextBox(
        x=x0,
        y=top,
        w=x1 + 2 * layout.SLACK - x0,
        h=bottom - top,
        rotation=0.0,
        paragraphs=[p for p in paras if isinstance(p, Paragraph)],
        seq=10**6 + min(s.seq for s in spans),  # above the figure's graphics
        source_ids=sorted({s.id for s in spans}),
    )


def _distance(o, spans: list) -> float:
    if not spans:
        return float("inf")
    best = float("inf")
    for s in spans:
        dx = max(0.0, s.x0 - (o.x + o.w), o.x - s.x1_trim)
        dy = max(0.0, (s.baseline - s.ascent()) - (o.y + o.h), o.y - (s.baseline + s.descent()))
        best = min(best, dx + dy)
    return best


def _anchor_nested(section: Section, containers: list[Container], objs: list) -> None:
    """Each object to the innermost container holding it, on the last paragraph
    at or above its top there."""
    if not containers:
        from ..floats import anchor

        anchor(section, objs)
        return
    root = containers[0]
    root.origin = section.margin_left
    for o in sorted(objs, key=lambda o: o.seq):
        fits = [c for c in containers[1:] if o.x >= c.x0 - HANG and o.x + o.w <= c.x1 + HANG and c.y0 - TOL <= o.y <= c.y1 + TOL]
        best = root
        if fits:
            deepest = max(c.depth for c in fits)
            # an object on the line between two columns (an accent bar, a frame)
            # belongs to the column whose text is nearest
            best = min((c for c in fits if c.depth == deepest), key=lambda c: _distance(o, c.spans))
        paras = [p for p in best.paragraphs if p.y is not None] or [p for p in root.paragraphs if p.y is not None]
        if best is not root and not paras:
            best = root
            paras = [p for p in root.paragraphs if p.y is not None]
        if not paras:
            continue
        host = paras[0]
        for p in paras:
            if p.y <= o.y + _EPS:
                host = p
            else:
                break
        host.floats.append(Anchored(o, o.x - best.origin, o.y - host.y))
