"""word/document.xml: sections, paragraphs and runs.

Children are appended in schema order (CT_PPr, CT_RPr, CT_SectPr).
"""

from __future__ import annotations

from lxml import etree

from ..model import DocModel, Paragraph, Run, Section
from .ns import NSMAP_W, XML, half_points, sub, to_bytes, twips, w

JC = {"left": "left", "center": "center", "right": "right", "both": "both"}


def _rpr(parent: etree._Element, run: Run, default_family: str, default_size: float) -> None:
    rpr = etree.SubElement(parent, w("rPr"))
    if run.family != default_family:
        sub(rpr, "rFonts", ascii=run.family, hAnsi=run.family, cs=run.family, eastAsia=run.family)
    if run.bold:
        sub(rpr, "b")
        sub(rpr, "bCs")
    if run.italic:
        sub(rpr, "i")
        sub(rpr, "iCs")
    if run.color and run.color != "000000":
        sub(rpr, "color", val=run.color)
    sp = twips(run.char_spacing)
    if sp:
        sub(rpr, "spacing", val=sp)
    pos = int(round(run.baseline_shift * 2))  # half-points, positive raises
    if pos:
        sub(rpr, "position", val=pos)
    if abs(run.size - default_size) > 1e-6:
        hp = half_points(run.size)
        sub(rpr, "sz", val=hp)
        sub(rpr, "szCs", val=hp)
    if not len(rpr):
        parent.remove(rpr)


def _run(p: etree._Element, run: Run, model: DocModel) -> None:
    parts = run.text.split("\t")
    r = etree.SubElement(p, w("r"))
    _rpr(r, run, model.default_family, model.default_size)
    for i, part in enumerate(parts):
        if i:
            etree.SubElement(r, w("tab"))
        if part:
            t = etree.SubElement(r, w("t"))
            if part != part.strip() or "  " in part:
                t.set(f"{{{XML}}}space", "preserve")
            t.text = part


def _ppr(p: etree._Element, para: Paragraph, sect: Section | None) -> None:
    ppr = etree.SubElement(p, w("pPr"))
    if para.tabs:
        tabs = sub(ppr, "tabs")
        seen: set[int] = set()
        for t in sorted(para.tabs, key=lambda t: t.pos):
            pos = twips(t.pos)
            if pos in seen:
                continue
            seen.add(pos)
            sub(tabs, "tab", val=t.align, pos=pos)
    sub(ppr, "spacing", before=max(0, twips(para.before)), after=0, line=max(20, twips(para.line)), lineRule="exact")
    left, right, first = twips(para.left), twips(para.right), twips(para.first_line)
    if left or right or first:
        ind = sub(ppr, "ind", left=left or None, right=right or None)
        if first > 0:
            ind.set(w("firstLine"), str(first))
        elif first < 0:
            ind.set(w("hanging"), str(-first))
    if para.align != "left":
        sub(ppr, "jc", val=JC[para.align])
    if sect is not None:
        _sect_pr(ppr, sect)


def _sect_pr(parent: etree._Element, s: Section) -> None:
    sp = sub(parent, "sectPr")
    sub(sp, "type", val="nextPage")
    pg = sub(sp, "pgSz", w=twips(s.width), h=twips(s.height))
    if s.landscape:
        pg.set(w("orient"), "landscape")
    sub(
        sp,
        "pgMar",
        top=twips(s.margin_top),
        right=twips(s.margin_right),
        bottom=twips(s.margin_bottom),
        left=twips(s.margin_left),
        header=0,
        footer=0,
        gutter=0,
    )
    sub(sp, "cols", space=720)


def write_document(model: DocModel) -> bytes:
    root = etree.Element(w("document"), nsmap=NSMAP_W)
    body = sub(root, "body")
    last = len(model.sections) - 1
    for si, sect in enumerate(model.sections):
        blocks = sect.blocks or [Paragraph(runs=[])]
        for bi, para in enumerate(blocks):
            p = sub(body, "p")
            # a section's properties live in its last paragraph, except the final section's (body-level)
            _ppr(p, para, sect if (bi == len(blocks) - 1 and si != last) else None)
            for run in para.runs:
                _run(p, run, model)
    if model.sections:
        _sect_pr(body, model.sections[-1])
    return to_bytes(root)
