"""Binding template fields to API data: paths, display formats and suggestions.

A field's ``path`` points into the API response (``property.address.street``,
``comparable_sales[0].price``); it may also be a pattern of several paths,
``"{property.address.city}, {property.address.state}"``, each optionally with its
own format (``{valuation.as_is_value|currency}``). A ``table_row`` field's path is
an array of objects and its columns' paths are relative to one item.

``suggest`` proposes bindings by formatting every value of a sample response in
every applicable format and matching it against the extracted text spans.
"""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import date
from typing import Any

FORMATS = [
    "text", "number", "number1", "number2", "currency", "currency2", "percent", "percent1", "percent2",
    "date", "date_short", "date_us",
]
_PATH = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)|\[(\d+)\]")
_PLACEHOLDER = re.compile(r"\{([^{}|]+)(?:\|([a-z0-9_]+))?\}")
_ISO_DATE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
MISSING = object()


def resolve(data: Any, path: str) -> Any:
    """The value at path (dots and [n]); MISSING when a step does not exist."""
    cur = data
    for part in path.strip().split("."):
        for name, index in _PATH.findall(part):
            if name:
                if not isinstance(cur, dict) or name not in cur:
                    return MISSING
                cur = cur[name]
            else:
                i = int(index)
                if not isinstance(cur, list) or i >= len(cur):
                    return MISSING
                cur = cur[i]
    return cur


def _num(v: Any) -> float | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    return None


def format_value(v: Any, fmt: str = "text") -> str | None:
    """Display text of a value; None for a missing or null value."""
    if v is MISSING or v is None or isinstance(v, (dict, list)):
        return None  # an object or array is not one value: reported, never written as JSON
    n = _num(v)
    if fmt.startswith(("number", "currency", "percent")) and n is not None:
        digits = int(fmt[-1]) if fmt[-1].isdigit() else 0
        if fmt.startswith("percent"):
            return f"{n * 100:,.{digits}f}%"
        s = f"{abs(n):,.{digits}f}"
        if fmt.startswith("currency"):
            return f"-${s}" if n < 0 else f"${s}"
        return f"-{s}" if n < 0 else s
    if fmt.startswith("date") and isinstance(v, str) and (m := _ISO_DATE.match(v)):
        d = date(int(m[1]), int(m[2]), int(m[3]))
        if fmt == "date":
            return f"{d:%B} {d.day}, {d.year}"
        if fmt == "date_short":
            return f"{d:%b} {d.day}, {d.year}"
        return f"{d:%m/%d/%Y}"
    if isinstance(v, bool):
        return "Yes" if v else "No"
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    if isinstance(v, (dict, list)):
        return None  # not a display value
    return str(v)


def value_of(data: Any, path: str, fmt: str = "text") -> str | None:
    """A field's display text: one path, or a pattern of {path|format} placeholders."""
    if "{" not in path:
        return format_value(resolve(data, path), fmt)
    missing = False

    def sub(m: re.Match) -> str:
        nonlocal missing
        s = format_value(resolve(data, m[1]), m[2] or "text")
        if s is None:
            missing = True
            return ""
        return s

    out = _PLACEHOLDER.sub(sub, path)
    return None if missing else out


def paths_of(path: str) -> list[str]:
    return [m[1] for m in _PLACEHOLDER.finditer(path)] if "{" in path else [path]


# ------------------------------------------------------------------ suggestions


def _norm(s: str) -> str:
    s = s.replace("–", "-").replace("—", "-").replace(" ", " ")
    return re.sub(r"\s+", " ", s).strip().lower()


def _variants(v: Any) -> list[tuple[str, str]]:
    """(format, display text) for every format that applies to the value."""
    out: list[tuple[str, str]] = []
    if _num(v) is not None:
        fmts = ["text", "number", "number1", "number2", "currency", "currency2"]
        if abs(float(v)) <= 1.5:
            fmts += ["percent", "percent1", "percent2"]
    elif isinstance(v, str) and _ISO_DATE.match(v):
        fmts = ["text", "date", "date_short", "date_us"]
    else:
        fmts = ["text"]
    seen = set()
    for f in fmts:
        s = format_value(v, f)
        if s is not None and s not in seen:
            seen.add(s)
            out.append((f, s))
    return out


def _useful(s: str) -> bool:
    """Short or bare-number texts match too much by chance (page numbers, counts)."""
    n = _norm(s)
    if len(n) < 3:
        return False
    if re.fullmatch(r"\d{1,3}", n):
        return False
    return True


def _leaves(x: Any, path: str = ""):
    """(path, value) of scalars outside arrays (array items are matched as rows)."""
    if isinstance(x, dict):
        for k, v in x.items():
            yield from _leaves(v, f"{path}.{k}" if path else k)
    elif not isinstance(x, list):
        yield path, x


def _object_arrays(x: Any, path: str = ""):
    if isinstance(x, dict):
        for k, v in x.items():
            yield from _object_arrays(v, f"{path}.{k}" if path else k)
    elif isinstance(x, list) and x and all(isinstance(i, dict) for i in x):
        yield path, x


def _key(path: str, taken: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "_", path.lower()).strip("_")[:56] or "field"
    if not base[0].isalpha():
        base = f"f_{base}"
    key, i = base, 2
    while key in taken:
        key, i = f"{base}_{i}", i + 1
    taken.add(key)
    return key


def _kind(text: str) -> str:
    return "number" if re.search(r"\d", text) and not re.search(r"[A-Za-z]{2,}", text) else "text"


def _baseline(x: dict) -> float:
    o = x["properties"].get("origin", {}).get("value")
    return float(o[1]) if o else (x["bbox"][1] + x["bbox"][3]) / 2


def _distinctive(n: str) -> bool:
    """Values unlikely to repeat by chance: amounts of 4+ digits, longer text."""
    return bool(re.search(r"\d.*\d.*\d.*\d", n) and re.search(r"[$€£%]", n)) or (len(n) >= 8 and bool(re.search(r"[a-z]{3}", n)))


def _first_word(e: dict, all_words: bool = False):
    words = str(e["properties"]["text"]["value"]).split()
    return words if all_words else (words[0] if words else "")


def _style(e: dict) -> tuple:
    pr = e["properties"]
    return (pr.get("font_name", {}).get("value"), round(float(pr.get("font_size", {}).get("value") or 0) * 2))


def _table_rows(sample: dict, rows: list, page_elems: dict, band, summary: set[str]) -> tuple[dict, tuple]:
    """The PDF's other rows of the sample row's table, above and below it on its
    page and within its width. A band is a row when its text, in the sample's style
    (font and size), lines up with or spans at least 2 of the sample's columns. The
    walk stops at a gap wider than 2.5 row pitches, at a band that lines up but in
    another style (a header), at a first column of another kind (an "Avg" row
    under numbers) and at a band holding a value the data gives outside the array
    (a total). Bands that do not line up (headings, notes) are skipped.
    Returns {band: elements} and the sample's band."""
    cells = sorted((e for _, e in sample.values()), key=lambda e: e["bbox"][0])
    page = cells[0]["page"]
    left = min(e["bbox"][0] for e in cells) - 4
    right = max(e["bbox"][2] for e in cells) + 4
    first_kind = _kind(_first_word(cells[0]))
    cy = _baseline
    lines: list[list] = []  # [baseline, elements]: spans of one visual row (baselines within 1.5 pt)
    for x in sorted((x for x in page_elems.get(page, []) if left <= (x["bbox"][0] + x["bbox"][2]) / 2 <= right), key=cy):
        if lines and abs(cy(x) - lines[-1][0]) <= 1.5:
            lines[-1][1].append(x)
            lines[-1][0] = sum(map(cy, lines[-1][1])) / len(lines[-1][1])
        else:
            lines.append([cy(x), [x]])
    bands = {(page, round(y, 1)): es for y, es in lines}
    line_of = {x["id"]: k for k, es in bands.items() for x in es}
    sband = line_of[cells[0]["id"]]
    matched = sorted({line_of[e["id"]] for _, r in rows for _, (_, e) in r.items() if e["id"] in line_of})
    gaps = sorted(b[1] - a[1] for a, b in zip(matched, matched[1:]))
    limit = max(2.5 * gaps[len(gaps) // 2], 30) if gaps else 30  # pt

    def cols_of(x: dict) -> set[int]:
        xb = x["bbox"]
        out = set()
        for ci, c in enumerate(cells):
            cb = c["bbox"]
            if abs(xb[0] - cb[0]) < 2 or abs(xb[2] - cb[2]) < 2 or (xb[0] <= cb[0] + 2 and xb[2] >= cb[2] - 2):
                out.add(ci)
        return out

    def classify(b: tuple) -> str:
        es = bands[b]
        geo, styled = set(), set()
        for x in es:
            if abs(x["bbox"][0] - cells[0]["bbox"][0]) < 2 and len(_first_word(x, all_words=True)) >= len(cells) and _style(x) == _style(cells[0]):
                geo |= set(range(len(cells)))  # a whole row drawn as one span
                styled |= set(range(len(cells)))
            for ci in cols_of(x):
                geo.add(ci)
                if _style(x) == _style(cells[ci]):
                    styled.add(ci)
        if len(geo) < 2:
            return "skip"
        if len(styled) < 2:
            return "end"
        first = next((x for x in es if abs(x["bbox"][0] - cells[0]["bbox"][0]) < 2), None)
        if first is not None and _kind(_first_word(first)) != first_kind:
            return "end"
        if any(_norm(str(x["properties"]["text"]["value"])) in summary for x in es):
            return "end"
        return "row"

    out: dict[tuple, list[dict]] = {}
    for order in (sorted(k for k in bands if k[1] > sband[1]), sorted((k for k in bands if k[1] < sband[1]), reverse=True)):
        prev = sband[1]
        for b in order:
            if abs(b[1] - prev) > limit:
                break
            c = classify(b)
            if c == "skip":
                continue
            if c == "end":
                break
            out[b] = bands[b]
            prev = b[1]
    return out, sband


def suggest(data: Any, extraction: dict, owned: set[str]) -> dict[str, list]:
    """Bindings proposed from a sample response: text fields (a value whose display
    text equals whole text spans) and table rows (an array of objects whose items'
    values line up on one baseline per item). Elements in ``owned`` are skipped."""
    spans: dict[str, list[dict]] = defaultdict(list)  # normalised text -> elements
    all_spans: dict[str, list[dict]] = defaultdict(list)  # short ones too (cells of a row already found)
    for e in extraction["elements"]:
        if e["type"] == "text" and e["id"] not in owned:
            t = str(e["properties"]["text"]["value"])
            all_spans[_norm(t)].append(e)
            if _useful(t):
                spans[_norm(t)].append(e)

    # visual lines: spans whose baselines are within 1.5 pt (cells of one row share a
    # baseline whatever their font's box)
    line_id: dict[str, tuple] = {}
    by_page: dict[int, list[dict]] = defaultdict(list)
    for es in all_spans.values():
        for e in es:
            by_page[e["page"]].append(e)
    for pg, es in by_page.items():
        n, last = -1, None
        for e in sorted(es, key=_baseline):
            if last is None or _baseline(e) - last > 1.5:
                n += 1
                last = _baseline(e)
            line_id[e["id"]] = (pg, n)

    def band(e: dict) -> tuple:
        return line_id[e["id"]]

    leaf_texts = [(pth, _norm(t)) for pth, v in _leaves(data) for _, t in _variants(v) if _useful(t)]
    page_elems: dict[int, list[dict]] = defaultdict(list)
    for es in all_spans.values():
        for e in es:
            page_elems[e["page"]].append(e)
    taken: set[str] = set()
    used: set[str] = set()

    rows_out = []
    for apath, items in _object_arrays(data):
        # every (item, PDF line) pair with the item's distinctive values on that line;
        # assigned best-first, one line per item and one item per line (items with
        # equal values must not share a row, and a weak match must not take the row
        # of an item that matches it better)
        pairs = []
        for i, item in enumerate(items):
            cands = defaultdict(dict)  # line -> key -> (format, elements)
            for k, v in item.items():
                if isinstance(v, (dict, list)) or _num(v) == 0:
                    continue  # zero reads as 0, 0%, $0 ...: too many chance matches to find a row with
                for fmt, text in _variants(v):
                    if not _useful(text):
                        continue
                    for e in spans.get(_norm(text), []):
                        cands[band(e)].setdefault(k, (fmt, []))[1].append(e)
            for bkey, keys in cands.items():
                row, taken_ids = {}, set()  # one element per key and one key per element
                for k, (fmt, els) in keys.items():
                    e = next((x for x in sorted(els, key=lambda x: x["bbox"][0]) if x["id"] not in taken_ids), None)
                    if e is not None:
                        taken_ids.add(e["id"])
                        row[k] = (fmt, e)
                if len(row) >= 2:
                    pairs.append((-len(row), i, bkey, row))
        found: list[dict] = [{} for _ in items]
        lines_used: set = set()
        for _, i, bkey, row in sorted(pairs, key=lambda t: (t[0], t[1], t[2])):
            if found[i] or bkey in lines_used:
                continue
            lines_used.add(bkey)
            # the row is found: its other cells may hold short values (counts, 0, a row number)
            taken_ids = {e["id"] for _, e in row.values()}
            for k, v in items[i].items():
                if k in row or isinstance(v, (dict, list)) or v is None:
                    continue
                for fmt, text in _variants(v):
                    e = next((x for x in sorted(all_spans.get(_norm(text), []), key=lambda x: x["bbox"][0])
                              if band(x) == bkey and x["id"] not in taken_ids), None)
                    if e is not None:
                        taken_ids.add(e["id"])
                        row[k] = (fmt, e)
                        break
            found[i] = row
        rows = [(i, r) for i, r in enumerate(found) if r]
        if len(rows) < 1:
            continue
        i0, sample = max(rows, key=lambda ir: (len(ir[1]), -ir[0]))  # the best-matched row is the sample
        columns = []
        ckeys: set[str] = set()
        for k, (fmt, e) in sorted(sample.items(), key=lambda kv: kv[1][1]["bbox"][0]):  # left to right
            columns.append({"key": _key(k, ckeys), "path": k, "format": fmt, "element_ids": [e["id"]], "example": format_value(items[i0][k], fmt)})
        sample_ids = {c["element_ids"][0] for c in columns}
        mine = {_norm(t) for it in items for v in it.values() if not isinstance(v, (dict, list)) for _, t in _variants(v)}
        summary = {n for pth, n in leaf_texts if not pth.startswith(apath + "[") and _distinctive(n)} - mine
        table, sample_band = _table_rows(sample, rows, page_elems, band, summary)
        drop = {x["id"] for es in table.values() for x in es}
        # matched rows on other pages (a table continued): their matched cells
        drop |= {e["id"] for i, r in rows if i != i0 for _, (_, e) in r.items() if e["page"] != sample_band[0]}
        drop = sorted(drop - sample_ids)
        ids = [c["element_ids"][0] for c in columns] + drop
        if used & set(ids):
            continue
        used |= set(ids)
        in_pdf = 1 + len(table)
        notes = []
        if in_pdf != len(items):
            notes.append(f"{len(items)} item(s) in the data, {in_pdf} row(s) in the PDF table: filling writes {len(items)} row(s), "
                         "so the page grows or shrinks.")
        if len(rows) < min(len(items), in_pdf):
            notes.append(f"Only {len(rows)} PDF row(s) match an item's values; the other rows were found by their column alignment.")
        rows_out.append({
            "key": _key(apath, taken), "path": apath, "columns": columns, "drop_element_ids": drop,
            "items": len(items), "rows_in_pdf": in_pdf, "notes": notes,
        })

    by_text: dict[str, list[tuple[str, str]]] = defaultdict(list)  # normalised display text -> (path, format)
    for path, v in _leaves(data):
        for fmt, text in _variants(v):
            if _useful(text):
                by_text[_norm(text)].append((path, fmt))
    text_out = []
    for norm, bindings in sorted(by_text.items(), key=lambda kv: kv[1][0][0]):
        els = [e for e in spans.get(norm, []) if e["id"] not in used]
        if not els:
            continue
        paths = list(dict.fromkeys(p for p, _ in bindings))
        path, fmt = bindings[0]
        used |= {e["id"] for e in els}
        text_out.append({
            "key": _key(path, taken), "path": path, "format": fmt, "element_ids": [e["id"] for e in els],
            "example": next(e for e in els)["properties"]["text"]["value"], "pages": sorted({e["page"] for e in els}),
            "alternatives": paths[1:],
        })
    return {"text": text_out, "rows": rows_out}
