"""Font resource extraction: font programs (PyMuPDF) + inspection (FontTools).

For every font object referenced by a page we store:
  * the embedded font program as an independent asset (assets/fonts/font-<xref>.<ext>)
  * dictionary facts (Subtype, BaseFont, Encoding, ToUnicode, descriptor flags)
  * font-program facts (glyph count, units/em, weight, italic angle, CFF kind)
  * the reconstruction strategy the program allows.

Strategies (consumed by reconstruction.fonts):
  cid-truetype   glyf-based program, re-embedded as Type0/CIDFontType2 Identity-H, CID == GID
  cid-cff        CID-keyed CFF, re-embedded as Type0/CIDFontType0, CID from the CFF charset
  simple-cff     name-keyed CFF (Type1C), re-embedded as simple Type1 font(s) with a
                 custom /Differences encoding built from the CFF charset (GID -> glyph name)
  simple-type1   Type1 (PFA/PFB) program, simple Type1 with /Differences from CharStrings order
  reference      font not embedded: same BaseFont name + encoding, viewer substitutes
  substitute     cannot reuse (Type3, unparsable): standard-14 font chosen from flags (inferred)
"""

from __future__ import annotations

import io
import re
from pathlib import Path
from typing import Any

import pymupdf

from ..schemas import FontResource
from .common import C, E, I, base_font_name

_BFCHAR_RE = re.compile(r"beginbfchar(.*?)endbfchar", re.S)
_BFRANGE_RE = re.compile(r"beginbfrange(.*?)endbfrange", re.S)
_HEX_RE = re.compile(r"<([0-9A-Fa-f]*)>|\[([^\]]*)\]")


def _hex_to_text(h: str) -> str:
    try:
        return bytes.fromhex(h).decode("utf-16-be", errors="ignore")
    except ValueError:
        return ""


def parse_tounicode(data: bytes) -> dict[int, str]:
    """Minimal ToUnicode CMap parser: code -> unicode string."""
    text = data.decode("latin-1", errors="ignore")
    out: dict[int, str] = {}
    for block in _BFCHAR_RE.findall(text):
        toks = re.findall(r"<([0-9A-Fa-f]*)>", block)
        for i in range(0, len(toks) - 1, 2):
            if toks[i]:
                out[int(toks[i], 16)] = _hex_to_text(toks[i + 1])
    for block in _BFRANGE_RE.findall(text):
        for line in block.strip().splitlines():
            m = re.match(r"\s*<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*(.*)$", line)
            if not m:
                continue
            lo, hi, rest = int(m.group(1), 16), int(m.group(2), 16), m.group(3).strip()
            if hi - lo > 65535:
                continue
            if rest.startswith("["):
                items = re.findall(r"<([0-9A-Fa-f]*)>", rest)
                for k, h in enumerate(items):
                    out[lo + k] = _hex_to_text(h)
            else:
                hm = re.match(r"<([0-9A-Fa-f]+)>", rest)
                if not hm:
                    continue
                base = hm.group(1)
                start = int(base, 16)
                for k in range(hi - lo + 1):
                    out[lo + k] = _hex_to_text(f"{start + k:0{len(base)}X}")
    return out


def _key(doc: pymupdf.Document, xref: int, key: str) -> tuple[str, str]:
    try:
        return doc.xref_get_key(xref, key)
    except Exception:
        return ("null", "null")


def _descendant_xref(doc: pymupdf.Document, xref: int) -> int | None:
    t, v = _key(doc, xref, "DescendantFonts")
    if t == "array":
        m = re.search(r"(\d+) 0 R", v)
        if m:
            return int(m.group(1))
    if t == "xref":
        arr = doc.xref_object(int(v.split()[0]))
        m = re.search(r"(\d+) 0 R", arr)
        if m:
            return int(m.group(1))
    return None


def _descriptor_xref(doc: pymupdf.Document, font_xref: int) -> int | None:
    t, v = _key(doc, font_xref, "FontDescriptor")
    if t == "xref":
        return int(v.split()[0])
    return None


def _inspect_sfnt(buf: bytes) -> dict[str, Any]:
    from fontTools.ttLib import TTFont

    f = TTFont(io.BytesIO(buf), lazy=True, fontNumber=0)
    info: dict[str, Any] = {"tables": sorted(f.keys())}
    info["num_glyphs"] = f["maxp"].numGlyphs if "maxp" in f else None
    info["units_per_em"] = f["head"].unitsPerEm if "head" in f else 1000
    info["outline"] = "glyf" if "glyf" in f else ("CFF" if "CFF " in f else ("CFF2" if "CFF2" in f else "unknown"))
    info["has_cmap"] = "cmap" in f
    if "OS/2" in f:
        info["weight_class"] = f["OS/2"].usWeightClass
    if "post" in f:
        info["italic_angle"] = float(f["post"].italicAngle)
    if "hhea" in f:
        info["ascent"] = f["hhea"].ascent
        info["descent"] = f["hhea"].descent
    if "head" in f:
        h = f["head"]
        info["bbox"] = [h.xMin, h.yMin, h.xMax, h.yMax]
    if "name" in f:
        try:
            info["family"] = f["name"].getDebugName(1)
            info["full_name"] = f["name"].getDebugName(4)
        except Exception:
            pass
    return info


def _inspect_cff(buf: bytes) -> dict[str, Any]:
    from fontTools.cffLib import CFFFontSet

    cff = CFFFontSet()
    cff.decompile(io.BytesIO(buf), otFont=None)
    top = cff[cff.fontNames[0]]
    is_cid = hasattr(top, "ROS")
    charset = list(top.charset) if hasattr(top, "charset") else []
    info: dict[str, Any] = {
        "cff_font_name": cff.fontNames[0],
        "cid_keyed": is_cid,
        "num_glyphs": len(charset),
        "font_matrix": [float(x) for x in getattr(top, "FontMatrix", [0.001, 0, 0, 0.001, 0, 0])],
        "bbox": [float(x) for x in getattr(top, "FontBBox", [0, 0, 0, 0])],
        "italic_angle": float(getattr(top, "ItalicAngle", 0)),
        "weight": getattr(top, "Weight", None),
    }
    if is_cid:
        info["ros"] = list(top.ROS)
    return info


def type1_glyph_order(buf: bytes) -> tuple[list[str], str | None]:
    """Glyph names of a Type1 program in CharStrings order (FreeType GID order,
    with .notdef moved to GID 0 as FreeType does)."""
    from fontTools.t1Lib import T1Font

    if buf[:1] == b"\x80":
        raise ValueError("PFB-segmented Type1 data is not supported")
    t1 = T1Font.__new__(T1Font)
    t1.data = buf
    t1.encoding = "ascii"
    t1.parse()
    names = list(t1.font["CharStrings"].keys())
    if ".notdef" in names and names[0] != ".notdef":
        i = names.index(".notdef")
        names[0], names[i] = names[i], names[0]
    return names, t1.font.get("FontName")


def _inspect_type1(buf: bytes) -> dict[str, Any]:
    names, font_name = type1_glyph_order(buf)
    return {"num_glyphs": len(names), "font_name": font_name}


def extract_fonts(doc: pymupdf.Document, out_dir: Path) -> tuple[list[FontResource], dict[int, dict[int, str]]]:
    """Extract every font referenced by any page. Returns resources and ToUnicode maps."""
    out_dir.mkdir(parents=True, exist_ok=True)
    fonts: dict[int, FontResource] = {}
    tounicode: dict[int, dict[int, str]] = {}
    for page in doc:
        for xref, ext, ftype, basefont, resname, encoding, *_ in page.get_fonts(full=True):
            if xref in fonts or xref <= 0:
                continue
            fonts[xref] = _build_font(doc, xref, ext, ftype, basefont, encoding, out_dir, tounicode)
    return list(fonts.values()), tounicode


def _build_font(doc, xref, ext, ftype, basefont, encoding, out_dir, tounicode) -> FontResource:
    notes: list[str] = []
    props: dict[str, Any] = {}
    fr = FontResource(
        id=f"font:{xref}",
        xref=xref,
        name=basefont or f"Font{xref}",
        base_name=base_font_name(basefont) or f"Font{xref}",
        subtype=ftype,
        encoding=encoding or "",
        embedded=ext not in ("n/a", "", None),
        file_ext=ext,
        subset=bool(basefont and basefont != base_font_name(basefont)),
    )
    props["subtype"] = E(ftype)
    props["base_font"] = E(basefont)
    props["encoding"] = E(encoding or "(font built-in)")

    # dictionary facts
    descendant = _descendant_xref(doc, xref) if ftype == "Type0" else None
    if descendant:
        props["descendant_subtype"] = E(_key(doc, descendant, "Subtype")[1].lstrip("/"))
        props["cid_to_gid_map"] = E(_key(doc, descendant, "CIDToGIDMap")[1])
    desc_xref = _descriptor_xref(doc, descendant or xref)
    if desc_xref:
        flags = _key(doc, desc_xref, "Flags")[1]
        try:
            fl = int(flags)
            props["descriptor_flags"] = E(fl)
            props["fixed_pitch"] = C(bool(fl & 1), "descriptor flag bit 1")
            props["serif"] = C(bool(fl & 2), "descriptor flag bit 2")
            props["italic"] = C(bool(fl & 64), "descriptor flag bit 7")
            props["force_bold"] = C(bool(fl & (1 << 18)), "descriptor flag bit 19")
        except ValueError:
            pass
        for k in ("ItalicAngle", "Ascent", "Descent", "CapHeight", "StemV", "FontWeight", "FontFamily"):
            t, v = _key(doc, desc_xref, k)
            if t != "null":
                props[k[0].lower() + k[1:]] = E(v)
        for k in ("FontFile", "FontFile2", "FontFile3"):
            t, v = _key(doc, desc_xref, k)
            if t == "xref":
                props["font_file_key"] = E(k)
                if k == "FontFile3":
                    sub = _key(doc, int(v.split()[0]), "Subtype")[1]
                    props["font_file_subtype"] = E(sub.lstrip("/"))
    tu_t, tu_v = _key(doc, xref, "ToUnicode")
    props["has_tounicode"] = E(tu_t == "xref")
    if tu_t == "xref":
        try:
            tounicode[xref] = parse_tounicode(doc.xref_stream(int(tu_v.split()[0])))
            props["tounicode_entries"] = C(len(tounicode[xref]))
        except Exception as exc:
            notes.append(f"ToUnicode unreadable: {exc}")

    # font program
    buf = b""
    if fr.embedded:
        try:
            _, ext2, _, buf = doc.extract_font(xref)
            fr.file_ext = ext2 or ext
        except Exception as exc:
            notes.append(f"Font program extraction failed: {exc}")
            buf = b""
    if buf:
        name = f"fonts/font-{xref}.{fr.file_ext}"
        (out_dir / f"font-{xref}.{fr.file_ext}").write_bytes(buf)
        fr.asset = name
        props["program_bytes"] = E(len(buf))
        try:
            if fr.file_ext in ("ttf", "otf"):
                info = _inspect_sfnt(buf)
                if info["outline"] == "glyf":
                    fr.strategy = "cid-truetype"
                elif info["outline"] == "CFF":
                    from fontTools.ttLib import TTFont

                    cffdata = TTFont(io.BytesIO(buf))["CFF "].compile(TTFont(io.BytesIO(buf)))
                    (out_dir / f"font-{xref}.cff").write_bytes(cffdata)
                    fr.asset = f"fonts/font-{xref}.cff"
                    cinfo = _inspect_cff(cffdata)
                    info.update({"cff": cinfo})
                    fr.strategy = "cid-cff" if cinfo["cid_keyed"] else "simple-cff"
                    notes.append("CFF table extracted from OpenType wrapper.")
                else:
                    notes.append(f"Unsupported outline format {info['outline']}.")
            elif fr.file_ext == "cff":
                info = _inspect_cff(buf)
                fr.strategy = "cid-cff" if info["cid_keyed"] else "simple-cff"
            elif fr.file_ext in ("pfa", "pfb", "t1"):
                info = _inspect_type1(buf)
                fr.strategy = "simple-type1"
            else:
                info = {}
                notes.append(f"Unknown font program type '{fr.file_ext}'.")
            for k, v in info.items():
                props[f"program_{k}"] = E(v, "read from embedded font program (FontTools)")
        except Exception as exc:
            notes.append(f"Font program could not be parsed by FontTools: {exc}")
            fr.strategy = "substitute"
    elif not fr.embedded:
        fr.strategy = "substitute" if ftype == "Type3" else "reference"
        if ftype == "Type3":
            notes.append("Type3 font: glyphs are content-stream procedures; not reconstructed natively.")
        else:
            notes.append("Font program is not embedded; the viewer substitutes a font for this name.")

    fr.reusable = fr.strategy not in ("substitute",)
    props["strategy"] = C(fr.strategy, "reconstruction strategy chosen from program type")
    # weight/style hints from the name (inferred)
    low = fr.base_name.lower()
    props["name_bold"] = I(any(k in low for k in ("bold", "black", "heavy", "semibold", "demi")), "from font name")
    props["name_italic"] = I(any(k in low for k in ("italic", "oblique")), "from font name")
    fr.properties = props
    fr.notes = notes
    return fr
