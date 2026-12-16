"""word/document.xml: sections, paragraphs and runs.

Children are appended in schema order (CT_PPr, CT_RPr, CT_SectPr).

Template tags (API fields) become content controls (w:sdt, rich text, tag = the
field's tag): around whole paragraphs when every visible run of consecutive
paragraphs has the same tag, otherwise around the tagged runs inside a
paragraph; a repeating table row is wrapped as a whole (CT_SdtRow).
"""

from __future__ import annotations

from collections import Counter

from lxml import etree

from ..model import Block, DocModel, Paragraph, Run, Section, Table
from .drawing import Ids, write_anchored
from .ns import NSMAP_W, R, XML, half_points, sub, to_bytes, twips, w

_ids = Ids()  # drawing object ids, unique per document (reset by write_document)
_sdt = {"next": 1}  # content control ids, unique across the document and its parts
controls: Counter = Counter()  # tag -> content controls written (read by the engine)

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


def _sdt_open(parent: etree._Element, tag: str, model: DocModel) -> etree._Element:
    """A content control (CT_SdtPr: alias, tag, id; no type element = rich text,
    which keeps the runs' own formatting); returns its sdtContent."""
    sdt = sub(parent, "sdt")
    pr = sub(sdt, "sdtPr")
    sub(pr, "alias", val=model.field_labels.get(tag) or tag)
    sub(pr, "tag", val=tag)
    sub(pr, "id", val=_sdt["next"])
    _sdt["next"] += 1
    controls[tag] += 1
    return sub(sdt, "sdtContent")


def _para_tag(para: Paragraph) -> str | None:
    """The tag of a paragraph whose visible runs all belong to one field."""
    tags = {r.tag for r in para.runs if r.text.strip()}
    return tags.pop() if len(tags) == 1 and None not in tags else None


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


def _paragraph(parent: etree._Element, para: Paragraph, model: DocModel, sect: Section | None = None, whole: bool = False) -> None:
    """whole: the paragraph is inside a block-level content control (no run-level ones)."""
    p = sub(parent, "p")
    _ppr(p, para, sect)
    for a in para.floats:
        write_anchored(p, a, _ids, lambda parent, q: _paragraph(parent, q, model))
    target, open_tag = p, None
    for run in para.runs:
        tag = None if whole else run.tag
        if tag != open_tag:
            target = _sdt_open(p, tag, model) if tag else p
            open_tag = tag
        _run(target, run, model)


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
        tag = t.row_tags.get(ri)
        tr = sub(_sdt_open(tbl, tag, model) if tag else tbl, "tr")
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
    i = 0
    while i < len(blocks):
        b = blocks[i]
        if isinstance(b, Table):
            _table(parent, b, model)
            i += 1
            continue
        sect = last_sect if i == len(blocks) - 1 else None
        # a paragraph that anchors objects keeps run-level controls, so filling never removes them
        tag = _para_tag(b) if sect is None and not b.floats else None
        if tag is None:
            _paragraph(parent, b, model, sect)
            i += 1
            continue
        # consecutive whole paragraphs of one field: one block-level control
        j = i + 1
        while j < len(blocks) - (1 if last_sect else 0) and isinstance(blocks[j], Paragraph) and not blocks[j].floats and _para_tag(blocks[j]) == tag:
            j += 1
        content = _sdt_open(parent, tag, model)
        for q in blocks[i:j]:
            _paragraph(content, q, model, whole=True)
        i = j


def start_ids(ids: Ids, reset_controls: bool = False) -> None:
    """Drawing ids must be unique across the document and its header/footer parts.
    reset_controls: start a new document (content control ids and counts)."""
    global _ids
    _ids = ids
    if reset_controls:
        _sdt["next"] = 1
        controls.clear()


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
    if ids is None:
        start_ids(Ids(), reset_controls=True)
    else:
        _ids = ids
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
