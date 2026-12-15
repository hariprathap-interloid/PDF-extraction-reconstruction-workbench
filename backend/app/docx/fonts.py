"""Fonts for the .docx: repair + embed extracted TrueType programs, or substitute.

Word selects a glyph by Unicode, so an embedded font must carry a Unicode cmap.
Fonts embedded in PDFs often have none (only a (1,0) table or a code-based
cmap), so it is rebuilt from what the extraction observed: every text span
records ``[unicode, glyph id, ...]`` per glyph. Glyph names (AGL) fill in
glyphs that were not observed. The repaired program is embedded obfuscated
(.odttf, ECMA-376 Part 1, 17.8.1).

Fonts that cannot be embedded yet (CFF/Type1, Type3, not embedded) use a
substitute family. Width metrics for substitutes are read from the system's
copy of that family (metrics only), so run widths can still be fitted to the
PDF.
"""

from __future__ import annotations

import io
import os
import re
import uuid
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from fontTools import agl
from fontTools.ttLib import TTFont, newTable
from fontTools.ttLib.tables._c_m_a_p import CmapSubtable

from ..schemas import DocxFont

REQUIRED_TABLES = ("head", "hhea", "hmtx", "maxp", "glyf", "loca", "OS/2")

# PostScript family names -> Windows family names
KNOWN_FAMILIES = {
    "arial": "Arial",
    "arialmt": "Arial",
    "helvetica": "Arial",
    "timesnewroman": "Times New Roman",
    "timesnewromanps": "Times New Roman",
    "timesnewromanpsmt": "Times New Roman",
    "times": "Times New Roman",
    "couriernew": "Courier New",
    "couriernewps": "Courier New",
    "couriernewpsmt": "Courier New",
    "courier": "Courier New",
    "symbol": "Symbol",
    "symbolmt": "Symbol",
    "georgia": "Georgia",
    "verdana": "Verdana",
    "tahoma": "Tahoma",
    "calibri": "Calibri",
    "cambria": "Cambria",
    "consolas": "Consolas",
    "segoeui": "Segoe UI",
    "trebuchetms": "Trebuchet MS",
    "garamond": "Garamond",
    "bookantiqua": "Book Antiqua",
    "centurygothic": "Century Gothic",
    "palatinolinotype": "Palatino Linotype",
    "lucidaconsole": "Lucida Console",
}

# Windows font files for metrics of substitute families: (regular, bold, italic, bold italic)
SYSTEM_FILES = {
    "Arial": ("arial.ttf", "arialbd.ttf", "ariali.ttf", "arialbi.ttf"),
    "Times New Roman": ("times.ttf", "timesbd.ttf", "timesi.ttf", "timesbi.ttf"),
    "Courier New": ("cour.ttf", "courbd.ttf", "couri.ttf", "courbi.ttf"),
    "Georgia": ("georgia.ttf", "georgiab.ttf", "georgiai.ttf", "georgiaz.ttf"),
    "Verdana": ("verdana.ttf", "verdanab.ttf", "verdanai.ttf", "verdanaz.ttf"),
    "Tahoma": ("tahoma.ttf", "tahomabd.ttf", "tahoma.ttf", "tahomabd.ttf"),
    "Calibri": ("calibri.ttf", "calibrib.ttf", "calibrii.ttf", "calibriz.ttf"),
    "Consolas": ("consola.ttf", "consolab.ttf", "consolai.ttf", "consolaz.ttf"),
    "Symbol": ("symbol.ttf",) * 4,
}


def _font_dirs() -> list[Path]:
    dirs = [Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"]
    local = os.environ.get("LOCALAPPDATA")
    if local:
        dirs.append(Path(local) / "Microsoft" / "Windows" / "Fonts")
    return dirs


@lru_cache(maxsize=64)
def _system_metrics(family: str, bold: bool, italic: bool) -> "Metrics | None":
    files = SYSTEM_FILES.get(family)
    if not files:
        return None
    name = files[(1 if bold else 0) + (2 if italic else 0)]
    for d in _font_dirs():
        p = d / name
        if p.exists():
            try:
                t = TTFont(p, lazy=True)
                cmap = t.getBestCmap() or {}
                hmtx = t["hmtx"].metrics
                adv = {u: hmtx[g][0] for u, g in cmap.items() if g in hmtx}
                os2 = t["OS/2"]
                return Metrics(t["head"].unitsPerEm, adv, os2.usWinAscent, os2.usWinDescent)
            except Exception:
                return None
    return None


@dataclass
class Metrics:
    upm: int
    advances: dict[int, int]  # unicode -> advance (font units)
    win_ascent: int
    win_descent: int

    def width(self, text: str, size: float) -> float | None:
        """Advance width of ``text`` in points, or None if a character is missing."""
        total = 0
        for ch in text:
            a = self.advances.get(ord(ch))
            if a is None:
                return None
            total += a
        return total * size / self.upm

    def descent(self, size: float) -> float:
        return self.win_descent * size / self.upm

    def ascent(self, size: float) -> float:
        return self.win_ascent * size / self.upm


@dataclass
class FontPlan:
    font_id: str
    pdf_name: str
    family: str
    bold: bool
    italic: bool
    strategy: str  # embedded | substitute
    subset: bool = False
    metrics: Metrics | None = None
    program: bytes | None = None  # repaired TrueType, not yet obfuscated
    cmap_entries: int = 0
    notes: list[str] = field(default_factory=list)
    flags: dict[str, bool] = field(default_factory=dict)  # serif / mono (for fontTable)

    def report(self, embedded_file: str | None) -> DocxFont:
        return DocxFont(
            font_id=self.font_id,
            pdf_name=self.pdf_name,
            family=self.family,
            bold=self.bold,
            italic=self.italic,
            strategy=self.strategy,  # type: ignore[arg-type]
            embedded_file=embedded_file,
            subset=self.subset,
            cmap_entries=self.cmap_entries,
            notes=self.notes,
        )


# ------------------------------------------------------------------ names


def split_ps_name(base: str) -> tuple[str, str]:
    """'Arial-BoldMT' -> ('Arial', 'Bold'); 'Arial,BoldItalic' -> ('Arial', 'BoldItalic')."""
    fam, style = base, ""
    for sep in (",", "-"):
        if sep in base:
            fam, style = base.split(sep, 1)
            break
    style = re.sub(r"(PSMT|MT|PS)$", "", style)
    return fam, style


def family_from_ps(fam: str) -> str:
    key = re.sub(r"[^a-z0-9]", "", fam.lower())
    if key in KNOWN_FAMILIES:
        return KNOWN_FAMILIES[key]
    key2 = re.sub(r"(psmt|mt|ps)$", "", key)
    if key2 in KNOWN_FAMILIES:
        return KNOWN_FAMILIES[key2]
    return fam


BOLD_TOKENS = {"bold", "bd", "black", "blk", "heavy", "demi", "semibold", "demibold", "extrabold", "ultrabold", "semi"}
ITALIC_TOKENS = {"italic", "oblique", "it", "ital", "obl", "slanted"}


def style_flags(style: str) -> tuple[bool, bool]:
    """'BoldItalic' / 'BdIt' / 'Bold Italic' -> (True, True). Token-based, so
    'Lite' is not read as italic."""
    tokens = {t.lower() for t in re.findall(r"[A-Z][a-z]*|[a-z]+", style)}
    return bool(tokens & BOLD_TOKENS), bool(tokens & ITALIC_TOKENS)


def substitute_family(fam: str, serif: bool, mono: bool) -> str:
    known = family_from_ps(fam)
    if known in SYSTEM_FILES or known in KNOWN_FAMILIES.values():
        return known
    if mono:
        return "Courier New"
    return "Times New Roman" if serif else "Arial"


# --------------------------------------------------------------- program


def _prop(font: dict, key: str, default: Any = None) -> Any:
    p = font.get("properties", {}).get(key)
    return p["value"] if p else default


def _set_names(t: TTFont, family: str, style: str) -> None:
    if "name" not in t:
        t["name"] = newTable("name")
        t["name"].names = []
    name = t["name"]
    for nid in (16, 17, 21, 22):
        name.removeNames(nameID=nid)
    full = family if style == "Regular" else f"{family} {style}"
    ps = re.sub(r"[^A-Za-z0-9-]", "", f"{family}-{style}")[:63]
    for nid, val in ((1, family), (2, style), (4, full), (6, ps)):
        name.removeNames(nameID=nid)
        name.setName(val, nid, 3, 1, 0x409)
        name.setName(val, nid, 1, 0, 0)


def _set_style_bits(t: TTFont, bold: bool, italic: bool) -> None:
    os2 = t["OS/2"]
    sel = os2.fsSelection & ~(0x01 | 0x20 | 0x40)
    if italic:
        sel |= 0x01
    if bold:
        sel |= 0x20
    if not bold and not italic:
        sel |= 0x40
    os2.fsSelection = sel
    t["head"].macStyle = (1 if bold else 0) | (2 if italic else 0)


def build_unicode_cmap(t: TTFont, observed: dict[int, int]) -> tuple[dict[int, str], list[str]]:
    """unicode -> glyph name. Observed (unicode, gid) pairs win; an existing
    Unicode cmap is kept only if it agrees with every observed pair; glyph
    names fill the rest."""
    notes: list[str] = []
    order = t.getGlyphOrder()
    mapping: dict[int, str] = {}
    for uc, gid in observed.items():
        if 0 <= gid < len(order):
            mapping[uc] = order[gid]
    existing = t.getBestCmap() if "cmap" in t else None
    if existing:
        agrees = all(existing.get(uc) == g for uc, g in mapping.items())
        if agrees:
            for uc, g in existing.items():
                mapping.setdefault(uc, g)
        else:
            notes.append("Existing cmap disagrees with the extracted glyph mapping; rebuilt from extracted glyphs.")
    by_name = 0
    for g in order:
        if g in (".notdef", ".null", "nonmarkingreturn"):
            continue
        u = agl.toUnicode(g)
        if len(u) == 1 and ord(u) not in mapping and g not in mapping.values():
            mapping[ord(u)] = g
            by_name += 1
    if by_name:
        notes.append(f"{by_name} cmap entries inferred from glyph names (AGL).")
    return mapping, notes


def repair_truetype(buf: bytes, observed: dict[int, int], family: str, style: str, bold: bool, italic: bool) -> tuple[bytes, Metrics, int, list[str]]:
    t = TTFont(io.BytesIO(buf))
    missing = [tb for tb in REQUIRED_TABLES if tb not in t]
    if missing:
        raise ValueError(f"font program lacks table(s) {', '.join(missing)}")
    mapping, notes = build_unicode_cmap(t, observed)
    cmap = newTable("cmap")
    cmap.tableVersion = 0
    cmap.tables = []
    bmp = {u: g for u, g in mapping.items() if u <= 0xFFFF}
    for plat, enc in ((0, 3), (3, 1)):
        st = CmapSubtable.newSubtable(4)
        st.platformID, st.platEncID, st.language = plat, enc, 0
        st.cmap = dict(bmp)
        cmap.tables.append(st)
    if len(bmp) != len(mapping):
        st = CmapSubtable.newSubtable(12)
        st.platformID, st.platEncID, st.language = 3, 10, 0
        st.cmap = dict(mapping)
        cmap.tables.append(st)
    t["cmap"] = cmap
    _set_names(t, family, style)
    _set_style_bits(t, bold, italic)
    if "post" not in t:
        post = newTable("post")
        post.formatType = 3.0
        post.italicAngle = post.underlinePosition = post.underlineThickness = 0
        post.isFixedPitch = post.minMemType42 = post.maxMemType42 = post.minMemType1 = post.maxMemType1 = 0
        t["post"] = post
    out = io.BytesIO()
    t.save(out)
    hmtx = t["hmtx"].metrics
    adv = {u: hmtx[g][0] for u, g in mapping.items() if g in hmtx}
    os2 = t["OS/2"]
    metrics = Metrics(t["head"].unitsPerEm, adv, os2.usWinAscent, os2.usWinDescent)
    if os2.fsType & 0x0002:
        notes.append("Font licence (OS/2 fsType) is 'restricted': Word may refuse to use the embedded copy.")
    elif os2.fsType & 0x0004:
        notes.append("Font licence (OS/2 fsType) is 'preview & print': Word may open the document read-only.")
    return out.getvalue(), metrics, len(mapping), notes


def obfuscate(program: bytes) -> tuple[bytes, str]:
    """ECMA-376 font obfuscation: XOR the first 32 bytes with the GUID key
    (GUID bytes in reverse order)."""
    key = uuid.uuid4()
    kb = bytes.fromhex(key.hex)[::-1]
    data = bytearray(program)
    for i in range(min(32, len(data))):
        data[i] ^= kb[i % 16]
    return bytes(data), "{" + str(key).upper() + "}"


# ----------------------------------------------------------------- planner


_XREF_NAME = re.compile(r"\((\d+) 0 R\)")


class FontSet:
    """Decides, per extracted font, how the .docx renders it."""

    def __init__(self, data: dict, read_asset):
        self.plans: dict[str, FontPlan] = {}
        self.ids = {f["id"] for f in data["fonts"]}
        texts = [e for e in data["elements"] if e["type"] == "text"]
        observed: dict[str, dict[int, int]] = defaultdict(dict)
        span_flags: dict[str, Counter] = defaultdict(Counter)
        for e in texts:
            fid = self.font_id(e)
            if not fid:
                continue
            P = e["properties"]
            for g in P["glyphs"]["value"]:
                uc, gid = g[0], g[1]
                if uc > 0 and gid is not None and gid >= 0:
                    observed[fid].setdefault(uc, gid)
            n = P["glyph_count"]["value"]
            for k in ("bold", "italic", "serif", "monospace"):
                if P[k]["value"]:
                    span_flags[fid][k] += n
            span_flags[fid]["_n"] += n
        taken: dict[tuple[str, bool, bool], str] = {}
        for f in data["fonts"]:
            plan = self._plan(f, observed.get(f["id"], {}), span_flags.get(f["id"], Counter()), read_asset)
            key = (plan.family.lower(), plan.bold, plan.italic)
            if plan.strategy == "embedded" and key in taken and taken[key] != plan.font_id:
                # a second subset of the same face: give it its own family so its glyphs are used
                k = 2
                while (f"{plan.family} {k}".lower(), plan.bold, plan.italic) in taken:
                    k += 1
                new_family = f"{plan.family} {k}"
                plan.notes.append(
                    f"Another subset of '{plan.family}' is embedded already; this subset is embedded as family '{new_family}'."
                )
                plan.family = new_family
                style = _style_name(plan.bold, plan.italic)
                plan.program, _, _, _ = repair_truetype(
                    read_asset(f["asset"]), observed.get(f["id"], {}), new_family, style, plan.bold, plan.italic
                )
                key = (plan.family.lower(), plan.bold, plan.italic)
            if plan.strategy == "embedded":
                taken[key] = plan.font_id
            self.plans[f["id"]] = plan

    def _plan(self, f: dict, observed: dict[int, int], flags: Counter, read_asset) -> FontPlan:
        n = flags.get("_n", 0) or 1
        span = {k: flags.get(k, 0) / n > 0.5 for k in ("bold", "italic", "serif", "monospace")}
        serif = bool(_prop(f, "serif", span["serif"]))
        mono = bool(_prop(f, "fixed_pitch", span["monospace"]))
        ps_fam, ps_style = split_ps_name(f["base_name"])
        name_bold, name_italic = style_flags(ps_style)
        try:
            heavy = float(_prop(f, "fontWeight")) >= 600
        except (TypeError, ValueError):
            heavy = False
        bold = name_bold or bool(_prop(f, "force_bold")) or heavy or span["bold"]
        italic = name_italic or bool(_prop(f, "italic")) or span["italic"]
        plan = FontPlan(
            font_id=f["id"],
            pdf_name=f["name"],
            family=family_from_ps(ps_fam),
            bold=bool(bold),
            italic=bool(italic),
            strategy="substitute",
            subset=bool(f.get("subset")),
            flags={"serif": serif, "mono": mono},
        )
        if f.get("strategy") == "cid-truetype" and f.get("asset"):
            try:
                buf = read_asset(f["asset"])
                t = TTFont(io.BytesIO(buf), lazy=True)
                fam = style = None
                if "name" in t:
                    fam, style = t["name"].getDebugName(1), t["name"].getDebugName(2)
                if fam:
                    plan.family = fam
                    sb, si = style_flags(style or "")
                    plan.bold, plan.italic = sb, si
                style = _style_name(plan.bold, plan.italic)
                plan.program, plan.metrics, plan.cmap_entries, notes = repair_truetype(
                    buf, observed, plan.family, style, plan.bold, plan.italic
                )
                plan.notes += notes
                plan.strategy = "embedded"
                return plan
            except Exception as exc:  # fall back to a substitute, and say why
                plan.notes.append(f"TrueType program could not be embedded ({exc}); substituted.")
        plan.family = substitute_family(ps_fam, serif, mono)
        why = {
            "simple-cff": "CFF font program (conversion to TrueType is planned, M5)",
            "cid-cff": "CFF font program (conversion to TrueType is planned, M5)",
            "simple-type1": "Type1 font program (conversion to TrueType is planned, M5)",
            "reference": "font not embedded in the PDF",
            "substitute": "Type3 font (glyph procedures; conversion is planned, M5)" if f.get("subtype") == "Type3" else "font program not usable",
        }.get(f.get("strategy", ""), "font program not usable")
        if not any(n.startswith("TrueType program could not") for n in plan.notes):
            plan.notes.append(f"Substituted with '{plan.family}': {why}.")
        plan.metrics = _system_metrics(plan.family, plan.bold, plan.italic)
        if plan.metrics is None:
            plan.notes.append("No local metrics for the substitute family; run widths are not fitted.")
        return plan

    def font_id(self, e: dict) -> str | None:
        """The text element's font: its resource link, or - when the extractor
        could not resolve it (Type3 fonts are named "Type3 (N 0 R)") - the font
        whose id carries that object number."""
        if e["resources"]:
            return e["resources"][0]
        m = _XREF_NAME.search(str(e["properties"].get("font_name", {}).get("value") or ""))
        fid = f"font:{m.group(1)}" if m else None
        return fid if fid in self.ids else None

    def for_element(self, e: dict) -> FontPlan | None:
        return self.get(self.font_id(e))

    def get(self, font_id: str | None) -> FontPlan | None:
        return self.plans.get(font_id) if font_id else None


def _style_name(bold: bool, italic: bool) -> str:
    return {(False, False): "Regular", (True, False): "Bold", (False, True): "Italic", (True, True): "Bold Italic"}[(bold, italic)]
