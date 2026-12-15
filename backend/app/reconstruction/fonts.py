"""Rebuild PDF font resources from extracted font programs (assets) + JSON.

Glyphs are addressed by the glyph id that MuPDF reported for each character
(``glyphs`` property of text elements), so subset fonts without a usable
Unicode cmap still render the right glyph shapes.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import pikepdf
import pymupdf

STD14 = {
    ("sans", False, False): "Helvetica",
    ("sans", True, False): "Helvetica-Bold",
    ("sans", False, True): "Helvetica-Oblique",
    ("sans", True, True): "Helvetica-BoldOblique",
    ("serif", False, False): "Times-Roman",
    ("serif", True, False): "Times-Bold",
    ("serif", False, True): "Times-Italic",
    ("serif", True, True): "Times-BoldItalic",
    ("mono", False, False): "Courier",
    ("mono", True, False): "Courier-Bold",
    ("mono", False, True): "Courier-Oblique",
    ("mono", True, True): "Courier-BoldOblique",
}
_MUPDF_STD = {
    "Helvetica": "helv", "Helvetica-Bold": "hebo", "Helvetica-Oblique": "heit", "Helvetica-BoldOblique": "hebi",
    "Times-Roman": "tiro", "Times-Bold": "tibo", "Times-Italic": "tiit", "Times-BoldItalic": "tibi",
    "Courier": "cour", "Courier-Bold": "cobo", "Courier-Oblique": "coit", "Courier-BoldOblique": "cobi",
}
_STD14_NAMES = set(_MUPDF_STD) | {"Symbol", "ZapfDingbats"}


def _pdfname(s: str) -> pikepdf.Name:
    s = re.sub(r"[^A-Za-z0-9+\-_.]", "", s) or "Font"
    return pikepdf.Name("/" + s)


def _encode_simple(uc: int, encoding: str) -> int | None:
    ch = chr(uc) if uc > 0 else "?"
    codec = {"MacRomanEncoding": "mac_roman", "StandardEncoding": "latin-1"}.get(encoding, "cp1252")
    try:
        b = ch.encode(codec)
        return b[0] if len(b) == 1 else None
    except UnicodeEncodeError:
        return None


def _tounicode_cmap(pairs: dict[int, str], two_byte: bool) -> bytes:
    lines = [
        "/CIDInit /ProcSet findresource begin", "12 dict begin", "begincmap",
        "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def",
        "/CMapName /Adobe-Identity-UCS def", "/CMapType 2 def", "1 begincodespacerange",
        "<0000> <FFFF>" if two_byte else "<00> <FF>", "endcodespacerange",
    ]
    items = sorted((k, v) for k, v in pairs.items() if v)
    fmt = "{:04X}" if two_byte else "{:02X}"
    for i in range(0, len(items), 100):
        chunk = items[i : i + 100]
        lines.append(f"{len(chunk)} beginbfchar")
        for code, text in chunk:
            u = text.encode("utf-16-be").hex().upper()
            lines.append(f"<{fmt.format(code)}> <{u}>")
        lines.append("endbfchar")
    lines += ["endcmap", "CMapName currentdict /CMap defineresource pop", "end", "end"]
    return "\n".join(lines).encode("ascii")


@dataclass
class EncodedGlyph:
    res_name: str  # resource name in /Font dict
    code: bytes
    width: float  # in 1000-unit text space, as declared in the PDF font


@dataclass
class FontBuilder:
    """Builds the font dictionaries for one extracted font resource (or substitute)."""

    pdf: pikepdf.Pdf
    key: str  # unique key for resources
    strategy: str
    font: dict[str, Any] | None  # FontResource json (None for pure substitutes)
    asset_reader: Callable[[str], bytes]
    std_name: str | None = None
    widths: dict[int, float] = field(default_factory=dict)  # gid -> width (1000 units)
    used: dict[int, str] = field(default_factory=dict)  # gid (or code) -> unicode text
    chunks: list[dict[int, int]] = field(default_factory=list)  # simple fonts: gid -> code, per chunk
    glyph_names: list[str] | None = None
    cid_of_gid: list[int] | None = None
    notes: list[str] = field(default_factory=list)
    _program: bytes | None = None
    _units_per_em: float = 1000.0
    _sfnt_advances: dict[int, float] | None = None
    _std_font: pymupdf.Font | None = None

    # ------------------------------------------------------------- set-up
    def prepare(self) -> None:
        s = self.strategy
        try:
            if s in ("cid-truetype", "cid-cff", "simple-cff", "simple-type1"):
                self._program = self.asset_reader(self.font["asset"])
            if s == "cid-truetype":
                from fontTools.ttLib import TTFont

                tt = TTFont(io.BytesIO(self._program), lazy=True)
                self._units_per_em = float(tt["head"].unitsPerEm)
                order = tt.getGlyphOrder()
                hmtx = tt["hmtx"]
                self._sfnt_advances = {i: hmtx[n][0] * 1000.0 / self._units_per_em for i, n in enumerate(order) if n in hmtx.metrics}
            elif s in ("cid-cff", "simple-cff"):
                from fontTools.cffLib import CFFFontSet

                cff = CFFFontSet()
                cff.decompile(io.BytesIO(self._program), otFont=None)
                top = cff[cff.fontNames[0]]
                charset = list(top.charset)
                self.glyph_names = charset
                if s == "cid-cff":
                    self.cid_of_gid = [0 if n == ".notdef" else int(re.sub(r"\D", "", n) or 0) for n in charset]
                fm = getattr(top, "FontMatrix", [0.001])
                scale = float(fm[0]) * 1000.0 if fm and fm[0] else 1.0
                adv = {}
                cs = top.CharStrings
                for gid, name in enumerate(charset):
                    try:
                        c = cs[name]
                        c.decompile()
                        from fontTools.pens.basePen import NullPen

                        c.draw(NullPen())
                        if getattr(c, "width", None) is not None:
                            adv[gid] = float(c.width) * scale
                    except Exception:
                        pass
                self._sfnt_advances = adv
            elif s == "simple-type1":
                from ..extraction.fonts import type1_glyph_order

                self.glyph_names, _ = type1_glyph_order(self._program)
            elif s == "substitute" and self.std_name:
                self._std_font = pymupdf.Font(_MUPDF_STD.get(self.std_name, "helv"))
        except Exception as exc:
            self.notes.append(f"{s} preparation failed ({exc}); substituting a standard font.")
            self.strategy = "substitute"
            self.std_name = self.std_name or "Helvetica"
            self._std_font = pymupdf.Font(_MUPDF_STD.get(self.std_name, "helv"))

    # ------------------------------------------------------------- glyphs
    def _width_for(self, gid: int, observed: float | None) -> float:
        if self._sfnt_advances and gid in self._sfnt_advances:
            return round(self._sfnt_advances[gid], 3)
        if observed is not None:
            return round(observed, 3)
        return 500.0

    def encode(self, uc: int, gid: int, observed_w: float | None) -> EncodedGlyph:
        """Return the code (and declared width) to show this glyph."""
        text = chr(uc) if uc > 0 else ""
        s = self.strategy
        if s in ("cid-truetype", "cid-cff"):
            cid = gid if s == "cid-truetype" else (self.cid_of_gid[gid] if self.cid_of_gid and gid < len(self.cid_of_gid) else gid)
            w = self._width_for(gid, observed_w)
            self.widths.setdefault(cid, w)
            self.used.setdefault(cid, text)
            return EncodedGlyph(self.key, cid.to_bytes(2, "big"), self.widths[cid])
        if s in ("simple-cff", "simple-type1"):
            for ci, chunk in enumerate(self.chunks):
                if gid in chunk:
                    return EncodedGlyph(f"{self.key}c{ci}", bytes([chunk[gid]]), self.widths[gid])
            if not self.chunks or len(self.chunks[-1]) >= 255:
                self.chunks.append({})
            ci = len(self.chunks) - 1
            code = len(self.chunks[ci]) + 1
            self.chunks[ci][gid] = code
            self.widths[gid] = self._width_for(gid, observed_w)
            self.used[gid] = text
            return EncodedGlyph(f"{self.key}c{ci}", bytes([code]), self.widths[gid])
        # reference / substitute: single-byte encoding from Unicode
        enc = (self.font or {}).get("encoding") or "WinAnsiEncoding"
        if enc not in ("WinAnsiEncoding", "MacRomanEncoding", "StandardEncoding"):
            enc = "WinAnsiEncoding"
        code = _encode_simple(uc, enc)
        if code is None:
            code = 63  # '?'
            self.notes.append(f"U+{uc:04X} not encodable in {enc}")
        if s == "substitute" and self._std_font is not None:
            w = self._std_font.glyph_advance(uc if code != 63 else 63) * 1000.0
        else:
            w = observed_w if observed_w is not None else 500.0
        self.widths.setdefault(code, round(w, 3))
        self.used.setdefault(code, text)
        return EncodedGlyph(self.key, bytes([code]), self.widths[code])

    # ------------------------------------------------------------- output
    def _descriptor(self, name: pikepdf.Name, file_key: str | None, file_stream: pikepdf.Stream | None) -> pikepdf.Dictionary:
        p = (self.font or {}).get("properties", {})

        def num(k: str, default: float) -> float:
            try:
                return float(str(p[k]["value"]))
            except Exception:
                return default

        bbox = p.get("program_bbox", {}).get("value") or [0, -200, 1000, 900]
        upm = self._units_per_em
        if self.strategy == "cid-truetype":
            bbox = [round(v * 1000 / upm) for v in bbox]
        flags = int(num("descriptor_flags", 32))
        d = pikepdf.Dictionary(
            Type=pikepdf.Name.FontDescriptor,
            FontName=name,
            Flags=flags,
            FontBBox=[float(v) for v in bbox],
            ItalicAngle=num("italicAngle", 0),
            Ascent=num("ascent", 800),
            Descent=num("descent", -200),
            CapHeight=num("capHeight", 700),
            StemV=num("stemV", 80),
        )
        if file_key and file_stream is not None:
            d[pikepdf.Name("/" + file_key)] = file_stream
        return d

    def build(self) -> dict[str, pikepdf.Object]:
        """Return {resource name: font dictionary}."""
        pdf = self.pdf
        s = self.strategy
        f = self.font or {}
        base = _pdfname(f.get("name") or self.std_name or "Font")
        out: dict[str, pikepdf.Object] = {}
        if s == "cid-truetype" or s == "cid-cff":
            if s == "cid-truetype":
                ff = pikepdf.Stream(pdf, self._program)
                ff[pikepdf.Name.Length1] = len(self._program)
                desc = self._descriptor(base, "FontFile2", ff)
                sub = pikepdf.Name.CIDFontType2
            else:
                ff = pikepdf.Stream(pdf, self._program)
                ff[pikepdf.Name.Subtype] = pikepdf.Name.CIDFontType0C
                desc = self._descriptor(base, "FontFile3", ff)
                sub = pikepdf.Name.CIDFontType0
            w_arr = pikepdf.Array()
            for cid in sorted(self.widths):
                w_arr.append(cid)
                w_arr.append(pikepdf.Array([self.widths[cid]]))
            cidfont = pikepdf.Dictionary(
                Type=pikepdf.Name.Font,
                Subtype=sub,
                BaseFont=base,
                CIDSystemInfo=pikepdf.Dictionary(Registry=pikepdf.String("Adobe"), Ordering=pikepdf.String("Identity"), Supplement=0),
                FontDescriptor=pdf.make_indirect(desc),
                DW=1000,
                W=w_arr,
            )
            if s == "cid-truetype":
                cidfont[pikepdf.Name.CIDToGIDMap] = pikepdf.Name.Identity
            t0 = pikepdf.Dictionary(
                Type=pikepdf.Name.Font,
                Subtype=pikepdf.Name.Type0,
                BaseFont=base,
                Encoding=pikepdf.Name("/Identity-H"),
                DescendantFonts=[pdf.make_indirect(cidfont)],
                ToUnicode=pikepdf.Stream(pdf, _tounicode_cmap(self.used, True)),
            )
            out[self.key] = pdf.make_indirect(t0)
            return out
        if s in ("simple-cff", "simple-type1"):
            ff = pikepdf.Stream(pdf, self._program)
            if s == "simple-cff":
                ff[pikepdf.Name.Subtype] = pikepdf.Name.Type1C
                fkey = "FontFile3"
            else:
                fkey = "FontFile"
                idx = self._program.find(b"eexec")
                l1 = idx + 5
                while l1 < len(self._program) and self._program[l1 : l1 + 1] in (b"\r", b"\n", b" "):
                    l1 += 1
                ff[pikepdf.Name.Length1] = l1
                ff[pikepdf.Name.Length2] = len(self._program) - l1
                ff[pikepdf.Name.Length3] = 0
            desc = pdf.make_indirect(self._descriptor(base, fkey, ff))
            for ci, chunk in enumerate(self.chunks):
                inv = {code: gid for gid, code in chunk.items()}
                n = max(inv) if inv else 1
                diffs = pikepdf.Array([1])
                widths = pikepdf.Array()
                for code in range(1, n + 1):
                    gid = inv.get(code, 0)
                    nm = self.glyph_names[gid] if self.glyph_names and gid < len(self.glyph_names) else ".notdef"
                    diffs.append(pikepdf.Name("/" + nm))
                    widths.append(self.widths.get(gid, 0))
                fd = pikepdf.Dictionary(
                    Type=pikepdf.Name.Font,
                    Subtype=pikepdf.Name.Type1,
                    BaseFont=base,
                    FirstChar=1,
                    LastChar=n,
                    Widths=widths,
                    Encoding=pikepdf.Dictionary(Type=pikepdf.Name.Encoding, Differences=diffs),
                    FontDescriptor=desc,
                    ToUnicode=pikepdf.Stream(pdf, _tounicode_cmap({chunk[g]: t for g, t in self.used.items() if g in chunk}, False)),
                )
                out[f"{self.key}c{ci}"] = pdf.make_indirect(fd)
            return out
        # reference / substitute -> simple font, single byte
        if s == "substitute":
            bname = pikepdf.Name("/" + (self.std_name or "Helvetica"))
            subtype = pikepdf.Name.Type1
            enc = pikepdf.Name.WinAnsiEncoding
        else:
            bname = _pdfname(f.get("base_name") or f.get("name") or "Helvetica")
            subtype = pikepdf.Name.TrueType if f.get("subtype") == "TrueType" else pikepdf.Name.Type1
            e = f.get("encoding") or "WinAnsiEncoding"
            enc = pikepdf.Name("/" + (e if e in ("WinAnsiEncoding", "MacRomanEncoding", "StandardEncoding") else "WinAnsiEncoding"))
        lo, hi = (min(self.widths), max(self.widths)) if self.widths else (32, 32)
        fd = pikepdf.Dictionary(
            Type=pikepdf.Name.Font,
            Subtype=subtype,
            BaseFont=bname,
            Encoding=enc,
            FirstChar=lo,
            LastChar=hi,
            Widths=[self.widths.get(c, 0) for c in range(lo, hi + 1)],
            ToUnicode=pikepdf.Stream(pdf, _tounicode_cmap(self.used, False)),
        )
        if str(bname)[1:] not in _STD14_NAMES:
            fd[pikepdf.Name.FontDescriptor] = pdf.make_indirect(self._descriptor(bname, None, None))
        out[self.key] = pdf.make_indirect(fd)
        return out


def substitute_name(serif: bool, mono: bool, bold: bool, italic: bool) -> str:
    fam = "mono" if mono else ("serif" if serif else "sans")
    return STD14[(fam, bold, italic)]
