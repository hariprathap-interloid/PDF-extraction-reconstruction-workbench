"""DOCX engine: extraction directory -> editable, flowing .docx.

Receives ONLY the extraction directory (extraction.json + assets/). The
original PDF is never opened. Layout decisions are inferred from geometry
(layout.py); fonts are embedded from the extracted programs or substituted
(fonts.py); the package is written with lxml + zipfile (ooxml/).
"""

from __future__ import annotations

import copy
import io
import json
import re
import time
from pathlib import Path

import pikepdf

from ..reconstruction.engine import AssetReader
from ..reconstruction.raw_engine import assemble_raw
from ..schemas import DocxFont, DocxReport, Limitation, Mapping
from .fonts import FontSet, obfuscate
from .fallback import Rasterizer
from .layout import build_model
from .mapping import apply_row_tags, element_tags, field_labels
from .model import Picture, TextBox, iter_paragraphs
from .ooxml import document as docxml
from .ooxml.document import start_ids, write_document, write_numbering, write_part
from .ooxml.drawing import Ids
from .ooxml.ns import (
    CT_FONT_TABLE,
    CT_FOOTER,
    CT_HEADER,
    CT_MAIN,
    CT_NUMBERING,
    CT_ODTTF,
    CT_SETTINGS,
    CT_STYLES,
    REL_FONT,
    REL_FONT_TABLE,
    REL_FOOTER,
    REL_HEADER,
    REL_IMAGE,
    REL_NUMBERING,
    REL_SETTINGS,
    REL_STYLES,
)
from .ooxml.package import Package, Rels
from .ooxml.parts import EmbeddedFace, FontEntry, write_font_table, write_settings, write_styles

MEDIA_TYPES = {"png": "image/png", "jpeg": "image/jpeg"}


def _part_key(blocks, kind: str, model) -> bytes:
    """The part as written with every field result blanked and paint order as a
    rank within the part: two pages' parts are the same part when their keys
    match (``_same_part``)."""
    blocks = copy.deepcopy(blocks)
    objs = []
    for p in iter_paragraphs(blocks):
        for r in p.runs:
            if r.field:
                r.text = ""
        objs += [a.obj for a in p.floats]
    for i, o in enumerate(sorted(objs, key=lambda o: o.seq)):
        o.seq = i
    ids = Ids()
    saved = (dict(docxml.controls), docxml._sdt["next"])
    start_ids(ids)
    try:
        return write_part(blocks, kind, model)
    finally:  # a comparison key is not output: control ids and counts are restored
        docxml.controls.clear()
        docxml.controls.update(saved[0])
        docxml._sdt["next"] = saved[1]


_TAG = re.compile(rb"(<[^>]*>)")
_NUM = re.compile(rb"(-?\d+)")


def _same_part(a: bytes, b: bytes) -> bool:
    """Text equal; numbers inside tags (positions and sizes) equal within 0.05 pt:
    pages place the same header shape a few EMU apart."""
    ta, tb = _TAG.split(a), _TAG.split(b)
    if len(ta) != len(tb):
        return False
    for x, y in zip(ta, tb):
        if x == y:
            continue
        if not x.startswith(b"<"):
            return False
        nx, ny = _NUM.split(x), _NUM.split(y)
        if len(nx) != len(ny) or nx[0::2] != ny[0::2]:
            return False
        # 0.05 pt: DrawingML counts in EMU (12700 per point), WordprocessingML in twips (20)
        tol = 635 if x.startswith((b"<a:", b"<wp:")) else 1
        if any(abs(int(u) - int(v)) > tol for u, v in zip(nx[1::2], ny[1::2])):
            return False
    return True


def build_docx(extraction_dir: Path, out_path: Path, document_id: str = "", title: str | None = None, mapping: Mapping | None = None, planner=None) -> DocxReport:
    """mapping: optional template mapping (user input, not read from the PDF): the
    mapped text becomes content controls tagged with the API field keys.
    planner: page structure from rules (default) or from an AI description (docx/ai/)."""
    t0 = time.perf_counter()
    reader = AssetReader(extraction_dir)
    data = json.loads(reader.read("extraction.json"))
    raw_pdf: list = []  # the raw-store PDF, opened on first use (Type3 glyph procedures)

    def raw():
        if not raw_pdf:
            try:
                raw_pdf.append(pikepdf.open(io.BytesIO(assemble_raw(extraction_dir).data)))
            except Exception:
                raw_pdf.append(None)
        return raw_pdf[0]

    try:
        fonts = FontSet(data, reader.read, raw)
    finally:
        if raw_pdf and raw_pdf[0] is not None:
            raw_pdf[0].close()
    raster = Rasterizer(extraction_dir)
    try:
        model, stats, skipped, limitations = build_model(data, fonts, reader.read, raster, element_tags(mapping), planner)
    finally:
        raster.close()

    pkg = Package()
    pkg.add_default("odttf", CT_ODTTF)
    pkg.set_main_document("word/document.xml")
    pkg.add_core_properties(title or Path(data.get("source_file") or "document").stem)
    doc_rels = Rels()

    # fonts: embedded faces grouped by family, plus entries for substitutes in use
    font_rels = Rels()
    entries: dict[str, FontEntry] = {}
    paras = [p for s in model.sections for blocks in (s.blocks, s.header or [], s.footer or []) for p in iter_paragraphs(blocks)]
    paras += [q for p in paras for a in p.floats if isinstance(a.obj, TextBox) for q in a.obj.paragraphs]
    used_families = {run.family for p in paras for run in p.runs} | {model.default_family}
    font_reports: list[DocxFont] = []
    n = 0
    for plan in fonts.plans.values():
        file_name = None
        if plan.strategy == "embedded" and plan.program and plan.family in used_families:
            n += 1
            file_name = f"fonts/font{n}.odttf"
            data_obf, key = obfuscate(plan.program)
            pkg.add_part(f"word/{file_name}", data_obf)
            rid = font_rels.add(REL_FONT, file_name)
            e = entries.setdefault(plan.family, FontEntry(plan.family, plan.flags.get("serif", False), plan.flags.get("mono", False), []))
            e.faces.append(EmbeddedFace(rid, key, plan.bold, plan.italic, plan.subset))
        elif plan.family in used_families:
            entries.setdefault(plan.family, FontEntry(plan.family, plan.flags.get("serif", False), plan.flags.get("mono", False), []))
        font_reports.append(plan.report(f"word/{file_name}" if file_name else None))
    for fam in used_families:
        entries.setdefault(fam, FontEntry(fam))
    subs = sorted({p.family for p in fonts.plans.values() if p.strategy == "substitute" and p.family in used_families})
    if subs:
        limitations.append(
            Limitation(scope="document", category="font", message=f"Substituted font families (not embedded): {', '.join(subs)}. See the font list for the reason per font.")
        )
    if any(p.strategy == "embedded" and p.subset for p in fonts.plans.values()):
        limitations.append(
            Limitation(
                scope="document",
                category="font",
                message="Embedded fonts are the PDF's subsets: characters the PDF did not use are missing, so newly typed text can fall back to another font unless the full font is installed.",
            )
        )

    # pictures: one media part per distinct image, shared by every use; relationship
    # ids are per part (document, each header/footer)
    media: set[str] = set()

    def attach_media(blocks, rels: Rels, prefix: str) -> None:
        seen: dict[str, str] = {}
        for p in iter_paragraphs(blocks):
            for a in p.floats:
                o = a.obj
                if isinstance(o, Picture):
                    if o.name not in media:
                        pkg.add_default(o.name.rsplit(".", 1)[-1], MEDIA_TYPES[o.ext])
                        pkg.add_part(f"word/media/{o.name}", o.data)
                        media.add(o.name)
                    if o.name not in seen:
                        seen[o.name] = rels.add(REL_IMAGE, f"{prefix}media/{o.name}")
                    o.rel_id = seen[o.name]

    if mapping is not None and mapping.fields:
        model.field_labels = field_labels(mapping)
        limitations += apply_row_tags(model, mapping)
    ids = Ids()
    start_ids(ids, reset_controls=True)
    # running headers and footers: identical parts are shared; when any section has
    # one, the others reference an empty part (a section would inherit the previous one)
    for kind, attr, rel_type, ct in (("hdr", "header", REL_HEADER, CT_HEADER), ("ftr", "footer", REL_FOOTER, CT_FOOTER)):
        if not any(getattr(s, attr) for s in model.sections):
            continue
        parts: list[tuple[bytes, str]] = []  # (key, relationship id)
        for s in model.sections:
            blocks = getattr(s, attr) or []
            part_rels = Rels()
            attach_media(blocks, part_rels, "")
            # pages that differ only in the page number (a field's cached result) share a part
            key = _part_key(blocks, kind, model) + part_rels.to_xml()
            rid = next((r for k, r in parts if _same_part(k, key)), None)
            if rid is None:
                start_ids(ids)
                name = f"{attr}{len(parts) + 1}.xml"
                pkg.add_part(f"word/{name}", write_part(blocks, kind, model), ct)
                if part_rels.items:
                    pkg.add_part(f"word/_rels/{name}.rels", part_rels.to_xml())
                rid = doc_rels.add(rel_type, name)
                parts.append((key, rid))
            setattr(s, f"{attr}_rid", rid)
        stats[f"{attr}-parts"] = len(parts)
    if model.lists:
        pkg.add_part("word/numbering.xml", write_numbering(model), CT_NUMBERING)
        doc_rels.add(REL_NUMBERING, "numbering.xml")
    for s in model.sections:
        attach_media(s.blocks, doc_rels, "")
    stats["media-parts"] = len(media)

    pkg.add_part("word/document.xml", write_document(model, ids), CT_MAIN)
    pkg.add_part("word/styles.xml", write_styles(model), CT_STYLES)
    doc_rels.add(REL_STYLES, "styles.xml")
    pkg.add_part("word/settings.xml", write_settings(), CT_SETTINGS)
    doc_rels.add(REL_SETTINGS, "settings.xml")
    pkg.add_part("word/fontTable.xml", write_font_table(list(entries.values())), CT_FONT_TABLE)
    doc_rels.add(REL_FONT_TABLE, "fontTable.xml")
    if font_rels.items:
        pkg.add_part("word/_rels/fontTable.xml.rels", font_rels.to_xml())
    pkg.add_part("word/_rels/document.xml.rels", doc_rels.to_xml())
    pkg.save(out_path)
    written = dict(sorted(docxml.controls.items()))
    if mapping is not None:
        ids_now = {e["id"] for e in data["elements"]}
        for f in mapping.fields:
            tags = [f.key] if f.type == "text" else [f"{f.key}.{c.key}" for c in f.columns]
            gone = [e for e in [*f.element_ids, *(x for c in f.columns for x in c.element_ids)] if e not in ids_now]
            if gone:
                limitations.append(Limitation(scope=f"field:{f.key}", category="template", message=f"Field '{f.key}': {len(gone)} mapped element(s) are not in this extraction (re-extracted since the mapping was made): {', '.join(gone[:5])}."))
            for t in tags:
                if not written.get(t):
                    limitations.append(Limitation(scope=f"field:{f.key}", category="template", message=f"Template tag '{t}': no content control written (its text is not written as Word text, or its elements are gone)."))

    limitations.append(
        Limitation(
            scope="document",
            category="scope",
            message="DOCX engine: text as flowing paragraphs; side-by-side columns/blocks as borderless layout tables; tables detected from ruling lines and cell fills as Word tables (borders, shading, merged cells; columns from the text where only row rules are drawn). Other vector paths as shapes, images as pictures and rotated text as text boxes, each floating behind the text and anchored to its paragraph; what Word cannot draw natively (shadings, unresolved images, soft-masked fills) as transparent pictures of only the pixels the written content misses. Text repeated at the top or bottom of most pages as Word headers/footers (page numbers as PAGE/NUMPAGES fields); list items (a marker before indented text, numbered items with a neighbour in sequence) as Word lists. Equations come in a later milestone.",
        )
    )
    counts = {k: v for k, v in sorted(stats.items())}
    counts["sections"] = len(model.sections)
    counts["embedded-fonts"] = n
    if mapping is not None and mapping.fields:
        counts["template-fields"] = len(mapping.fields)
        counts["template-controls"] = sum(written.values())
    return DocxReport(
        document_id=document_id,
        output_file=out_path.name,
        size_bytes=out_path.stat().st_size,
        duration_ms=round((time.perf_counter() - t0) * 1000, 1),
        page_count=len(model.sections),
        counts=counts,
        skipped=dict(sorted(skipped.items())),
        fonts=font_reports,
        limitations=limitations,
        inputs_used=reader.used
        + (["raw/store/ (via the raw engine: fallback pictures)"] if raster.used else [])
        + (["raw/store/ (Type3 glyph procedures)"] if fonts.raw_used else []),
        template_controls=written,
        mapping_updated_at=mapping.updated_at if mapping is not None and mapping.fields else None,
    )
