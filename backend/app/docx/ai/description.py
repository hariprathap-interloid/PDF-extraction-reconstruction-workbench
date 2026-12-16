"""The page description: the page's blocks by text piece id, checked and repaired.

Descriptions come from the model's regions (regions.py) or are given as JSON.
Every repair is a warning the user sees when reviewing the page:

- an id used twice keeps its first use;
- a piece the model left out goes into the block or column it lies in (by
  position), else becomes a text block of its own;
- table rows are padded to the same number of cells; empty rows, empty cells
  at the end of every row, and empty blocks are dropped;
- a columns block with one column becomes its blocks.

"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

LEAF = ("text", "table", "figure")
TYPES = (*LEAF, "columns")


@dataclass
class Warning_:
    message: str
    ids: list[str] = field(default_factory=list)

    def dump(self) -> dict:
        return {"message": self.message, "ids": self.ids}


def _ids(b: dict) -> list[str]:
    if b["type"] == "table":
        return [i for row in b["rows"] for cell in row for i in cell]
    if b["type"] == "columns":
        return [i for col in b["columns"] for x in col for i in _ids(x)]
    return list(b["ids"])


def block_ids(b: dict) -> list[str]:
    return _ids(b)


def parse(text: str) -> dict:
    """A description as JSON text."""
    try:
        d = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"The description is not valid JSON ({exc.msg} at character {exc.pos}).") from exc
    if not isinstance(d, dict) or not isinstance(d.get("blocks"), list):
        raise ValueError("The description has no 'blocks' list.")
    return d


def _clean_leaf(b, known: set[str], seen: set[str], warns: list[Warning_]) -> dict | None:
    if not isinstance(b, dict) or b.get("type") not in LEAF:
        warns.append(Warning_(f"Dropped a block of unknown type {b.get('type') if isinstance(b, dict) else type(b).__name__!r}."))
        return None

    def take(ids) -> list[str]:
        out = []
        for i in ids if isinstance(ids, list) else []:
            if not isinstance(i, str) or i not in known:
                warns.append(Warning_(f"Ignored unknown piece id {i!r}."))
            elif i in seen:
                warns.append(Warning_(f"Piece {i} was used twice; kept its first place.", [i]))
            else:
                seen.add(i)
                out.append(i)
        return out

    if b["type"] == "table":
        rows = [[take(cell) for cell in row] for row in b.get("rows") or [] if isinstance(row, list)]
        rows = [r for r in rows if any(r)]
        if not rows:
            return None
        nc = max(len(r) for r in rows)
        if any(len(r) != nc for r in rows):
            warns.append(Warning_(f"Table rows had different numbers of cells; padded to {nc}.", [i for r in rows for c in r for i in c][:1]))
        rows = [r + [[] for _ in range(nc - len(r))] for r in rows]
        while nc > 1 and all(not r[-1] for r in rows):
            rows = [r[:-1] for r in rows]
            nc -= 1
        hr = b.get("header_rows")
        hr = max(0, min(int(hr) if isinstance(hr, (int, float)) else 0, len(rows) - 1))
        return {"type": "table", "header_rows": hr, "rows": rows}
    ids = take(b.get("ids"))
    return {"type": b["type"], "ids": ids} if ids else None


def check(desc: dict, units: dict) -> tuple[dict, list[Warning_]]:
    """units: id -> prepare.Unit. Returns the repaired description and its warnings."""
    known = set(units)
    seen: set[str] = set()
    warns: list[Warning_] = []
    blocks: list[dict] = []
    for b in desc.get("blocks") or []:
        if isinstance(b, dict) and b.get("type") == "columns":
            cols = []
            for col in b.get("columns") or []:
                c = [x for x in (_clean_leaf(x, known, seen, warns) for x in (col if isinstance(col, list) else [])) if x]
                if c:
                    cols.append(c)
            if len(cols) == 1:
                blocks += cols[0]
            elif cols:
                blocks.append({"type": "columns", "columns": cols})
            continue
        x = _clean_leaf(b, known, seen, warns)
        if x:
            blocks.append(x)
    missing = [i for i in units if i not in seen]
    if missing:
        _place(blocks, missing, units)
        warns.append(Warning_(f"{len(missing)} text piece(s) the model left out were placed by position.", missing))
    return {"blocks": blocks}, warns


def _box(ids: list[str], units: dict) -> tuple[float, float, float, float] | None:
    us = [units[i] for i in ids if i in units]
    if not us:
        return None
    return min(u.x0 for u in us), min(u.y0 for u in us), max(u.x1 for u in us), max(u.y1 for u in us)


def _inside(u, box, tol: float = 3.0) -> bool:
    return box is not None and box[0] - tol <= (u.x0 + u.x1) / 2 <= box[2] + tol and box[1] - tol <= (u.y0 + u.y1) / 2 <= box[3] + tol


def _place(blocks: list[dict], missing: list[str], units: dict) -> None:
    """Missing pieces: into the text/figure block whose box holds them, else a new
    text block in the column whose box holds them, else a new top-level block."""
    for i in missing:
        u = units[i]
        done = False
        for b in blocks:
            leaves = [x for col in b["columns"] for x in col] if b["type"] == "columns" else [b]
            for x in leaves:
                if x["type"] in ("text", "figure") and _inside(u, _box(x["ids"], units)):
                    x["ids"].append(i)
                    x["ids"].sort(key=lambda k: (round(units[k].y0 / 2), units[k].x0))
                    done = True
                    break
            if done:
                break
            if b["type"] == "columns":
                for col in b["columns"]:
                    box = _box([k for x in col for k in _ids(x)], units)
                    if box is not None and box[0] - 3 <= u.x0 and u.x1 <= box[2] + 30 and box[1] - 30 <= u.y0 <= box[3] + 30:
                        col.append({"type": "text", "ids": [i]})
                        done = True
                        break
            if done:
                break
        if not done:
            blocks.append({"type": "text", "ids": [i]})


def outline(desc: dict, units: dict) -> list[dict]:
    """Each block's box (for the review overlay), nested like the description."""

    def one(b: dict) -> dict:
        if b["type"] == "columns":
            cols = [[one(x) for x in col] for col in b["columns"]]
            boxes = [x["box"] for col in cols for x in col if x["box"]]
            box = [min(x[0] for x in boxes), min(x[1] for x in boxes), max(x[2] for x in boxes), max(x[3] for x in boxes)] if boxes else None
            return {"type": "columns", "box": box, "columns": cols}
        box = _box(_ids(b), units)
        out = {"type": b["type"], "box": [round(v, 1) for v in box] if box else None, "ids": _ids(b)}
        if b["type"] == "table":
            out["rows"] = len(b["rows"])
            out["cols"] = len(b["rows"][0]) if b["rows"] else 0
            out["header_rows"] = b["header_rows"]
        return out

    return [one(b) for b in desc["blocks"]]
