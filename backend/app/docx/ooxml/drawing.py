"""Floating objects: w:drawing / wp:anchor with a wps:wsp (custom-geometry shape
or text box) or a pic:pic (picture).

Every object is anchored to a paragraph (positionV relativeFrom="paragraph"),
horizontally to the margin, never to the page, so it moves with the text when
the document reflows. It floats behind the text (behindDoc) without wrapping.
Paint order is kept with relativeHeight (= the PDF paint order).
"""

from __future__ import annotations

from typing import Callable

from lxml import etree

from ..model import Anchored, Picture, Shape, TextBox
from .ns import A, PIC, R, WP, WPS, emu, w

URI_WPS = "http://schemas.microsoft.com/office/word/2010/wordprocessingShape"
URI_PIC = "http://schemas.openxmlformats.org/drawingml/2006/picture"
DASH = {"solid": None, "dash": "dash", "dot": "sysDot"}


def _el(parent, ns: str, tag: str, **attrs) -> etree._Element:
    el = etree.SubElement(parent, f"{{{ns}}}{tag}")
    for k, v in attrs.items():
        if v is not None:
            el.set(k, str(v))
    return el


class Ids:
    def __init__(self) -> None:
        self.n = 0

    def next(self) -> int:
        self.n += 1
        return self.n


def _color(parent, color: str, alpha: float) -> None:
    c = _el(parent, A, "srgbClr", val=color)
    if alpha < 0.999:
        _el(c, A, "alpha", val=max(0, min(100000, round(alpha * 100000))))


def _xfrm(parent, cx: int, cy: int, rot: float = 0.0, flip_h: bool = False, flip_v: bool = False) -> None:
    x = _el(parent, A, "xfrm", rot=round(rot * 60000) or None, flipH="1" if flip_h else None, flipV="1" if flip_v else None)
    _el(x, A, "off", x=0, y=0)
    _el(x, A, "ext", cx=cx, cy=cy)


def _shape_geometry(sp, s: Shape, cx: int, cy: int) -> None:
    geom = _el(sp, A, "custGeom")
    for tag in ("avLst", "gdLst", "ahLst", "cxnLst"):
        _el(geom, A, tag)
    _el(geom, A, "rect", l=0, t=0, r="r", b="b")
    lst = _el(geom, A, "pathLst")
    path = _el(lst, A, "path", w=max(cx, 1), h=max(cy, 1), fill=None if s.fill else "none", stroke="1" if s.stroke else "0")

    def pt(parent, x: float, y: float) -> None:
        _el(parent, A, "pt", x=emu(x - s.x), y=emu(y - s.y))

    for op in s.path:
        if op[0] == "M":
            pt(_el(path, A, "moveTo"), op[1], op[2])
        elif op[0] == "L":
            pt(_el(path, A, "lnTo"), op[1], op[2])
        elif op[0] == "C":
            c = _el(path, A, "cubicBezTo")
            pt(c, op[1], op[2])
            pt(c, op[3], op[4])
            pt(c, op[5], op[6])
        elif op[0] == "Z":
            _el(path, A, "close")


def _anchor(run, a: Anchored, ext_w: float, ext_h: float, ids: Ids, seq: int, name: str):
    drawing = etree.SubElement(run, w("drawing"))
    anc = _el(
        drawing,
        WP,
        "anchor",
        distT=0,
        distB=0,
        distL=0,
        distR=0,
        simplePos=0,
        relativeHeight=int(round(1024 + seq * 2)),
        behindDoc="1" if a.behind else "0",
        locked=0,
        layoutInCell=1,
        allowOverlap=1,
    )
    _el(anc, WP, "simplePos", x=0, y=0)
    ph = _el(anc, WP, "positionH", relativeFrom="margin")
    _el(ph, WP, "posOffset").text = str(emu(a.dx))
    pv = _el(anc, WP, "positionV", relativeFrom="paragraph")
    _el(pv, WP, "posOffset").text = str(emu(a.dy))
    _el(anc, WP, "extent", cx=max(emu(ext_w), 1), cy=max(emu(ext_h), 1))
    _el(anc, WP, "effectExtent", l=0, t=0, r=0, b=0)
    _el(anc, WP, "wrapNone")
    n = ids.next()
    _el(anc, WP, "docPr", id=n, name=f"{name} {n}")
    _el(anc, WP, "cNvGraphicFramePr")
    graphic = _el(anc, A, "graphic")
    return graphic, n


def write_anchored(p: etree._Element, a: Anchored, ids: Ids, write_paragraph: Callable) -> None:
    """Append a run holding the floating object to paragraph p."""
    run = etree.SubElement(p, w("r"))
    o = a.obj
    if isinstance(o, Picture):
        graphic, n = _anchor(run, a, o.w, o.h, ids, o.seq, "Picture")
        gd = _el(graphic, A, "graphicData", uri=URI_PIC)
        pic = _el(gd, PIC, "pic")
        nv = _el(pic, PIC, "nvPicPr")
        _el(nv, PIC, "cNvPr", id=n, name=o.name or f"image{n}.{o.ext}")
        _el(nv, PIC, "cNvPicPr")
        bf = _el(pic, PIC, "blipFill")
        _el(bf, A, "blip").set(f"{{{R}}}embed", o.rel_id)
        l, t, r, b = o.crop
        if any(v > 1e-4 for v in o.crop):
            _el(bf, A, "srcRect", l=round(l * 100000) or None, t=round(t * 100000) or None, r=round(r * 100000) or None, b=round(b * 100000) or None)
        _el(_el(bf, A, "stretch"), A, "fillRect")
        sp = _el(pic, PIC, "spPr")
        _xfrm(sp, max(emu(o.w), 1), max(emu(o.h), 1), flip_h=o.flip_h, flip_v=o.flip_v)
        _el(_el(sp, A, "prstGeom", prst="rect"), A, "avLst")
        return
    if isinstance(o, TextBox):
        # Word positions a rotated shape by its unrotated frame (rotated about its centre)
        fw, fh = o.w, o.h
        graphic, n = _anchor(run, a, fw, fh, ids, o.seq, "Text Box")
        gd = _el(graphic, A, "graphicData", uri=URI_WPS)
        wsp = _el(gd, WPS, "wsp")
        _el(wsp, WPS, "cNvSpPr", txBox="1")
        sp = _el(wsp, WPS, "spPr")
        _xfrm(sp, max(emu(fw), 1), max(emu(fh), 1), rot=o.rotation % 360)
        _el(_el(sp, A, "prstGeom", prst="rect"), A, "avLst")
        _el(sp, A, "noFill")
        _el(_el(sp, A, "ln"), A, "noFill")
        txbx = _el(wsp, WPS, "txbx")
        content = etree.SubElement(txbx, w("txbxContent"))
        for para in o.paragraphs:
            write_paragraph(content, para)
        _el(wsp, WPS, "bodyPr", rot=0, wrap="none", lIns=0, tIns=0, rIns=0, bIns=0, anchor="t")
        return
    s: Shape = o
    cx, cy = max(emu(s.w), 1), max(emu(s.h), 1)
    graphic, n = _anchor(run, a, s.w, s.h, ids, s.seq, "Shape")
    gd = _el(graphic, A, "graphicData", uri=URI_WPS)
    wsp = _el(gd, WPS, "wsp")
    _el(wsp, WPS, "cNvSpPr")
    sp = _el(wsp, WPS, "spPr")
    _xfrm(sp, cx, cy)
    _shape_geometry(sp, s, cx, cy)
    if s.fill:
        _color(_el(sp, A, "solidFill"), s.fill, s.fill_alpha)
    else:
        _el(sp, A, "noFill")
    if s.stroke:
        ln = _el(sp, A, "ln", w=max(emu(s.stroke_width), 1))
        _color(_el(ln, A, "solidFill"), s.stroke, s.stroke_alpha)
        if DASH.get(s.dash):
            _el(ln, A, "prstDash", val=DASH[s.dash])
    else:
        _el(_el(sp, A, "ln"), A, "noFill")
    _el(wsp, WPS, "bodyPr")
