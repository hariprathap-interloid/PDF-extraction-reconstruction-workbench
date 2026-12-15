"""Per-page extraction: text spans, vector paths, clips, images, shadings.

All geometry is stored in PyMuPDF's *unrotated* page space (origin top-left,
y down, units = PDF points). ``PageInfo.to_pdf_matrix`` converts it back to
PDF user space. Paint order is MuPDF's device sequence number (``seqno``),
which is shared by ``get_texttrace``, ``get_drawings`` and ``get_bboxlog``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Callable

import pymupdf

from ..schemas import Element, ExtractionInfo, Limitation, Prop
from .common import C, E, I, angle_of, base_font_name, color_hex, colorspace_name, mat_t, pt, r4, rect_t

INF = 10**9


# --------------------------------------------------------------------- paths


def serialize_items(items: list) -> list[list[Any]]:
    out: list[list[Any]] = []
    for it in items:
        op = it[0]
        if op == "l":
            out.append(["l", pt(it[1]), pt(it[2])])
        elif op == "c":
            out.append(["c", pt(it[1]), pt(it[2]), pt(it[3]), pt(it[4])])
        elif op == "re":
            out.append(["re", rect_t(it[1]), int(it[2]) if len(it) > 2 else 1])
        elif op == "qu":
            q = it[1]
            out.append(["qu", pt(q.ul), pt(q.ur), pt(q.lr), pt(q.ll)])
    return out


def classify_shape(items: list[list[Any]]) -> str:
    ops = [i[0] for i in items]
    n_c, n_l = ops.count("c"), ops.count("l")
    if ops == ["re"]:
        return "rectangle"
    if ops == ["qu"]:
        return "quad"
    if ops == ["l"]:
        return "line"
    if set(ops) == {"re"}:
        return "rectangles"
    if n_c == 4 and n_l == 0 and len(ops) == 4:
        return "ellipse"
    if n_c == 4 and n_l in (3, 4) and len(ops) in (7, 8):
        return "rounded-rectangle"
    if n_c == 0 and n_l:
        return "polyline/polygon"
    if n_c and not n_l:
        return "bezier-curve"
    return "compound-path"


def _dash(d: Any) -> tuple[list[float], float] | None:
    if not d:
        return None
    s = str(d).strip()
    try:
        arr = s[s.index("[") + 1 : s.index("]")].split()
        phase = float(s[s.index("]") + 1 :].strip() or 0)
        return [float(x) for x in arr], phase
    except ValueError:
        return None


# ------------------------------------------------------------------ containers


@dataclass
class Container:
    id: str
    kind: str  # clip | group
    level: int
    start: int  # first seqno inside scope
    end: int = INF  # first seqno outside scope (exclusive)
    end_known: bool = False
    raw: dict = field(default_factory=dict)


def build_containers(drawings: list[dict]) -> tuple[list[Container], dict[int, list[str]]]:
    """Derive clip/group scopes from the level structure of get_drawings(extended=True).

    Returns containers and, for each path seqno, the ids of its enclosing containers.
    """
    containers: list[Container] = []
    stack: list[Container] = []
    path_containers: dict[int, list[str]] = {}
    last_seq = -1
    n_clip = n_group = 0
    for d in drawings:
        lvl = d.get("level", 0)
        # close containers whose scope ended
        while stack and stack[-1].level >= lvl:
            c = stack.pop()
            c.end = last_seq + 1
            c.end_known = True
        t = d["type"]
        if t in ("clip", "group"):
            if t == "clip":
                n_clip += 1
                cid = f"clip{n_clip}"
            else:
                n_group += 1
                cid = f"group{n_group}"
            c = Container(id=cid, kind=t, level=lvl, start=last_seq + 1, raw=d)
            containers.append(c)
            stack.append(c)
            continue
        seq = d.get("seqno")
        if seq is None:
            continue
        path_containers[seq] = [c.id for c in stack]
        last_seq = seq
    return containers, path_containers


def containers_for_seq(containers: list[Container], seq: int) -> list[Container]:
    return [c for c in containers if c.start <= seq < c.end]


# ---------------------------------------------------------------------- page


@dataclass
class PageContext:
    page: pymupdf.Page
    pno: int  # 1-based
    font_lookup: dict[str, list[int]]  # base name -> font xrefs on this page
    font_unicode_sets: dict[int, set[str]]
    font_glyph_counts: dict[int, int]
    limitations: list[Limitation]
    elements: list[Element] = field(default_factory=list)


def _resolve_font(ctx: PageContext, trace_font: str, chars: list) -> tuple[int | None, str]:
    base = base_font_name(trace_font)
    cands = ctx.font_lookup.get(base) or ctx.font_lookup.get(trace_font) or []
    if len(cands) == 1:
        return cands[0], "extracted"
    if not cands and len(base) >= 12:
        # MuPDF truncates font names (31 chars incl. subset prefix): match by prefix.
        cands = sorted({x for name, xs in ctx.font_lookup.items() if name.startswith(base) for x in xs})
        if len(cands) == 1:
            return cands[0], "inferred"
    if not cands:
        return None, "unresolved"
    text = {chr(c[0]) for c in chars if c[0] > 0}
    max_gid = max((c[1] for c in chars), default=0)
    best, best_score = cands[0], -1.0
    for x in cands:
        n = ctx.font_glyph_counts.get(x)
        if n is not None and max_gid >= n:
            continue
        uni = ctx.font_unicode_sets.get(x, set())
        score = len(text & uni) / max(1, len(text)) if uni else 0.0
        if score > best_score:
            best, best_score = x, score
    return best, "inferred"


def extract_text(ctx: PageContext, containers: list[Container]) -> None:
    page = ctx.page
    traces = page.get_texttrace()
    n = 0
    for tr in traces:
        chars = tr["chars"]
        if not chars:
            continue
        n += 1
        eid = f"p{ctx.pno}-t{n}"
        xref, how = _resolve_font(ctx, tr["font"], chars)
        size = float(tr["size"])
        dx, dy = tr["dir"]
        notes: list[str] = []
        status = "ok"
        glyphs = []
        # glyph advance from char bbox along writing direction (MuPDF computes the
        # bbox from the glyph's advance width); used for spacing analysis only.
        horiz = abs(dx) > 0.999 and abs(dy) < 1e-3
        vert = abs(dy) > 0.999 and abs(dx) < 1e-3
        for (uc, gid, origin, cb) in chars:
            if horiz:
                adv = abs(cb[2] - cb[0])
            elif vert:
                adv = abs(cb[3] - cb[1])
            else:
                adv = None
            glyphs.append([uc, gid, r4(origin[0]), r4(origin[1]), r4(adv) if adv is not None else None])
        text = "".join(chr(g[0]) if g[0] > 0 else "�" for g in glyphs)
        # spacing (calculated): distance between consecutive origins minus advance
        cs_vals, ws_vals = [], []
        for a, b in zip(glyphs, glyphs[1:]):
            if a[4] is None:
                continue
            dist = (b[2] - a[2]) * dx + (b[3] - a[3]) * dy
            extra = dist - a[4]
            (ws_vals if a[0] == 32 else cs_vals).append(extra)
        char_sp = r4(sorted(cs_vals)[len(cs_vals) // 2]) if cs_vals else 0.0
        word_sp = r4(sorted(ws_vals)[len(ws_vals) // 2] - char_sp) if ws_vals else 0.0
        flags = tr["flags"]
        rtype = tr["type"]
        if rtype == 2:
            status = "partial"
            notes.append("Text used as clipping path (Tr 7): clip effect is not reconstructed.")
        if xref is None:
            status = "partial"
            notes.append(f"Font '{tr['font']}' could not be matched to a font resource on this page.")
        elif how == "inferred":
            notes.append("Several subsets share this font name; resource chosen by glyph/Unicode coverage.")
        cs_n = tr["colorspace"]
        color = [r4(c) for c in tr["color"]] if tr["color"] else [0.0]
        props: dict[str, Prop] = {
            "text": C(text, "Unicode from ToUnicode/encoding, joined"),
            "font_name": E(tr["font"]),
            "font_size": E(r4(size)),
            "color": E(color),
            "color_hex": C(color_hex(color)),
            "colorspace": E(colorspace_name(cs_n)),
            "opacity": E(r4(tr["opacity"])),
            "render_mode": E({0: "fill", 1: "stroke", 2: "clip", 3: "invisible"}.get(rtype, str(rtype))),
            "direction": E([r4(dx), r4(dy)]),
            "rotation_deg": C(angle_of(dx, -dy), "from writing direction (PDF y-up)"),
            "writing_mode": E("vertical" if tr["wmode"] else "horizontal"),
            "text_matrix": C(
                [r4(dx * size), r4(-dy * size), r4(dy * size), r4(dx * size), r4(glyphs[0][2]), r4(glyphs[0][3])],
                "font size x direction, origin of first glyph (PyMuPDF space)",
            ),
            "origin": E([glyphs[0][2], glyphs[0][3]]),
            "ascender": E(r4(tr["ascender"])),
            "descender": E(r4(tr["descender"])),
            "char_spacing": C(char_sp, "median(origin gap - glyph advance), non-space glyphs"),
            "word_spacing": C(word_sp, "median extra gap after spaces minus char spacing"),
            "bold": I(bool(flags & 16), "MuPDF font flags"),
            "italic": I(bool(flags & 2), "MuPDF font flags"),
            "serif": I(bool(flags & 4), "MuPDF font flags"),
            "monospace": I(bool(flags & 8), "MuPDF font flags"),
            "glyph_count": C(len(glyphs)),
            "glyphs": E(glyphs, "[unicode, glyph id, origin x, origin y, advance]"),
            "font_resolution": Prop(value=how, source="inferred" if how != "extracted" else "extracted"),
        }
        if tr.get("linewidth") is not None:
            props["line_width"] = E(r4(tr["linewidth"]))
        if tr.get("layer"):
            props["optional_content_layer"] = E(tr["layer"])
        seq = tr["seqno"]
        conts = containers_for_seq(containers, seq)
        if any(not c.end_known for c in conts):
            notes.append("Clip/group scope end inferred (no later path closed it).")
        ctx.elements.append(
            Element(
                id=eid,
                type="text",
                page=ctx.pno,
                seqno=seq,
                bbox=rect_t(tr["bbox"]),
                clip_ids=[f"p{ctx.pno}-{c.id}" for c in conts],
                properties=props,
                resources=[f"font:{xref}"] if xref else [],
                extraction=ExtractionInfo(method="PyMuPDF Page.get_texttrace()", status=status, notes=notes),
            )
        )


def extract_paths(ctx: PageContext, drawings: list[dict], containers: list[Container], path_cont: dict) -> None:
    n = 0
    for d in drawings:
        if d["type"] in ("clip", "group"):
            continue
        n += 1
        items = serialize_items(d.get("items", []))
        t = d["type"]
        props: dict[str, Prop] = {
            "paint": E({"f": "fill", "s": "stroke", "fs": "fill+stroke"}.get(t, t)),
            "items": E(items, "path segments in paint order: l=line, c=cubic Bézier, re=rect, qu=quad"),
            "segment_counts": C({k: sum(1 for i in items if i[0] == k) for k in ("l", "c", "re", "qu")}),
            "shape_kind": I(classify_shape(items), "classified from segment pattern"),
            "close_path": E(d.get("closePath")),
        }
        if t in ("f", "fs"):
            fill = d.get("fill")
            props["fill_color"] = E([r4(c) for c in fill] if fill else None, "converted to RGB by MuPDF")
            props["fill_hex"] = C(color_hex(fill))
            props["fill_opacity"] = E(r4(d.get("fill_opacity") or 1.0))
            props["even_odd"] = E(bool(d.get("even_odd")))
        if t in ("s", "fs"):
            col = d.get("color")
            props["stroke_color"] = E([r4(c) for c in col] if col else None, "converted to RGB by MuPDF")
            props["stroke_hex"] = C(color_hex(col))
            props["stroke_opacity"] = E(r4(d.get("stroke_opacity") or 1.0))
            props["line_width"] = E(r4(d.get("width") or 0.0), "device-space width (CTM applied)")
            lc = d.get("lineCap")
            props["line_cap"] = E(int(lc[0]) if isinstance(lc, (tuple, list)) else int(lc or 0))
            props["line_join"] = E(int(d.get("lineJoin") or 0))
            dash = _dash(d.get("dashes"))
            props["dashes"] = E(list(dash[0]) if dash else [])
            props["dash_phase"] = E(dash[1] if dash else 0)
        if d.get("layer"):
            props["optional_content_layer"] = E(d["layer"])
        seq = d["seqno"]
        cids = path_cont.get(seq, [])
        ctx.elements.append(
            Element(
                id=f"p{ctx.pno}-g{n}",
                type="path",
                page=ctx.pno,
                seqno=seq,
                bbox=rect_t(d["rect"]),
                clip_ids=[f"p{ctx.pno}-{c}" for c in cids],
                properties=props,
                resources=[],
                extraction=ExtractionInfo(method="PyMuPDF Page.get_drawings(extended=True)"),
            )
        )


def extract_containers(ctx: PageContext, containers: list[Container]) -> None:
    for c in containers:
        d = c.raw
        props: dict[str, Prop] = {"level": E(c.level), "scope_seqno": I([c.start, c.end if c.end < INF else None])}
        status, notes = "ok", []
        if c.kind == "clip":
            items = serialize_items(d.get("items", []))
            props["items"] = E(items)
            props["even_odd"] = E(bool(d.get("even_odd")))
            props["close_path"] = E(d.get("closePath"))
            props["shape_kind"] = I(classify_shape(items))
            bbox = rect_t(d.get("scissor") or d.get("rect") or (0, 0, 0, 0))
        else:
            props["opacity"] = E(r4(d.get("opacity", 1.0)))
            props["blend_mode"] = E(d.get("blendmode"))
            props["isolated"] = E(d.get("isolated"))
            props["knockout"] = E(d.get("knockout"))
            bbox = rect_t(d.get("rect") or (0, 0, 0, 0))
            if d.get("blendmode") not in (None, "Normal"):
                status = "partial"
                notes.append(f"Blend mode {d.get('blendmode')} is reported but not reconstructed.")
        if not c.end_known:
            notes.append("Scope end inferred: no subsequent path at an outer level.")
        ctx.elements.append(
            Element(
                id=f"p{ctx.pno}-{c.id}",
                type="clip" if c.kind == "clip" else "group",
                page=ctx.pno,
                seqno=c.start,
                bbox=bbox,
                properties={"container_kind": E(c.kind), **props},
                extraction=ExtractionInfo(
                    method="PyMuPDF Page.get_drawings(extended=True) clip/group entries",
                    status=status,
                    notes=notes,
                ),
            )
        )


def extract_images_and_shadings(
    ctx: PageContext,
    containers: list[Container],
    image_ids: dict[int, str],
    inline_assets: dict[int, str],
    smask_images: list[dict] | None = None,
    mask_resource: "Callable[[int], str | None] | None" = None,
) -> None:
    """Images (with paint order) and shadings.

    Images with xref 0 are either true inline images (only when the content
    actually contains BI/ID/EI, see ``inline_assets``) or images MuPDF met while
    building an ExtGState soft mask. The latter are mask content: recorded,
    tagged and not painted by reconstruction."""
    smask_pool = list(smask_images or [])
    page = ctx.page
    log = page.get_bboxlog()
    img_slots = [(i, b) for i, (k, b) in enumerate(log) if k in ("fill-image", "fill-imagemask")]
    used: set[int] = set()
    n_img = 0
    infos = page.get_image_info(xrefs=True)
    for k, info in enumerate(infos):
        bbox = pymupdf.Rect(info["bbox"])
        # match with the bboxlog slot (gives paint order): first unused slot with ~equal bbox
        seq = None
        for i, b in img_slots:
            if i in used:
                continue
            if all(abs(a - c) < 0.75 for a, c in zip(bbox, b)):
                seq = i
                used.add(i)
                break
        notes: list[str] = []
        status = "ok"
        if seq is None:
            notes.append("Paint position not found in device log; placed after preceding content (inferred).")
            seq = img_slots[k][0] if k < len(img_slots) else len(log) + k
        xref = info.get("xref", 0)
        rid = image_ids.get(xref) if xref else inline_assets.get(k)
        role = "page-content"
        mask_match = None
        if not xref and not rid:
            mask_match = next(
                (m for m in smask_pool if m["width"] == info["width"] and m["height"] == info["height"]), None
            )
            if mask_match:
                smask_pool.remove(mask_match)
                role = "soft-mask-content"
                rid = mask_resource(mask_match["xref"]) if mask_resource else None
                status = "unsupported"
                notes.append(
                    f"Image belongs to the luminosity soft mask of ExtGState {mask_match['gs']} (mask content, not painted). "
                    "Soft masks are not reconstructed, so the masked effect (e.g. a drop shadow) is omitted."
                )
            else:
                role = "unresolved"
        if not rid:
            status = "unsupported"
            notes.append("Image data could not be extracted (no XObject and no inline image in the content); not reconstructed.")
        tm = pymupdf.Matrix(info["transform"])
        sx = math.hypot(tm.a, tm.b)
        sy = math.hypot(tm.c, tm.d)
        mask_kind = log[seq][0] if seq < len(log) else "fill-image"
        if mask_kind == "fill-imagemask":
            status = "partial"
            notes.append("Stencil image mask: painted colour is not known, reconstructed as black stencil.")
        n_img += 1
        props: dict[str, Prop] = {
            "xref": E(xref, "0 = inline image"),
            "transform": E(mat_t(tm), "image space -> PyMuPDF page space"),
            "display_size_pt": C([r4(sx), r4(sy)]),
            "rotation_deg": C(angle_of(tm.a, -tm.b)),
            "intrinsic_size_px": E([info["width"], info["height"]]),
            "effective_dpi": C([r4(info["width"] / sx * 72) if sx else None, r4(info["height"] / sy * 72) if sy else None]),
            "colorspace": E(info.get("cs-name")),
            "bits_per_component": E(info.get("bpc")),
            "has_mask": E(bool(info.get("has-mask"))),
            "paint_kind": E(mask_kind),
            "role": I(role, "matched to /SMask group image by pixel size" if mask_match else None),
        }
        if mask_match:
            props["soft_mask_gs"] = E(mask_match["gs"])
            props["soft_mask_xref"] = E(mask_match["xref"])
        conts = containers_for_seq(containers, seq)
        ctx.elements.append(
            Element(
                id=f"p{ctx.pno}-i{n_img}",
                type="image",
                page=ctx.pno,
                seqno=seq,
                bbox=rect_t(bbox),
                clip_ids=[f"p{ctx.pno}-{c.id}" for c in conts],
                properties=props,
                resources=[rid] if rid else [],
                extraction=ExtractionInfo(
                    method="PyMuPDF get_image_info(xrefs=True) + get_bboxlog() paint order",
                    status=status,
                    notes=notes,
                ),
            )
        )
    # shadings: detected, not reconstructed
    n_sh = 0
    for i, (kind, b) in enumerate(log):
        if kind == "fill-shade":
            n_sh += 1
            ctx.elements.append(
                Element(
                    id=f"p{ctx.pno}-s{n_sh}",
                    type="shading",
                    page=ctx.pno,
                    seqno=i,
                    bbox=rect_t(b),
                    properties={"paint_kind": E(kind)},
                    extraction=ExtractionInfo(
                        method="PyMuPDF get_bboxlog()",
                        status="unsupported",
                        notes=["Smooth shading (sh/gradient) detected; its definition is not reconstructed."],
                    ),
                )
            )
    if n_sh:
        ctx.limitations.append(
            Limitation(scope=f"page:{ctx.pno}", category="shading", message=f"{n_sh} smooth shading(s) not reconstructed.")
        )


def detect_background(page: pymupdf.Page, elements: list[Element]) -> Prop:
    area = abs(page.cropbox) or 1
    ordered = sorted((e for e in elements if e.type not in ("clip", "group") and e.seqno is not None), key=lambda e: e.seqno)
    if ordered:
        first = ordered[0]
        r = pymupdf.Rect(first.bbox)
        if first.type == "path" and "fill_color" in first.properties and abs(r) >= 0.9 * area:
            return I(
                {"kind": "color", "color": first.properties["fill_hex"].value, "element": first.id},
                "first painted element is a filled path covering >= 90% of the page",
            )
        if first.type == "image" and abs(r) >= 0.9 * area:
            return I({"kind": "image", "element": first.id}, "first painted element is a full-page image")
    return I({"kind": "none", "color": "#ffffff"}, "no full-page first element; page is transparent (white)")
