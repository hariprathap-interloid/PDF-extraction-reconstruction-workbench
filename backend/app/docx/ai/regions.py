"""The model's layout regions -> a page description (description.py).

Local vision models (Qwen-VL) are trained to find layout regions: a type and a
box per region. That is all they are asked for; the rest is decided here from
the extraction, so a box that is a few points off changes nothing:

- each text piece goes to the smallest text/heading/table/chart box holding
  its centre (else to the nearest box within NEAR points, else a text block
  of its own: reported);
- header/footer boxes are ignored (running text is placed by the rules) and
  card/tile boxes only group what lies inside them;
- a table's rows and columns are the drawn rules and fill sides inside it
  that cut through no text (cell fills, row rules), else the gaps between its
  lines and the gutters between its text;
- blocks side by side (overlapping vertically, apart horizontally) become
  columns (``arrange``), so the model never has to describe nesting.

The user's corrections in the review are region edits too: the description
is derived again from the edited regions, without the model.
"""

from __future__ import annotations

import json
import re
import statistics
from dataclasses import dataclass

LABELS = ("title", "heading", "text", "list", "table", "chart", "figure", "card", "tile", "header", "footer")
LEAF_OF = {"title": "text", "heading": "text", "text": "text", "list": "text", "table": "table", "chart": "figure", "figure": "figure"}
GROUPS = ("card", "tile")
NEAR = 24.0  # points: a piece outside every box joins the nearest box this close
TOL = 1.5  # points: rules / fill sides this close are one line


@dataclass
class Region:
    label: str
    box: list[float]  # x0, y0, x1, y1 in page points
    source: str = "model"  # model | user

    def dump(self) -> dict:
        return {"label": self.label, "box": [round(v, 1) for v in self.box], "source": self.source}


_NUM = r"-?\d+(?:\.\d+)?"
_LINE = re.compile(rf"([a-z_]+)\W+({_NUM})\D+({_NUM})\D+({_NUM})\D+({_NUM})", re.I)


def parse_regions(text: str, width: float, height: float, scale: str = "norm1000", img_w: int = 0, img_h: int = 0) -> list[Region]:
    """The model's answer: Qwen grounding JSON ({"bbox_2d": [...], "label": ...})
    or one '<label> x0 y0 x1 y1' per line (lenient). scale: norm1000 (Qwen3-VL:
    0..1000 of the image) or pixels (Qwen2.5-VL: pixels of the image sent)."""
    items: list[tuple[str, list[float]]] = []
    body = text.strip()
    m = re.search(r"\[.*\]", body, re.S)
    if m:
        try:
            arr = json.loads(m.group(0))
            for it in arr if isinstance(arr, list) else []:
                if isinstance(it, dict):
                    b = it.get("bbox_2d") or it.get("bbox") or it.get("box")
                    lab = str(it.get("label") or it.get("type") or "text")
                    if isinstance(b, list) and len(b) == 4 and all(isinstance(v, (int, float)) for v in b):
                        items.append((lab, [float(v) for v in b]))
        except json.JSONDecodeError:
            items = []
    if not items:
        # partial JSON (cut off) or a line format: label then four numbers
        for mm in re.finditer(r'"bbox_2d"\s*:\s*\[\s*(' + _NUM + r")\s*,\s*(" + _NUM + r")\s*,\s*(" + _NUM + r")\s*,\s*(" + _NUM + r')\s*\]\s*,\s*"label"\s*:\s*"([^"]+)"', body):
            items.append((mm.group(5), [float(mm.group(k)) for k in range(1, 5)]))
        if not items:
            for line in body.splitlines():
                mm = _LINE.search(line)
                if mm:
                    items.append((mm.group(1), [float(mm.group(k)) for k in range(2, 6)]))
    out = []
    for lab, b in items:
        lab = lab.strip().lower().replace(" ", "_")
        lab = {"paragraph": "text", "caption": "text", "section_header": "heading", "page_header": "header", "page_footer": "footer", "picture": "figure", "image": "figure", "diagram": "figure", "graph": "chart", "plot": "chart", "box": "card", "panel": "card", "stat": "tile", "tiles": "tile", "list_item": "list", "formula": "text"}.get(lab, lab)
        if lab not in LABELS:
            lab = "text"
        if scale == "pixels" and img_w and img_h:
            sx, sy = width / img_w, height / img_h
        else:
            sx, sy = width / 1000.0, height / 1000.0
        x0, y0, x1, y1 = b[0] * sx, b[1] * sy, b[2] * sx, b[3] * sy
        x0, x1 = sorted((x0, x1))
        y0, y1 = sorted((y0, y1))
        if x1 - x0 > 0.5 and y1 - y0 > 0.5:
            out.append(Region(lab, [x0, y0, x1, y1]))
    return out


def _center(u) -> tuple[float, float]:
    return (u.x0 + u.x1) / 2, (u.y0 + u.y1) / 2


def _contains(box, p, tol: float = 0.0) -> bool:
    return box[0] - tol <= p[0] <= box[2] + tol and box[1] - tol <= p[1] <= box[3] + tol


def _dist(box, u) -> float:
    dx = max(0.0, box[0] - u.x1, u.x0 - box[2])
    dy = max(0.0, box[1] - u.y1, u.y0 - box[3])
    return dx + dy


def _area(box) -> float:
    return max(0.0, box[2] - box[0]) * max(0.0, box[3] - box[1])


def _ubox(us) -> list[float]:
    return [min(u.x0 for u in us), min(u.y0 for u in us), max(u.x1 for u in us), max(u.y1 for u in us)]


def _order(us) -> list:
    return sorted(us, key=lambda u: (round(u.y0 / 2), u.x0))


def to_description(regions: list[Region], units: list, edges: list | None = None) -> tuple[dict, list[dict]]:
    """regions in page points; units: prepare.Unit list; edges: tables.Edge list
    of the page (rules and fill sides) for table grids. Returns the description
    and warnings ({message, ids})."""
    warns: list[dict] = []
    leaves = [r for r in regions if r.label in LEAF_OF]
    groups = [r for r in regions if r.label in GROUPS]
    assigned: dict[int, list] = {i: [] for i in range(len(leaves))}
    loose: list = []
    holders_of: dict[str, list[int]] = {}
    for u in units:
        c = _center(u)
        holders = sorted((i for i, r in enumerate(leaves) if _contains(r.box, c)), key=lambda i: _area(leaves[i].box))
        if holders:
            holders_of[u.id] = holders
            assigned[holders[0]].append(u)
            continue
        near = sorted(range(len(leaves)), key=lambda i: _dist(leaves[i].box, u))
        if near and _dist(leaves[near[0]].box, u) <= NEAR and not any(_contains(g.box, c) and not _contains(g.box, _center_box(leaves[near[0]].box)) for g in groups):
            assigned[near[0]].append(u)
        else:
            loose.append(u)
    # a title/heading box holds text set like its first line; other pieces in it
    # (a chart's value next to its title) go to the next box holding them
    for i, r in enumerate(leaves):
        if r.label not in ("title", "heading") or len(assigned[i]) < 2:
            continue
        lead = _order(assigned[i])[0]
        for u in list(assigned[i]):
            if u is lead or (abs(u.size - lead.size) <= 0.1 * lead.size and u.bold == lead.bold):
                continue
            nxt = [k for k in holders_of.get(u.id, []) if k != i]
            if nxt:
                assigned[i].remove(u)
                assigned[nxt[0]].append(u)
    blocks: list[tuple[dict, list[float]]] = []  # (leaf block, content box)
    for i, r in enumerate(leaves):
        us = assigned[i]
        if not us:
            continue
        kind = LEAF_OF[r.label]
        if kind == "table":
            title = _table_title(us)
            if title:
                blocks.append(({"type": "text", "ids": [u.id for u in _order(title)]}, _ubox(title)))
                us = [u for u in us if u not in title]
                if not us:
                    continue
            rows = table_grid(us, edges or [])
            if rows is None or len(rows) < 1 or max(len(x) for x in rows) < 2 and len(rows) < 2:
                blocks.append(({"type": "text", "ids": [u.id for u in _order(us)]}, _ubox(us)))
                warns.append({"message": "A table region has no rows and columns in it; written as text.", "ids": [u.id for u in us]})
                continue
            hr = 1 if _header_row(rows) else 0
            blocks.append(({"type": "table", "header_rows": hr, "rows": [[[u.id for u in _order(c)] for c in row] for row in rows]}, _ubox(us)))
        else:
            blocks.append(({"type": kind, "ids": [u.id for u in _order(us)]}, _ubox(us)))
    # pieces in no region: grouped with their neighbours on the same lines in the same card
    for grp in _loose_groups(loose, groups):
        blocks.append(({"type": "text", "ids": [u.id for u in _order(grp)]}, _ubox(grp)))
    outside = [u for u in loose if not any(_contains(g.box, _center(u)) for g in groups)]
    if outside:
        warns.append({"message": f"{len(outside)} text piece(s) are in no region; written as text where they are. Draw a region around them if they belong to a table or chart.", "ids": [u.id for u in outside]})
    return {"blocks": arrange(blocks)}, warns


def _center_box(b) -> tuple[float, float]:
    return (b[0] + b[2]) / 2, (b[1] + b[3]) / 2


def _loose_groups(loose: list, groups: list[Region]) -> list[list]:
    """Loose pieces: one text block per card they lie in, else per piece run
    that follows on (lines a line apart, overlapping horizontally)."""
    out: list[list] = []
    by_card: dict[int, list] = {}
    rest = []
    for u in loose:
        holders = [i for i, g in enumerate(groups) if _contains(g.box, _center(u))]
        if holders:
            by_card.setdefault(min(holders, key=lambda i: _area(groups[i].box)), []).append(u)
        else:
            rest.append(u)
    out += list(by_card.values())
    for u in _order(rest):
        for g in out:
            last = g[-1]
            if g in by_card.values():
                continue
            if 0 <= u.y0 - last.y1 <= 1.2 * u.size and u.x0 < last.x1 and last.x0 < u.x1:
                g.append(u)
                break
        else:
            out.append([u])
    return out


# ------------------------------------------------------------------- tables


def _table_title(us: list) -> list:
    """A table box that takes in the table's title: the top line, when it is one
    piece set apart (bold or larger) from the rest, is the title."""
    top = _order(us)[0]
    line = [u for u in us if u.y0 < top.y1 - 0.3 * top.size]
    rest = [u for u in us if u not in line]
    if len(line) != 1 or len(rest) < 2:
        return []
    med = statistics.median(u.size for u in rest)
    if top.size > 1.1 * med or (top.bold and not any(u.bold for u in rest)):
        return line
    return []


def _lines(pos: list[float]) -> list[float]:
    out: list[list[float]] = []
    for v in sorted(pos):
        if out and v - out[-1][-1] <= TOL:
            out[-1].append(v)
        else:
            out.append([v])
    return [statistics.fmean(c) for c in out]


def table_grid(us: list, edges: list) -> list[list[list]] | None:
    """Rows of cells (each a list of units) for the pieces of one table region."""
    box = _ubox(us)
    pad = 2.0
    # horizontal lines inside the table that cut through no piece
    hs = [e.pos for e in edges if e.o == "h" and box[1] + pad < e.pos < box[3] - pad and e.a < box[2] and e.b > box[0]]
    ys = [y for y in _lines(hs) if not any(u.y0 + 0.5 < y < u.y1 - 0.5 for u in us)]
    if not ys:
        ys = _line_gaps(us)
    vs = [e.pos for e in edges if e.o == "v" and box[0] + pad < e.pos < box[2] - pad and e.a < box[3] and e.b > box[1]]
    xs = [x for x in _lines(vs) if not any(u.x0 + 0.5 < x < u.x1 - 0.5 for u in us)]
    if not xs:
        xs = _gutters(us)
    rows: list[list[list]] = [[[] for _ in range(len(xs) + 1)] for _ in range(len(ys) + 1)]
    for u in us:
        cx, cy = _center(u)
        r = sum(1 for y in ys if cy > y)
        c = sum(1 for x in xs if cx > x)
        rows[r][c].append(u)
    rows = [row for row in rows if any(row)]
    if not rows:
        return None
    keep = [c for c in range(len(rows[0])) if any(row[c] for row in rows)]
    return [[row[c] for c in keep] for row in rows]


def _line_gaps(us: list) -> list[float]:
    """Row lines between text lines (pieces overlapping vertically form a line)."""
    lines: list[list] = []
    for u in sorted(us, key=lambda u: u.y0):
        if lines and u.y0 < max(v.y1 for v in lines[-1]) - 0.3 * u.size:
            lines[-1].append(u)
        else:
            lines.append([u])
    return [(max(v.y1 for v in a) + min(v.y0 for v in b)) / 2 for a, b in zip(lines, lines[1:])]


def _gutters(us: list) -> list[float]:
    """Column lines in the gaps no piece crosses (at least half a text size wide)."""
    size = statistics.median(u.size for u in us)
    iv = sorted((u.x0, u.x1) for u in us)
    out = []
    end = iv[0][1]
    for a, b in iv[1:]:
        if a - end >= 0.5 * size:
            out.append((end + a) / 2)
        end = max(end, b)
    return out


def _header_row(rows: list[list[list]]) -> bool:
    """The first row is column headings: every cell holds one short piece, set
    apart from the next row by size, boldness or capitals."""
    if len(rows) < 3:
        return False
    first = [u for c in rows[0] for u in c]
    second = [u for c in rows[1] for u in c]
    if len(first) < 2 or any(len(c) > 1 for c in rows[0]) or not second:
        return False
    caps = all(u.text.upper() == u.text and any(ch.isalpha() for ch in u.text) for u in first)
    caps2 = all(u.text.upper() == u.text and any(ch.isalpha() for ch in u.text) for u in second)
    size = statistics.median(u.size for u in first) < 0.95 * statistics.median(u.size for u in second)
    bold = all(u.bold for u in first) and not all(u.bold for u in second)
    return (caps and not caps2) or size or bold


# ------------------------------------------------------------------ columns


def arrange(blocks: list[tuple[dict, list[float]]]) -> list[dict]:
    """Leaf blocks with their boxes -> description blocks: blocks that overlap
    vertically but not horizontally are side by side and become columns."""
    items = sorted(blocks, key=lambda b: (b[1][1], b[1][0]))
    bands: list[list] = []
    i = 0
    while i < len(items):
        band = [items[i]]
        y1 = items[i][1][3]
        j = i + 1
        while j < len(items):
            b = items[j][1]
            # in the band when it starts above the band's bottom, beside some member
            if b[1] < y1 - 0.5 and any(b[0] >= m[1][2] - 0.5 or b[2] <= m[1][0] + 0.5 for m in band if _vover(m[1], b)):
                band.append(items[j])
                y1 = max(y1, b[3])
                j += 1
            else:
                break
        i = j
        bands.append(band)
    # consecutive bands whose columns line up are one columns block (a two-column
    # section broken by headings at different heights, or a line in one column)
    merged: list[list] = []
    for band in bands:
        if merged and _continues(_columns(merged[-1]), _columns(band)):
            merged[-1] = merged[-1] + band
        else:
            merged.append(band)
    out: list[dict] = []
    for band in merged:
        cols = _columns(band)
        if len(cols) == 1:
            out += [b for b, _ in sorted(band, key=lambda x: (x[1][1], x[1][0]))]
            continue
        columns = []
        for col in cols:
            col = sorted(col, key=lambda x: (x[1][1], x[1][0]))
            leaves = []
            k = 0
            while k < len(col):
                # side by side inside a column: one borderless row of cells
                row = [col[k]]
                while k + 1 < len(col) and _vover(col[k + 1][1], row[-1][1]) and (col[k + 1][1][0] >= row[-1][1][2] - 0.5 or col[k + 1][1][2] <= row[-1][1][0] + 0.5):
                    k += 1
                    row.append(col[k])
                if len(row) > 1 and all(b["type"] == "text" for b, _ in row):
                    row.sort(key=lambda x: x[1][0])
                    leaves.append({"type": "table", "header_rows": 0, "rows": [[b["ids"] for b, _ in row]]})
                else:
                    leaves += [b for b, _ in row]
                k += 1
            columns.append(leaves)
        out.append({"type": "columns", "columns": columns})
    return out


def _span(col) -> tuple[float, float]:
    return min(b[1][0] for b in col), max(b[1][2] for b in col)


def _continues(a: list[list], b: list[list]) -> bool:
    """Band b continues the columns of band a: one has at least two columns, and
    every column of each overlaps exactly one column of the other (a heading
    over each card, a line in one column), in the same order."""
    if max(len(a), len(b)) < 2 or not (len(a) == len(b) or min(len(a), len(b)) == 1):
        return False
    sa, sb = [_span(c) for c in a], [_span(c) for c in b]

    def hits(x, spans) -> list[int]:
        return [k for k, y in enumerate(spans) if min(x[1], y[1]) - max(x[0], y[0]) > 0.5]

    ha, hb = [hits(x, sb) for x in sa], [hits(x, sa) for x in sb]
    if len(a) == len(b):
        return all(h == [k] for k, h in enumerate(ha)) and all(h == [k] for k, h in enumerate(hb))
    return all(len(h) == 1 for h in hb) and all(len(h) <= 1 for h in ha)


def _vover(a, b) -> bool:
    ov = min(a[3], b[3]) - max(a[1], b[1])
    return ov > 0.3 * min(a[3] - a[1], b[3] - b[1])


def _columns(band: list[tuple[dict, list[float]]]) -> list[list]:
    """Blocks of a band grouped into columns: blocks that overlap horizontally
    share a column (connected components), left to right."""
    n = len(band)
    parent = list(range(n))

    def find(k: int) -> int:
        while parent[k] != k:
            parent[k] = parent[parent[k]]
            k = parent[k]
        return k

    for a in range(n):
        for b in range(a + 1, n):
            A, B = band[a][1], band[b][1]
            if min(A[2], B[2]) - max(A[0], B[0]) > 0.5:
                parent[find(a)] = find(b)
    comps: dict[int, list] = {}
    for k in range(n):
        comps.setdefault(find(k), []).append(band[k])
    return sorted(comps.values(), key=lambda c: min(b[1][0] for b in c))
