"""word/document.xml: sections, paragraphs and runs.

Children are appended in schema order (CT_PPr, CT_RPr, CT_SectPr).
"""

from __future__ import annotations

from lxml import etree

from ..model import Block, DocModel, Paragraph, Run, Section, Table
from .drawing import Ids, write_anchored
from .ns import NSMAP_W, R, XML, half_points, sub, to_bytes, twips, w

_ids = Ids()  # drawing object ids, unique per document (reset by write_document)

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


def _field(p: etree._Element, run: Run, model: DocModel) -> None:
    """A complex field (begin, instruction, separate, result, end): the result
    run keeps the run's formatting and fitted spacing; Word updates it."""
    for kind in ("begin", "instr", "separate", "result", "end"):
        r = etree.SubElement(p, w("r"))
        _rpr(r, run, model.default_family, model.default_size)
        if kind == "instr":
            t = etree.SubElement(r, w("instrText"))
            t.set(f"{{{XML}}}space", "preserve")
            t.text = f" {run.field} "
        elif kind == "result":
            etree.SubElement(r, w("t")).text = run.text
        else:
            sub(r, "fldChar", fldCharType=kind)


def _run(p: etree._Element, run: Run, model: DocModel) -> None:
    if run.field:
        _field(p, run, model)
        return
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
    if para.num is not None:
        num = sub(ppr, "numPr")
        sub(num, "ilvl", val=0)
        sub(num, "numId", val=para.num)
    if para.tabs:
        tabs = sub(ppr, "tabs")
        seen: set[int] = set()
        for t in sorted(para.tabs, key=lambda t: t.pos):
            pos = twips(t.pos)
            if pos in seen:
                continue
            seen.add(pos)
            sub(tabs, "tab", val=t.align, pos=pos)
    sub(ppr, "spacing", before=max(0, twips(para.before)), after=0, line=max(2, twips(para.line)), lineRule="exact")
    left, right, first = twips(para.left), twips(para.right), twips(para.first_line)
    if para.num is not None:
        # a list paragraph states its whole indent: anything left out comes from the list level
        ind = sub(ppr, "ind", left=left, right=right or None)
        ind.set(w("hanging") if first < 0 else w("firstLine"), str(abs(first)))
    elif left or right or first:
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
    # CT_SectPr: header/footer references come first
    if s.header_rid:
        sub(sp, "headerReference", type="default").set(f"{{{R}}}id", s.header_rid)
    if s.footer_rid:
        sub(sp, "footerReference", type="default").set(f"{{{R}}}id", s.footer_rid)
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
        header=twips(s.header_dist),
        footer=twips(s.footer_dist),
        gutter=0,
    )
    sub(sp, "cols", space=720)


def _paragraph(parent: etree._Element, para: Paragraph, model: DocModel, sect: Section | None = None) -> None:
    p = sub(parent, "p")
    _ppr(p, para, sect)
    for a in para.floats:
        write_anchored(p, a, _ids, lambda parent, q: _paragraph(parent, q, model))
    for run in para.runs:
        _run(p, run, model)


def _table(parent: etree._Element, t: Table, model: DocModel) -> None:
    """CT_Tbl: tblPr (schema order), tblGrid, rows. Borderless, zero cell
    margins, fixed layout: cell widths are the region widths."""
    tbl = sub(parent, "tbl")
    pr = sub(tbl, "tblPr")
    sub(pr, "tblW", w=sum(twips(x) for x in t.widths), type="dxa")
    if twips(t.indent):
        sub(pr, "tblInd", w=twips(t.indent), type="dxa")
    borders = sub(pr, "tblBorders")
    for side in ("top", "left", "bottom", "right", "insideH", "insideV"):
        sub(borders, side, val="nil")
    sub(pr, "tblLayout", type="fixed")
    mar = sub(pr, "tblCellMar")
    for side in ("top", "left", "bottom", "right"):
        sub(mar, side, w=0, type="dxa")
    sub(pr, "tblLook", val="0000", firstRow=0, lastRow=0, firstColumn=0, lastColumn=0, noHBand=1, noVBand=1)
    grid = sub(tbl, "tblGrid")
    for x in t.widths:
        sub(grid, "gridCol", w=twips(x))
    for ri, row in enumerate(t.rows):
        tr = sub(tbl, "tr")
        height = t.row_heights[ri] if ri < len(t.row_heights) else None
        if height or ri < t.header_rows:
            trpr = sub(tr, "trPr")
            if height and twips(height) > 0:
                sub(trpr, "trHeight", val=twips(height), hRule="atLeast")
            if ri < t.header_rows:
                sub(trpr, "tblHeader")
        for cell in row:
            tc = sub(tr, "tc")
            # CT_TcPr: tcW, gridSpan, vMerge, tcBorders, shd, ...
            tcpr = sub(tc, "tcPr")
            sub(tcpr, "tcW", w=twips(cell.width), type="dxa")
            if cell.span > 1:
                sub(tcpr, "gridSpan", val=cell.span)
            if cell.vmerge:
                sub(tcpr, "vMerge", val="restart" if cell.vmerge == "restart" else None)
            if cell.borders:
                bd = sub(tcpr, "tcBorders")
                for side in ("top", "left", "bottom", "right"):
                    b = cell.borders.get(side)
                    if b is None:
                        sub(bd, side, val="nil")
                    else:
                        sub(bd, side, val=b.style, sz=max(2, min(96, round(b.width * 8))), space=0, color=b.color)
            if cell.shading:
                sub(tcpr, "shd", val="clear", color="auto", fill=cell.shading)
            blocks = cell.blocks if cell.blocks and isinstance(cell.blocks[-1], Paragraph) else [*cell.blocks, Paragraph(runs=[], line=1)]
            _blocks(tc, blocks, model)


def _blocks(parent: etree._Element, blocks: list[Block], model: DocModel, last_sect: Section | None = None) -> None:
    for i, b in enumerate(blocks):
        if isinstance(b, Table):
            _table(parent, b, model)
        else:
            _paragraph(parent, b, model, last_sect if i == len(blocks) - 1 else None)


def start_ids(ids: Ids) -> None:
    """Drawing ids must be unique across the document and its header/footer parts."""
    global _ids
    _ids = ids


def write_part(blocks: list[Block], kind: str, model: DocModel) -> bytes:
    """A header (kind "hdr") or footer ("ftr") part."""
    root = etree.Element(w(kind), nsmap=NSMAP_W)
    if not blocks or isinstance(blocks[-1], Table):
        blocks = [*blocks, Paragraph(runs=[], line=1)]
    _blocks(root, blocks, model)
    return to_bytes(root)


def write_numbering(model: DocModel) -> bytes:
    """numbering.xml: one abstractNum and one num per list (CT_Numbering order:
    all abstractNums, then all nums)."""
    root = etree.Element(w("numbering"), nsmap=NSMAP_W)
    for ld in model.lists:
        an = sub(root, "abstractNum", abstractNumId=ld.num_id)
        sub(an, "multiLevelType", val="singleLevel")
        lvl = sub(an, "lvl", ilvl=0)
        sub(lvl, "start", val=ld.start)
        sub(lvl, "numFmt", val=ld.fmt)
        sub(lvl, "suff", val="tab")
        sub(lvl, "lvlText", val=ld.lvl_text)
        sub(lvl, "lvlJc", val="left")
        ppr = sub(lvl, "pPr")
        ind = sub(ppr, "ind", left=twips(ld.left))
        if twips(ld.hanging) > 0:
            ind.set(w("hanging"), str(twips(ld.hanging)))
        elif twips(ld.hanging) < 0:
            ind.set(w("firstLine"), str(-twips(ld.hanging)))
        run = Run(ld.lvl_text, ld.family, ld.bold, False, ld.size, ld.color)
        _rpr(lvl, run, model.default_family, model.default_size)
    for ld in model.lists:
        num = sub(root, "num", numId=ld.num_id)
        sub(num, "abstractNumId", val=ld.num_id)
    return to_bytes(root)


def write_document(model: DocModel, ids: Ids | None = None) -> bytes:
    global _ids
    _ids = ids or Ids()
    root = etree.Element(w("document"), nsmap=NSMAP_W)
    body = sub(root, "body")
    last = len(model.sections) - 1
    for si, sect in enumerate(model.sections):
        blocks = sect.blocks or [Paragraph(runs=[])]
        if isinstance(blocks[-1], Table):
            blocks = [*blocks, Paragraph(runs=[], line=1)]
        # a section's properties live in its last paragraph, except the final section's (body-level)
        _blocks(body, blocks, model, sect if si != last else None)
    if model.sections:
        _sect_pr(body, model.sections[-1])
    return to_bytes(root)
