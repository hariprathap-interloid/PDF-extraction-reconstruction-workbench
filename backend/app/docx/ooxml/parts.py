"""styles.xml, settings.xml and fontTable.xml (+ its relationships)."""

from __future__ import annotations

from dataclasses import dataclass

from lxml import etree

from ..model import DocModel
from .ns import NSMAP_W, half_points, r, sub, to_bytes, w


def write_styles(model: DocModel) -> bytes:
    root = etree.Element(w("styles"), nsmap=NSMAP_W)
    dd = sub(root, "docDefaults")
    rpr = sub(sub(dd, "rPrDefault"), "rPr")
    f = model.default_family
    sub(rpr, "rFonts", ascii=f, hAnsi=f, cs=f, eastAsia=f)
    sub(rpr, "kern", val=0)
    hp = half_points(model.default_size)
    sub(rpr, "sz", val=hp)
    sub(rpr, "szCs", val=hp)
    sub(rpr, "lang", val="en-US", eastAsia="en-US", bidi="ar-SA")
    ppr = sub(sub(dd, "pPrDefault"), "pPr")
    # Fidelity defaults: no widow/orphan control (it moves lines between pages),
    # no East-Asian auto spacing, no paragraph spacing unless set.
    sub(ppr, "widowControl", val=0)
    sub(ppr, "autoSpaceDE", val=0)
    sub(ppr, "autoSpaceDN", val=0)
    sub(ppr, "spacing", after=0, line=240, lineRule="auto")

    st = sub(root, "style", type="paragraph", default=1, styleId="Normal")
    sub(st, "name", val="Normal")
    sub(st, "qFormat")
    st = sub(root, "style", type="character", default=1, styleId="DefaultParagraphFont")
    sub(st, "name", val="Default Paragraph Font")
    sub(st, "uiPriority", val=1)
    sub(st, "semiHidden")
    sub(st, "unhideWhenUsed")
    st = sub(root, "style", type="table", default=1, styleId="TableNormal")
    sub(st, "name", val="Normal Table")
    sub(st, "uiPriority", val=99)
    sub(st, "semiHidden")
    sub(st, "unhideWhenUsed")
    tbl = sub(sub(st, "tblPr"), "tblCellMar")
    for side in ("top", "left", "bottom", "right"):
        sub(tbl, side, w=0, type="dxa")
    st = sub(root, "style", type="numbering", default=1, styleId="NoList")
    sub(st, "name", val="No List")
    sub(st, "uiPriority", val=99)
    sub(st, "semiHidden")
    sub(st, "unhideWhenUsed")
    return to_bytes(root)


def write_settings() -> bytes:
    root = etree.Element(w("settings"), nsmap=NSMAP_W)
    sub(root, "zoom", percent=100)
    sub(root, "embedTrueTypeFonts")
    sub(root, "defaultTabStop", val=720)
    sub(root, "characterSpacingControl", val="doNotCompress")
    compat = sub(root, "compat")
    sub(compat, "compatSetting", name="compatibilityMode", uri="http://schemas.microsoft.com/office/word", val=15)
    return to_bytes(root)


@dataclass
class EmbeddedFace:
    rel_id: str
    font_key: str
    bold: bool
    italic: bool
    subset: bool


@dataclass
class FontEntry:
    family: str
    serif: bool = False
    mono: bool = False
    faces: list[EmbeddedFace] | None = None


def write_font_table(entries: list[FontEntry]) -> bytes:
    root = etree.Element(w("fonts"), nsmap=NSMAP_W)
    order = {(False, False): "embedRegular", (True, False): "embedBold", (False, True): "embedItalic", (True, True): "embedBoldItalic"}
    for e in entries:
        f = sub(root, "font", name=e.family)
        sub(f, "charset", val="00")
        sub(f, "family", val="modern" if e.mono else "roman" if e.serif else "swiss")
        sub(f, "pitch", val="fixed" if e.mono else "variable")
        faces = sorted(e.faces or [], key=lambda x: list(order).index((x.bold, x.italic)))
        for face in faces:
            el = sub(f, order[(face.bold, face.italic)])
            el.set(r("id"), face.rel_id)
            el.set(w("fontKey"), face.font_key)
            if face.subset:
                el.set(w("subsetted"), "1")
    return to_bytes(root)
