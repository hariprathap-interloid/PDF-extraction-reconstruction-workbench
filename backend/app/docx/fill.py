"""Fill a tagged template (.docx built with a mapping) with API data.

This is the workbench's reference filler, the same steps the API JSON's fill notes
describe for an external backend:

* a text control (tag = field key): the first run keeps its formatting without the
  ``w:spacing`` that was fitted to the PDF's text; it gets the value, the other runs
  go. A control around whole paragraphs keeps its first paragraph. Lines of the
  value become ``w:br``. The controls stay, so the filled file is still a template.
* a table_row field: the tagged ``w:tr`` is copied once per array item and each
  copy's cell controls (``field.column``) are filled from that item; rows tagged
  ``field:pdf-row`` (the PDF's own sample rows) are removed.
* a missing or null value keeps the PDF's text and is reported.

Word lays the result out when it opens it: paragraphs rewrap, rows grow, pages
are added. Characters the embedded font (a PDF subset) lacks are reported per field.
"""

from __future__ import annotations

import copy
import io
import re
import time
import zipfile
from pathlib import Path
from typing import Any

from fontTools.ttLib import TTFont
from lxml import etree

from ..schemas import FillField, FillReport, Mapping
from .binding import MISSING, format_value, paths_of, resolve, value_of
from .mapping import column_tag

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
XML_NS = "http://www.w3.org/XML/1998/namespace"
PARTS = re.compile(r"^word/(document|header\d+|footer\d+)\.xml$")


def w(tag: str) -> str:
    return f"{{{W}}}{tag}"


def _tag(sdt) -> str | None:
    t = sdt.find(f"{w('sdtPr')}/{w('tag')}")
    return t.get(w("val")) if t is not None else None


def _content(sdt):
    return sdt.find(w("sdtContent"))


def _set_run_text(run, value: str) -> None:
    """Replace the run's content (after rPr) with the value; lines become w:br."""
    for child in list(run):
        if child.tag != w("rPr"):
            run.remove(child)
    rpr = run.find(w("rPr"))
    if rpr is not None:
        for sp in rpr.findall(w("spacing")):  # fitted to the PDF's text, not to this value
            rpr.remove(sp)
    for i, line in enumerate(value.split("\n")):
        if i:
            etree.SubElement(run, w("br"))
        t = etree.SubElement(run, w("t"))
        t.text = line
        if line != line.strip() or "  " in line:
            t.set(f"{{{XML_NS}}}space", "preserve")


def _fill_text(sdt, value: str) -> object | None:
    """Put the value into a content control; returns the run that holds it. A value
    the template already shows is left as built (its fitted character spacing and
    line joins keep the PDF's line breaks)."""
    content = _content(sdt)
    old = _text(content)
    if re.search(r"[A-Za-z]", old) and old == old.upper():
        value = value.upper()  # the PDF sets this text in capitals (a style, like text-transform)
    if " ".join(old.split()) == " ".join(value.split()):
        return None  # unchanged: drawn by the fonts that already draw it (no coverage check)
    paras = content.findall(w("p"))
    if paras:  # block-level: keep the first paragraph
        for p in paras[1:]:
            content.remove(p)
        holder = paras[0]
    else:
        holder = content
    runs = holder.findall(w("r"))
    if not runs:
        runs = [etree.SubElement(holder, w("r"))]
    first = runs[0]
    for r in runs[1:]:
        holder.remove(r)
    _set_run_text(first, value)
    return first


def _text(el) -> str:
    out = []
    for x in el.iter(w("t"), w("tab"), w("br")):
        out.append(x.text or "" if x.tag == w("t") else ("\t" if x.tag == w("tab") else "\n"))
    return "".join(out)


class _Fonts:
    """Characters each embedded face has (from the template's fontTable), by family."""

    def __init__(self, z: zipfile.ZipFile) -> None:
        self.cover: dict[str, set[int]] = {}
        self.default = ""
        try:
            table = etree.fromstring(z.read("word/fontTable.xml"))
            rels = {r.get("Id"): r.get("Target") for r in etree.fromstring(z.read("word/_rels/fontTable.xml.rels"))}
        except KeyError:
            return
        for font in table:
            name = font.get(w("name"))
            for emb in font:
                if not etree.QName(emb).localname.startswith("embed"):
                    continue
                data = bytearray(z.read("word/" + rels[emb.get(f"{{{R}}}id")]))
                key = bytes.fromhex(emb.get(w("fontKey")).strip("{}").replace("-", ""))[::-1]
                for i in range(32):
                    data[i] ^= key[i % 16]
                cmap = TTFont(io.BytesIO(bytes(data)), lazy=True).getBestCmap() or {}
                self.cover.setdefault(name, set()).update(cmap)
        try:
            styles = etree.fromstring(z.read("word/styles.xml"))
            f = styles.find(f".//{w('docDefaults')}//{w('rFonts')}")
            self.default = f.get(w("ascii")) if f is not None else ""
        except KeyError:
            pass

    def uncovered(self, run, text: str) -> str:
        if run is None:
            return ""
        f = run.find(f"{w('rPr')}/{w('rFonts')}")
        family = f.get(w("ascii")) if f is not None else self.default
        have = self.cover.get(family)
        if have is None:
            return ""  # not embedded: an installed font draws it
        return "".join(sorted({c for c in text if not c.isspace() and ord(c) not in have}))


def fill_docx(template: Path, out: Path, mapping: Mapping, data: Any, document_id: str = "", source: str | None = None) -> FillReport:
    t0 = time.perf_counter()
    fields = {f.key: f for f in mapping.fields}
    report: dict[str, FillField] = {}
    notes: list[str] = []
    counts: dict[str, Any] = {"controls": 0, "rows": 0, "removed": 0, "blanked": {}}
    next_id = [1]

    with zipfile.ZipFile(template) as z:
        fonts = _Fonts(z)
        parts: dict[str, bytes] = {}
        for name in z.namelist():
            raw = z.read(name)
            if PARTS.match(name):
                root = etree.fromstring(raw)
                _fill_part(root, fields, data, report, counts, fonts)
                for sdt in root.iter(w("sdt")):  # copies need their own ids
                    i = sdt.find(f"{w('sdtPr')}/{w('id')}")
                    if i is not None:
                        i.set(w("val"), str(next_id[0]))
                        next_id[0] += 1
                raw = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
            parts[name] = raw
        infos = z.infolist()
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zo:
        for info in infos:
            zo.writestr(info, parts[info.filename])

    for f in mapping.fields:  # fields whose controls are not in the template at all
        if f.key not in report and f.type == "text":
            report[f.key] = FillField(tag=f.key, path=f.path, status="missing")
            notes.append(f"Field '{f.key}': no content control in the template (rebuild the template after changing the mapping).")
        if f.type == "table_row" and f.key not in report:
            notes.append(f"Field '{f.key}': no repeating row in the template; its cells were filled in place.")
    notes.extend(sorted(counts.get("shape_notes", ())))
    for key, n in counts["blanked"].items():
        notes.append(f"Field '{key}': {n} cell text(s) outside its columns were left empty in the written rows "
                     "(the PDF's sample values; add those cells as columns to fill them).")
    return FillReport(
        document_id=document_id,
        source=source,
        output_file=out.name,
        duration_ms=round((time.perf_counter() - t0) * 1000, 1),
        fields=list(report.values()),
        controls_filled=counts["controls"],
        rows_written=counts["rows"],
        rows_removed=counts["removed"],
        notes=notes,
    )


def _in_control(el, stop) -> bool:
    """Whether el sits in a content control below stop (a row)."""
    for a in el.iterancestors():
        if a is stop:
            return False
        if a.tag == w("sdt"):
            return True
    return False


def _fill_part(root, fields: dict, data: Any, report: dict, counts: dict, fonts: _Fonts) -> None:
    # 1. repeating rows: copy per item, then fill each copy's cells from its item
    for sdt in list(root.iter(w("sdt"))):
        tag = _tag(sdt)
        content = _content(sdt)
        if tag is None or content is None or content.find(w("tr")) is None:
            continue
        parent = sdt.getparent()
        if tag.endswith(":pdf-row"):
            key = tag.split(":", 1)[0]
            f = fields.get(key)
            items = resolve(data, f.path) if f is not None and f.path else MISSING
            if isinstance(items, list):  # replaced by the data's rows; kept when there is no data
                parent.remove(sdt)
                counts["removed"] += 1
            continue
        f = fields.get(tag)
        if f is None or f.type != "table_row":
            continue
        items = resolve(data, f.path) if f.path else MISSING
        if not isinstance(items, list):
            report[tag] = FillField(tag=tag, path=f.path, status="missing")
            continue
        at = parent.index(sdt)
        template_rows = content.findall(w("tr"))
        new_rows = []  # one row control per item (same tag), so the filled document stays tagged
        for item in items:
            wrap = copy.deepcopy(sdt)
            wcontent = _content(wrap)
            for old in list(wcontent):
                wcontent.remove(old)
            for tr in template_rows:
                row = copy.deepcopy(tr)
                # text outside the column controls is the PDF's sample data: left empty, not repeated
                for t in row.iter(w("t")):
                    if t.text and t.text.strip() and not _in_control(t, row):
                        t.text = ""
                        counts["blanked"][tag] = counts["blanked"].get(tag, 0) + 1
                for cell in list(row.iter(w("sdt"))):
                    ctag = _tag(cell)
                    col = next((c for c in f.columns if column_tag(f.key, c.key) == ctag), None)
                    if col is None or not col.path:
                        continue
                    v = format_value(resolve(item, col.path), col.format)
                    if v is None:
                        v = ""  # an empty cell, not the PDF's sample value
                    run = _fill_text(cell, v)
                    counts["controls"] += 1
                    _cover(report, ctag, f"{f.path}[].{col.path}", fonts.uncovered(run, v))
                wcontent.append(row)
                counts["rows"] += 1
            new_rows.append(wrap)
        parent.remove(sdt)
        for k, row in enumerate(new_rows):
            parent.insert(at + k, row)
        prev = report.get(tag)
        report[tag] = FillField(tag=tag, path=f.path, status="rows", rows=(prev.rows or 0) + len(items) if prev else len(items))

    # 2. text controls (header/footer parts and repeated tags included)
    for sdt in list(root.iter(w("sdt"))):
        tag = _tag(sdt)
        f = fields.get(tag or "")
        if f is None or f.type != "text":
            continue
        if not f.path:
            report.setdefault(tag, FillField(tag=tag, path="", status="missing"))
            continue
        v = value_of(data, f.path, f.format)
        if v is None:
            report[tag] = FillField(tag=tag, path=f.path, status="missing")
            shapes = [q for q in paths_of(f.path) if isinstance(resolve(data, q), (dict, list))]
            if shapes:
                counts.setdefault("shape_notes", set()).add(
                    f"Field '{tag}': {', '.join(shapes)} is an object or array, not one value; the PDF's text was kept.")
            continue
        run = _fill_text(sdt, v)
        counts["controls"] += 1
        prev = report.get(tag)
        report[tag] = FillField(tag=tag, path=f.path, status="filled", value=v, uncovered="".join(sorted(set((prev.uncovered if prev else "") + fonts.uncovered(run, v)))))


def _cover(report: dict, tag: str, path: str, missing: str) -> None:
    prev = report.get(tag)
    have = prev.uncovered if prev else ""
    report[tag] = FillField(tag=tag, path=path, status="filled", uncovered="".join(sorted(set(have + missing))))
