"""Font conversion for the .docx (M5): CFF and Type3 programs -> TrueType.

Word embeds TrueType outlines only. Two kinds of program are converted:

* CFF (``FontFile3 /Type1C``, simple fonts): the charstrings are drawn into
  TrueType glyphs (cubic curves approximated by quadratics, ``cu2qu``) in the
  program's own glyph order, so the extraction's glyph ids still index them.
* Type3: every glyph is a content-stream procedure. Procedures that only fill
  paths (``m l c v y re h`` then ``f``/``F``/``f*``, after ``d0``/``d1``) are
  taken through the font matrix into TrueType glyphs. Anything else (strokes,
  images, colour changes, nested transforms) makes the font unsupported.

The output is a minimal TrueType font (head, hhea, maxp, glyf/loca, hmtx,
OS/2, post, name); ``fonts.repair_truetype`` then writes the Unicode cmap,
names and style bits as for any embedded TrueType font.
"""

from __future__ import annotations

import io
import statistics
from dataclasses import dataclass, field

from fontTools.cffLib import CFFFontSet
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.cu2quPen import Cu2QuPen
from fontTools.pens.ttGlyphPen import TTGlyphPen

MAX_ERR = 1.0  # font units: largest distance between a cubic and its quadratic approximation
TYPE3_UPM = 2048  # units per em of converted Type3 faces (several font matrices merge into one)
# A converted program carries no licence bits of its own (CFF has no OS/2 table):
# the PDF embedded it, and it is embedded again for editing (fsType "editable").
FS_TYPE = 0x0008


class Unsupported(ValueError):
    """The program cannot be converted (the reason is the message)."""


def _glyph(draw) -> object:
    pen = TTGlyphPen(None)
    draw(Cu2QuPen(pen, MAX_ERR, reverse_direction=False))
    return pen.glyph()


def build_ttf(order: list[str], glyphs: dict, advances: dict[str, int], upm: int, ascent: int, descent: int, family: str) -> bytes:
    """A minimal TrueType font. ascent/descent: positive font units (winAscent/winDescent)."""
    fb = FontBuilder(upm, isTTF=True)
    fb.setupGlyphOrder(order)
    fb.setupCharacterMap({})
    fb.setupGlyf(glyphs)
    glyf = fb.font["glyf"]
    metrics = {}
    for g in order:
        gl = glyf[g]
        gl.recalcBounds(glyf)
        metrics[g] = (max(0, int(round(advances.get(g, 0)))), gl.xMin if gl.numberOfContours else 0)
    fb.setupHorizontalMetrics(metrics)
    fb.setupHorizontalHeader(ascent=ascent, descent=-descent)
    fb.setupNameTable({"familyName": family, "styleName": "Regular"})
    fb.setupOS2(
        sTypoAscender=ascent,
        sTypoDescender=-descent,
        sTypoLineGap=0,
        usWinAscent=ascent,
        usWinDescent=descent,
        fsType=FS_TYPE,
        achVendID="PDFX",
    )
    fb.setupPost()
    out = io.BytesIO()
    fb.save(out)
    return out.getvalue()


# ----------------------------------------------------------------------- CFF


def cff_to_ttf(buf: bytes, observed_adv: dict[int, float], ascent: float | None, descent: float | None, family: str) -> bytes:
    """observed_adv: glyph id -> advance in font units as the PDF drew it (wins over the charstring width).
    ascent/descent: the font descriptor's (font units, descent negative), else the program's bbox."""
    cff = CFFFontSet()
    cff.decompile(io.BytesIO(buf), None)
    top = cff[cff.fontNames[0]]
    if hasattr(top, "ROS"):
        raise Unsupported("CID-keyed CFF (glyph ids are CIDs; not verified)")
    fm = list(getattr(top, "FontMatrix", [0.001, 0, 0, 0.001, 0, 0]))
    if fm[1] or fm[2] or abs(fm[0] - fm[3]) > 1e-9 or fm[0] <= 0:
        raise Unsupported(f"non-uniform font matrix {fm}")
    upm = int(round(1 / fm[0]))
    order = top.getGlyphOrder()
    cs = top.CharStrings
    glyphs, advances = {}, {}
    for gid, name in enumerate(order):
        c = cs[name]
        glyphs[name] = _glyph(c.draw)
        adv = observed_adv.get(gid)
        advances[name] = adv if adv is not None else (getattr(c, "width", 0) or 0)
    bbox = list(getattr(top, "FontBBox", [0, -200, 1000, 800]))
    asc = int(round(ascent if ascent else bbox[3]))
    desc = int(round(-(descent if descent else bbox[1])))
    return build_ttf(order, glyphs, advances, upm, max(asc, 1), max(desc, 0), family)


# --------------------------------------------------------------------- Type3


@dataclass
class Type3Glyph:
    draw: object  # pen -> None, in TYPE3_UPM units, y up
    advance: float  # TYPE3_UPM units
    bounds: tuple | None = None  # for comparing glyphs of two subsets


@dataclass
class Type3Font:
    """One Type3 font's glyphs, keyed by Unicode (from ToUnicode and the extracted text)."""

    glyphs: dict[int, Type3Glyph] = field(default_factory=dict)
    ascent: float = 0.0  # TYPE3_UPM units, from the font bbox
    descent: float = 0.0


FILL = {"f", "F", "f*"}
PATH = {"m", "l", "c", "v", "y", "re", "h"}


def _parse_proc(ops, ma: float, md: float, me: float, mf: float):
    """(advance in glyph space, path segments in TYPE3_UPM units) of one CharProc."""
    import pikepdf  # noqa: F401  (operands are pikepdf objects)

    wx = None
    contours: list[list[tuple]] = []  # filled contours
    cur: list[tuple] = []  # current path: list of contours
    path: list[list[tuple]] = []
    pt = (0.0, 0.0)
    start = (0.0, 0.0)

    def T(x, y):
        return ((float(x) * ma + me) * TYPE3_UPM, (float(y) * md + mf) * TYPE3_UPM)

    for operands, op in ops:
        op = str(op)
        if op in ("d0", "d1"):
            wx = float(operands[0])
            continue
        if op not in PATH and op not in FILL and op != "n":
            raise Unsupported(f"glyph procedure uses '{op}' (only filled paths are converted)")
        if op == "m":
            cur = [("M", T(*operands))]
            path.append(cur)
            pt = start = (float(operands[0]), float(operands[1]))
        elif op == "l":
            cur.append(("L", T(*operands)))
            pt = (float(operands[0]), float(operands[1]))
        elif op == "c":
            a = [float(v) for v in operands]
            cur.append(("C", T(a[0], a[1]), T(a[2], a[3]), T(a[4], a[5])))
            pt = (a[4], a[5])
        elif op == "v":
            a = [float(v) for v in operands]
            cur.append(("C", T(*pt), T(a[0], a[1]), T(a[2], a[3])))
            pt = (a[2], a[3])
        elif op == "y":
            a = [float(v) for v in operands]
            cur.append(("C", T(a[0], a[1]), T(a[2], a[3]), T(a[2], a[3])))
            pt = (a[2], a[3])
        elif op == "re":
            x, y, w, h = (float(v) for v in operands)
            path.append([("M", T(x, y)), ("L", T(x + w, y)), ("L", T(x + w, y + h)), ("L", T(x, y + h))])
            pt = start = (x, y)
            cur = path[-1]
        elif op == "h":
            pt = start
        elif op in FILL:
            contours += [c for c in path if len(c) > 1]
            path, cur = [], []
        elif op == "n":
            path, cur = [], []
    if wx is None:
        raise Unsupported("glyph procedure without d0/d1")
    return wx, contours


def _drawer(contours):
    def draw(pen):
        for c in contours:
            first = c[0][1]
            pen.moveTo(first)
            last = first
            for seg in c[1:]:
                if seg[0] == "L":
                    if seg[1] != last:
                        pen.lineTo(seg[1])
                    last = seg[1]
                else:
                    pen.curveTo(seg[1], seg[2], seg[3])
                    last = seg[3]
            pen.closePath()

    return draw


def _bounds(contours) -> tuple | None:
    xs = [p[0] for c in contours for seg in c for p in seg[1:]]
    ys = [p[1] for c in contours for seg in c for p in seg[1:]]
    return (min(xs), min(ys), max(xs), max(ys)) if xs else None


def read_type3(font, observed: dict[int, int], observed_adv: dict[int, float]) -> Type3Font:
    """font: the Type3 font dictionary (pikepdf). observed: unicode -> character code
    (the extraction's glyph id for Type3 text); observed_adv: code -> advance in
    text-space units per em (as drawn). ToUnicode adds the codes not drawn."""
    import pikepdf

    from ..extraction.fonts import parse_tounicode

    fm = [float(v) for v in font.FontMatrix]
    if abs(fm[1]) > 1e-9 or abs(fm[2]) > 1e-9:
        raise Unsupported(f"skewed or rotated font matrix {fm}")
    ma, md, me, mf = fm[0], fm[3], fm[4], fm[5]
    names: dict[int, str] = {}
    enc = font.get("/Encoding")
    if isinstance(enc, pikepdf.Dictionary) and "/Differences" in enc:
        code = 0
        for x in enc.Differences:
            if isinstance(x, pikepdf.Name):
                names[code] = str(x)[1:]
                code += 1
            else:
                code = int(x)
    if not names:
        raise Unsupported("no /Differences encoding (character codes cannot be tied to glyph procedures)")
    uni: dict[int, int] = {}
    if "/ToUnicode" in font:
        for code, text in parse_tounicode(font.ToUnicode.read_bytes()).items():
            if len(text) == 1:
                uni.setdefault(ord(text), code)
    uni.update(observed)  # what was drawn wins
    procs = font.CharProcs
    out = Type3Font()
    bb = [float(v) for v in font.FontBBox]
    ys = sorted(((bb[1] * md + mf) * TYPE3_UPM, (bb[3] * md + mf) * TYPE3_UPM))
    out.descent, out.ascent = max(0.0, -ys[0]), max(0.0, ys[1])
    for u, code in uni.items():
        name = names.get(code)
        if name is None or f"/{name}" not in procs:
            continue
        wx, contours = _parse_proc(pikepdf.parse_content_stream(procs[f"/{name}"]), ma, md, me, mf)
        adv = observed_adv.get(code)
        out.glyphs[u] = Type3Glyph(_drawer(contours), adv * TYPE3_UPM if adv is not None else wx * ma * TYPE3_UPM, _bounds(contours))
    if not out.glyphs:
        raise Unsupported("no glyph procedure reached from the text")
    return out


def same_glyph(a: Type3Glyph, b: Type3Glyph, tol: float = 2.0) -> bool:
    if abs(a.advance - b.advance) > tol:
        return False
    if a.bounds is None or b.bounds is None:
        return a.bounds == b.bounds
    return all(abs(x - y) <= tol for x, y in zip(a.bounds, b.bounds))


def type3_to_ttf(fonts: list[Type3Font], family: str) -> tuple[bytes, dict[int, int]]:
    """One TrueType face from several Type3 subsets of it. Returns the program and
    unicode -> glyph id (the observed mapping for ``repair_truetype``)."""
    merged: dict[int, Type3Glyph] = {}
    for f in fonts:
        for u, g in f.glyphs.items():
            merged.setdefault(u, g)
    order = [".notdef"] + [f"uni{u:04X}" if u <= 0xFFFF else f"u{u:05X}" for u in sorted(merged)]
    glyphs = {".notdef": _glyph(lambda pen: None)}
    advances = {".notdef": TYPE3_UPM // 2}
    for u, name in zip(sorted(merged), order[1:]):
        glyphs[name] = _glyph(merged[u].draw)
        advances[name] = merged[u].advance
    asc = int(round(max(f.ascent for f in fonts))) or int(TYPE3_UPM * 0.8)
    desc = int(round(max(f.descent for f in fonts))) or int(TYPE3_UPM * 0.2)
    prog = build_ttf(order, glyphs, advances, TYPE3_UPM, asc, desc, family)
    return prog, {u: i + 1 for i, u in enumerate(sorted(merged))}


def median_adv(values: list[float]) -> float:
    return statistics.median(values)
