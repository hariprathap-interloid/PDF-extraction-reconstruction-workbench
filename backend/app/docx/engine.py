"""DOCX engine: extraction directory -> editable, flowing .docx.

Receives ONLY the extraction directory (extraction.json + assets/). The
original PDF is never opened. Layout decisions are inferred from geometry
(layout.py); fonts are embedded from the extracted programs or substituted
(fonts.py); the package is written with lxml + zipfile (ooxml/).
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from ..reconstruction.engine import AssetReader
from ..schemas import DocxFont, DocxReport, Limitation
from .fonts import FontSet, obfuscate
from .layout import build_model
from .model import iter_paragraphs
from .ooxml.document import write_document
from .ooxml.ns import CT_FONT_TABLE, CT_MAIN, CT_ODTTF, CT_SETTINGS, CT_STYLES, REL_FONT, REL_FONT_TABLE, REL_SETTINGS, REL_STYLES
from .ooxml.package import Package, Rels
from .ooxml.parts import EmbeddedFace, FontEntry, write_font_table, write_settings, write_styles


def build_docx(extraction_dir: Path, out_path: Path, document_id: str = "", title: str | None = None) -> DocxReport:
    t0 = time.perf_counter()
    reader = AssetReader(extraction_dir)
    data = json.loads(reader.read("extraction.json"))
    fonts = FontSet(data, reader.read)
    model, stats, skipped, limitations = build_model(data, fonts)

    pkg = Package()
    pkg.add_default("odttf", CT_ODTTF)
    pkg.set_main_document("word/document.xml")
    pkg.add_core_properties(title or Path(data.get("source_file") or "document").stem)
    doc_rels = Rels()

    # fonts: embedded faces grouped by family, plus entries for substitutes in use
    font_rels = Rels()
    entries: dict[str, FontEntry] = {}
    used_families = {run.family for s in model.sections for p in iter_paragraphs(s.blocks) for run in p.runs} | {model.default_family}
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

    pkg.add_part("word/document.xml", write_document(model), CT_MAIN)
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

    limitations.append(
        Limitation(
            scope="document",
            category="scope",
            message="DOCX engine: text as flowing paragraphs; side-by-side columns/blocks as borderless layout tables. Tables, images, vector graphics, lists, headers/footers come in later milestones.",
        )
    )
    counts = {k: v for k, v in sorted(stats.items())}
    counts["sections"] = len(model.sections)
    counts["embedded-fonts"] = n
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
        inputs_used=reader.used,
    )
