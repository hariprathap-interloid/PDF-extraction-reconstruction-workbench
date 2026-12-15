"""Reconstruction engine: extraction/{extraction.json, assets/} -> new PDF.

The engine receives ONLY the extraction directory. It never sees the
original file: every page is a fresh pikepdf page whose content stream is
written operator-by-operator from the extracted elements, and whose
resources (fonts, images, graphics states) are rebuilt from the extracted
assets.
"""

from __future__ import annotations

import io
import json
import math
import time
import zlib
from collections import Counter
from pathlib import Path
from typing import Any

import pikepdf
import pymupdf
from PIL import Image

from ..schemas import Limitation, ReconstructionReport
from .fonts import FontBuilder, substitute_name


class AssetReader:
    """Reads files from the extraction directory only, and records what was read."""

    def __init__(self, root: Path):
        self.root = root.resolve()
        self.used: list[str] = []

    def path(self, rel: str) -> Path:
        p = (self.root / rel).resolve()
        if self.root not in p.parents and p != self.root:
            raise PermissionError(f"Asset path escapes extraction dir: {rel}")
        return p

    def read(self, rel: str) -> bytes:
        rel = rel if rel.startswith("assets/") or rel.endswith(".json") else f"assets/{rel}"
        data = self.path(rel).read_bytes()
        if rel not in self.used:
            self.used.append(rel)
        return data


def fmt(v: float) -> str:
    s = f"{v:.4f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


class Xform:
    """PyMuPDF page space -> PDF user space."""

    def __init__(self, m: tuple):
        self.m = pymupdf.Matrix(*m)

    def p(self, x: float, y: float) -> tuple[float, float]:
        q = pymupdf.Point(x, y) * self.m
        return q.x, q.y

    def v(self, x: float, y: float) -> tuple[float, float]:
        m = self.m
        return x * m.a + y * m.c, x * m.b + y * m.d

    @property
    def axis_aligned(self) -> bool:
        return abs(self.m.b) < 1e-9 and abs(self.m.c) < 1e-9


def color_ops(color: list[float] | None, stroke: bool) -> str:
    if not color:
        return ""
    c = " ".join(fmt(x) for x in color)
    if len(color) == 1:
        return f"{c} {'G' if stroke else 'g'}"
    if len(color) == 4:
        return f"{c} {'K' if stroke else 'k'}"
    return f"{c} {'RG' if stroke else 'rg'}"


def path_ops(items: list, X: Xform) -> list[str]:
    ops: list[str] = []
    cur: tuple[float, float] | None = None

    def P(pt) -> str:
        x, y = X.p(*pt)
        return f"{fmt(x)} {fmt(y)}"

    def near(a, b) -> bool:
        return a is not None and abs(a[0] - b[0]) < 1e-3 and abs(a[1] - b[1]) < 1e-3

    for it in items:
        op = it[0]
        if op == "l":
            a, b = tuple(it[1]), tuple(it[2])
            if not near(cur, a):
                ops.append(f"{P(a)} m")
            ops.append(f"{P(b)} l")
            cur = b
        elif op == "c":
            a = tuple(it[1])
            if not near(cur, a):
                ops.append(f"{P(a)} m")
            ops.append(f"{P(it[2])} {P(it[3])} {P(it[4])} c")
            cur = tuple(it[4])
        elif op == "re":
            x0, y0, x1, y1 = it[1]
            orient = it[2] if len(it) > 2 else 1
            if X.axis_aligned and orient == 1:
                ax, ay = X.p(x0, y1)
                bx, by = X.p(x1, y0)
                ops.append(f"{fmt(min(ax, bx))} {fmt(min(ay, by))} {fmt(abs(bx - ax))} {fmt(abs(by - ay))} re")
            else:
                pts = [(x0, y1), (x1, y1), (x1, y0), (x0, y0)]
                if orient != 1:
                    pts = pts[::-1]
                ops.append(f"{P(pts[0])} m {P(pts[1])} l {P(pts[2])} l {P(pts[3])} l h")
            cur = None
        elif op == "qu":
            ops.append(f"{P(it[1])} m {P(it[2])} l {P(it[3])} l {P(it[4])} l h")
            cur = None
    return ops


class PageWriter:
    def __init__(self, pdf: pikepdf.Pdf, page: dict, reader: AssetReader, shared: "Shared"):
        self.pdf = pdf
        self.page = page
        self.X = Xform(page["to_pdf_matrix"])
        self.reader = reader
        self.shared = shared
        self.ops: list[str] = []
        self.gs: dict[tuple, str] = {}
        self.fonts_used: set[str] = set()
        self.images_used: dict[str, str] = {}

    # graphics state dictionary for alpha
    def gs_name(self, fill_a: float | None, stroke_a: float | None) -> str | None:
        fa = 1.0 if fill_a is None else round(fill_a, 4)
        sa = 1.0 if stroke_a is None else round(stroke_a, 4)
        if fa >= 0.9999 and sa >= 0.9999:
            return None
        key = (fa, sa)
        if key not in self.gs:
            self.gs[key] = f"GS{len(self.gs) + 1}"
        return self.gs[key]

    def emit_clip(self, el: dict) -> None:
        p = el["properties"]
        self.ops.append("q")
        self.ops.extend(path_ops(p["items"]["value"], self.X))
        self.ops.append("W* n" if p.get("even_odd", {}).get("value") else "W n")

    def emit_path(self, el: dict, alpha_mul: float) -> bool:
        p = el["properties"]
        val = lambda k, d=None: p[k]["value"] if k in p else d  # noqa: E731
        paint = val("paint")
        o = ["q"]
        fill = paint in ("fill", "fill+stroke")
        stroke = paint in ("stroke", "fill+stroke")
        g = self.gs_name(
            (val("fill_opacity", 1.0) or 1.0) * alpha_mul if fill else None,
            (val("stroke_opacity", 1.0) or 1.0) * alpha_mul if stroke else None,
        )
        if g:
            o.append(f"/{g} gs")
        if fill:
            o.append(color_ops(val("fill_color"), False))
        if stroke:
            o.append(color_ops(val("stroke_color"), True))
            o.append(f"{fmt(val('line_width', 1.0))} w {val('line_cap', 0)} J {val('line_join', 0)} j")
            dashes = val("dashes", []) or []
            o.append(f"[{' '.join(fmt(d) for d in dashes)}] {fmt(val('dash_phase', 0) or 0)} d")
        geo = path_ops(val("items", []), self.X)
        if not geo:
            return False
        o.extend(geo)
        if val("close_path") and stroke:
            o.append("h")
        eo = val("even_odd", False)
        o.append({"fill": "f*" if eo else "f", "stroke": "S", "fill+stroke": "B*" if eo else "B"}[paint])
        o.append("Q")
        self.ops.extend(x for x in o if x)
        return True

    def emit_image(self, el: dict, img_res: dict, alpha_mul: float) -> bool:
        name = self.shared.image_xobject(img_res, self.reader)
        if name is None:
            return False
        self.images_used[name] = img_res["id"]
        T = pymupdf.Matrix(*el["properties"]["transform"]["value"])
        flip = pymupdf.Matrix(1, 0, 0, -1, 0, 1)
        C = flip * T * self.X.m
        o = ["q"]
        g = self.gs_name(alpha_mul, None)
        if g:
            o.append(f"/{g} gs")
        if el["properties"].get("paint_kind", {}).get("value") == "fill-imagemask":
            o.append("0 g")
        o.append(f"{fmt(C.a)} {fmt(C.b)} {fmt(C.c)} {fmt(C.d)} {fmt(C.e)} {fmt(C.f)} cm /{name} Do")
        o.append("Q")
        self.ops.extend(o)
        return True

    def emit_text(self, el: dict, builder: FontBuilder, alpha_mul: float) -> bool:
        p = el["properties"]
        glyphs = p["glyphs"]["value"]
        if not glyphs:
            return False
        size = float(p["font_size"]["value"]) or 1.0
        dx, dy = p["direction"]["value"]
        mode = p["render_mode"]["value"]
        ux, uy = self.X.v(dx, dy)
        n = math.hypot(ux, uy) or 1.0
        ux, uy = ux / n, uy / n
        color = p["color"]["value"]
        o = ["q"]
        opacity = float(p.get("opacity", {}).get("value", 1.0)) * alpha_mul
        g = self.gs_name(opacity, opacity) if mode in ("fill", "stroke") else None
        if g:
            o.append(f"/{g} gs")
        o.append("BT")
        if mode == "stroke":
            o.append(color_ops(color, True))
            o.append(f"{fmt(p.get('line_width', {}).get('value', 1.0) or 1.0)} w 1 Tr")
        elif mode in ("invisible", "clip"):
            o.append("3 Tr")
        else:
            o.append(color_ops(color, False))
        cur_font = None
        run: list[str] = []
        pen: tuple[float, float] | None = None  # expected pen position (PyMuPDF space) after last glyph

        def flush() -> None:
            if run:
                o.append("[" + "".join(run) + "] TJ")
                run.clear()

        for uc, gid, ox, oy, adv in glyphs:
            eg = builder.encode(uc, gid, (adv / size * 1000.0) if adv else None)
            new_font = eg.res_name != cur_font
            if pen is not None and not new_font:
                ddx, ddy = ox - pen[0], oy - pen[1]
                along = ddx * dx + ddy * dy
                perp = -ddx * dy + ddy * dx
                if abs(perp) > 0.01 or abs(along) > size * 50:
                    pen = None
                elif abs(along) > 0.0005:
                    run.append(fmt(-along * 1000.0 / size))
            if new_font or pen is None:
                flush()
                if new_font:
                    o.append(f"/{eg.res_name} {fmt(size)} Tf")
                    cur_font = eg.res_name
                    self.fonts_used.add(eg.res_name)
                X0, Y0 = self.X.p(ox, oy)
                o.append(f"{fmt(ux)} {fmt(uy)} {fmt(-uy)} {fmt(ux)} {fmt(X0)} {fmt(Y0)} Tm")
            run.append("<" + eg.code.hex() + ">")
            w = eg.width / 1000.0 * size
            pen = (ox + w * dx, oy + w * dy)
        flush()
        o.append("ET")
        o.append("Q")
        self.ops.extend(x for x in o if x)
        return True


class Shared:
    """Document-level resources shared by all pages."""

    def __init__(self, pdf: pikepdf.Pdf, data: dict, reader: AssetReader):
        self.pdf = pdf
        self.reader = reader
        self.fonts = {f["id"]: f for f in data["fonts"]}
        self.images = {i["id"]: i for i in data["images"]}
        self.builders: dict[str, FontBuilder] = {}
        self.img_objs: dict[str, tuple[str, Any]] = {}
        self.limitations: list[Limitation] = []

    def builder_for(self, el: dict) -> FontBuilder:
        p = el["properties"]
        fid = el["resources"][0] if el["resources"] else None
        f = self.fonts.get(fid) if fid else None
        if f is not None and f["strategy"] != "substitute":
            key = f"F{f['xref']}"
            if key not in self.builders:
                b = FontBuilder(self.pdf, key, f["strategy"], f, self.reader.read)
                b.prepare()
                if b.strategy == "substitute":
                    fp = f.get("properties", {})
                    b.std_name = substitute_name(
                        bool(fp.get("serif", {}).get("value")),
                        bool(fp.get("fixed_pitch", {}).get("value")),
                        bool(fp.get("name_bold", {}).get("value")),
                        bool(fp.get("name_italic", {}).get("value")),
                    )
                    b.prepare()
                self.builders[key] = b
            b = self.builders[key]
            if b.strategy != "substitute":
                return b
        # substitute standard font
        std = substitute_name(
            bool(p.get("serif", {}).get("value")),
            bool(p.get("monospace", {}).get("value")),
            bool(p.get("bold", {}).get("value")),
            bool(p.get("italic", {}).get("value")),
        )
        key = "S" + std.replace("-", "")
        if key not in self.builders:
            b = FontBuilder(self.pdf, key, "substitute", None, self.reader.read, std_name=std)
            b.prepare()
            self.builders[key] = b
        return self.builders[key]

    def image_xobject(self, res: dict, reader: AssetReader) -> str | None:
        rid = res["id"]
        if rid in self.img_objs:
            return self.img_objs[rid][0]
        try:
            data = reader.read(res["asset"])
            props = res.get("properties", {})
            interp = bool(props.get("interpolate", {}).get("value"))
            if res["ext"] == "jpg":
                cs = res["colorspace"]
                xo = pikepdf.Stream(self.pdf, data)
                xo[pikepdf.Name.Filter] = pikepdf.Name.DCTDecode
                with Image.open(io.BytesIO(data)) as im:
                    w, h = im.size
                if props.get("cmyk_decode_inverted", {}).get("value"):
                    xo[pikepdf.Name.Decode] = [1, 0, 1, 0, 1, 0, 1, 0]
            else:
                with Image.open(io.BytesIO(data)) as im:
                    if im.mode in ("1", "P", "LA", "RGBA", "I", "I;16", "F"):
                        im = im.convert("L" if im.mode in ("1", "LA", "I", "I;16", "F") else "RGB")
                    w, h = im.size
                    cs = "DeviceGray" if im.mode == "L" else "DeviceRGB"
                    raw = im.tobytes()
                xo = pikepdf.Stream(self.pdf, zlib.compress(raw, 6))
                xo[pikepdf.Name.Filter] = pikepdf.Name.FlateDecode
            xo[pikepdf.Name.Type] = pikepdf.Name.XObject
            xo[pikepdf.Name.Subtype] = pikepdf.Name.Image
            xo[pikepdf.Name.Width] = w
            xo[pikepdf.Name.Height] = h
            xo[pikepdf.Name.ColorSpace] = pikepdf.Name("/" + cs)
            xo[pikepdf.Name.BitsPerComponent] = 8
            if interp:
                xo[pikepdf.Name.Interpolate] = True
            if res.get("mask_asset"):
                mdata = reader.read(res["mask_asset"])
                with Image.open(io.BytesIO(mdata)) as m:
                    m = m.convert("L")
                    sm = pikepdf.Stream(self.pdf, zlib.compress(m.tobytes(), 6))
                    sm[pikepdf.Name.Filter] = pikepdf.Name.FlateDecode
                    sm[pikepdf.Name.Type] = pikepdf.Name.XObject
                    sm[pikepdf.Name.Subtype] = pikepdf.Name.Image
                    sm[pikepdf.Name.Width] = m.width
                    sm[pikepdf.Name.Height] = m.height
                    sm[pikepdf.Name.ColorSpace] = pikepdf.Name.DeviceGray
                    sm[pikepdf.Name.BitsPerComponent] = 8
                xo[pikepdf.Name.SMask] = self.pdf.make_indirect(sm)
            name = f"Im{len(self.img_objs) + 1}"
            self.img_objs[rid] = (name, self.pdf.make_indirect(xo))
            return name
        except Exception as exc:
            self.limitations.append(Limitation(scope=rid, category="image", message=f"Image could not be rebuilt: {exc}"))
            self.img_objs[rid] = (None, None)
            return None


def reconstruct(extraction_dir: Path, out_path: Path, document_id: str = "") -> ReconstructionReport:
    t0 = time.perf_counter()
    reader = AssetReader(extraction_dir)
    data = json.loads(reader.read("extraction.json"))
    pdf = pikepdf.new()
    shared = Shared(pdf, data, reader)
    written: Counter = Counter()
    skipped: Counter = Counter()
    limitations: list[Limitation] = []
    by_page: dict[int, list[dict]] = {}
    for el in data["elements"]:
        by_page.setdefault(el["page"], []).append(el)
    page_writers: list[tuple[dict, PageWriter]] = []

    for page in data["pages"]:
        pw = PageWriter(pdf, page, reader, shared)
        els = by_page.get(page["number"], [])
        containers = {e["id"]: e for e in els if e["type"] in ("clip", "group")}
        stack: list[str] = []
        for el in sorted(els, key=lambda e: (e["seqno"] if e["seqno"] is not None else -1)):
            t = el["type"]
            if t in ("clip", "group"):
                continue
            if t in ("shading", "unsupported"):
                skipped[t] += 1
                continue
            if t == "image" and el["properties"].get("role", {}).get("value") in ("soft-mask-content", "unresolved"):
                skipped["image"] += 1
                continue
            wanted = [c for c in el.get("clip_ids", []) if c in containers and containers[c]["type"] == "clip"]
            # reconcile clip stack
            k = 0
            while k < len(stack) and k < len(wanted) and stack[k] == wanted[k]:
                k += 1
            while len(stack) > k:
                pw.ops.append("Q")
                stack.pop()
            for cid in wanted[k:]:
                pw.emit_clip(containers[cid])
                stack.append(cid)
            alpha = 1.0
            for cid in el.get("clip_ids", []):
                c = containers.get(cid)
                if c and c["type"] == "group":
                    alpha *= float(c["properties"].get("opacity", {}).get("value", 1.0) or 1.0)
            ok = False
            try:
                if t == "path":
                    ok = pw.emit_path(el, alpha)
                elif t == "image":
                    res = shared.images.get(el["resources"][0]) if el["resources"] else None
                    ok = bool(res) and pw.emit_image(el, res, alpha)
                elif t == "text":
                    ok = pw.emit_text(el, shared.builder_for(el), alpha)
            except Exception as exc:  # keep going; report
                limitations.append(Limitation(scope=f"element:{el['id']}", category=t, message=f"Not written: {exc}"))
                ok = False
            (written if ok else skipped)[t] += 1
        while stack:
            pw.ops.append("Q")
            stack.pop()
        page_writers.append((page, pw))

    # fonts are built after all text is encoded (subsets/widths known)
    font_objs: dict[str, Any] = {}
    for b in shared.builders.values():
        font_objs.update(b.build())

    for page, pw in page_writers:
        boxes = page.get("pdf_boxes") or {}
        mb = boxes.get("mediabox") or page["mediabox"]
        res = pikepdf.Dictionary()
        if pw.fonts_used:
            res[pikepdf.Name.Font] = pikepdf.Dictionary({f"/{n}": font_objs[n] for n in sorted(pw.fonts_used) if n in font_objs})
        if pw.images_used:
            res[pikepdf.Name.XObject] = pikepdf.Dictionary({f"/{n}": shared.img_objs[rid][1] for n, rid in pw.images_used.items()})
        if pw.gs:
            res[pikepdf.Name.ExtGState] = pikepdf.Dictionary(
                {f"/{name}": pikepdf.Dictionary(Type=pikepdf.Name.ExtGState, ca=fa, CA=sa) for (fa, sa), name in pw.gs.items()}
            )
        content = pikepdf.Stream(pdf, zlib.compress("\n".join(pw.ops).encode("latin-1"), 6))
        content[pikepdf.Name.Filter] = pikepdf.Name.FlateDecode
        pd = pikepdf.Dictionary(
            Type=pikepdf.Name.Page,
            MediaBox=[float(x) for x in mb],
            Resources=res,
            Contents=pdf.make_indirect(content),
        )
        for k in ("cropbox", "bleedbox", "trimbox", "artbox"):
            if k in boxes and list(boxes[k]) != list(mb):
                pd[pikepdf.Name("/" + k[0].upper() + k[1:-3] + "Box")] = [float(x) for x in boxes[k]]
        if page["rotation"]:
            pd[pikepdf.Name.Rotate] = int(page["rotation"])
        pdf.pages.append(pikepdf.Page(pd))

    md = data.get("metadata") or {}
    with pdf.open_metadata(set_pikepdf_as_editor=False) as meta:
        meta["dc:title"] = (md.get("title") or "Reconstructed document")
    pdf.docinfo[pikepdf.Name.Producer] = "PDF Extraction & Reconstruction Workbench (pikepdf)"
    pdf.docinfo[pikepdf.Name.Title] = md.get("title") or "Reconstructed document"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    pdf.save(out_path, compress_streams=True, object_stream_mode=pikepdf.ObjectStreamMode.generate)

    strategies = {}
    for key, b in shared.builders.items():
        label = (b.font or {}).get("name") or b.std_name or key
        strategies[label] = b.strategy if b.strategy != "substitute" else f"substitute -> {b.std_name}"
        for n in sorted(set(b.notes))[:5]:
            limitations.append(Limitation(scope=f"font:{label}", category="font", message=n))
        if b.strategy == "substitute":
            limitations.append(
                Limitation(scope=f"font:{label}", category="font", message=f"Glyph shapes come from standard font {b.std_name}; positions are preserved.")
            )
    n_mask = sum(
        1 for e in data["elements"] if e["type"] == "image" and e["properties"].get("role", {}).get("value") == "soft-mask-content"
    )
    if n_mask:
        limitations.append(
            Limitation(
                scope="document",
                category="transparency",
                message=f"{n_mask} soft-mask image(s) are mask content of ExtGState /SMask groups; soft masks are not "
                "reconstructed, so the masked effects (e.g. drop shadows) are omitted.",
            )
        )
    for t, n in skipped.items():
        if t in ("shading", "unsupported"):
            limitations.append(Limitation(scope="document", category=t, message=f"{n} {t} element(s) not reconstructed."))
    limitations.extend(shared.limitations)
    return ReconstructionReport(
        document_id=document_id or data.get("document_id", ""),
        engine="json",
        page_count=len(data["pages"]),
        output_file=out_path.name,
        size_bytes=out_path.stat().st_size,
        duration_ms=round((time.perf_counter() - t0) * 1000, 1),
        font_strategies=strategies,
        elements_written=dict(written),
        elements_skipped=dict(skipped),
        limitations=limitations,
        inputs_used=list(reader.used),
    )
