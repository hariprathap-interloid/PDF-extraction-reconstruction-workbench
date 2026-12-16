"""Floating objects (M3): vector paths that are not table rules or cell fills
become DrawingML shapes, and images become pictures. Each one is anchored to the
body paragraph nearest above it, so it moves with the text when the document
reflows.

Paths and images that cannot be written faithfully this way (partly clipped
curves, rotated images, images MuPDF could not tie to a resource, shadings) are
returned as `Leftover`s with the reason; what they paint goes into fallback
pictures (fallback.py) and the report. They are never dropped silently.
"""

from __future__ import annotations

import io
from collections import Counter
from dataclasses import dataclass
from typing import Callable

from .model import Anchored, Paragraph, Picture, Section, Shape
from .tables import BACKGROUND, _clip_box, _hex, _v

EPS = 0.01  # points: a segment starting this close to the current point continues the subpath
CONTAIN = 0.5  # points: a clip this close around an object does not cut it
MEDIA_EXT = {"png": "png", "jpg": "jpeg", "jpeg": "jpeg"}  # stored asset extension -> Word-supported type


@dataclass
class Leftover:
    """A painted element not written as a shape or picture, and why."""

    id: str
    kind: str  # path | image | shading
    bbox: tuple[float, float, float, float]
    seq: int
    reason: str


def _near_white_hex(color: str) -> bool:
    return all(int(color[i : i + 2], 16) >= 0xF8 for i in (0, 2, 4))


def path_ops(items: list, close: bool) -> list[tuple]:
    """PyMuPDF drawing items (each segment carries its start point) as
    subpaths: M/L/C/Z. A segment that does not start where the previous one
    ended starts a new subpath."""
    ops: list[tuple] = []
    cur = None
    open_sub = False

    def start(p) -> None:
        nonlocal open_sub
        if cur is None or abs(cur[0] - p[0]) > EPS or abs(cur[1] - p[1]) > EPS:
            if open_sub and close:
                ops.append(("Z",))
            ops.append(("M", p[0], p[1]))
            open_sub = True

    for it in items:
        k = it[0]
        if k == "l":
            start(it[1])
            ops.append(("L", it[2][0], it[2][1]))
            cur = it[2]
        elif k == "c":
            start(it[1])
            ops.append(("C", it[2][0], it[2][1], it[3][0], it[3][1], it[4][0], it[4][1]))
            cur = it[4]
        elif k in ("re", "qu"):
            if open_sub and close:
                ops.append(("Z",))
            if k == "re":
                x0, y0, x1, y1 = it[1]
                pts = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
            else:  # quad: ul, ur, ll, lr
                ul, ur, ll, lr = it[1]
                pts = [ul, ur, lr, ll]
            ops.append(("M", pts[0][0], pts[0][1]))
            ops += [("L", x, y) for x, y in pts[1:]]
            ops.append(("Z",))
            cur, open_sub = None, False
    if open_sub and close:
        ops.append(("Z",))
    return ops


def _ops_box(ops: list[tuple]) -> tuple[float, float, float, float]:
    xs = [v for op in ops for v in op[1::2]]
    ys = [v for op in ops for v in op[2::2]]
    return min(xs), min(ys), max(xs), max(ys)


def _contains(outer, inner, tol: float = CONTAIN) -> bool:
    return outer[0] - tol <= inner[0] and outer[1] - tol <= inner[1] and inner[2] <= outer[2] + tol and inner[3] <= outer[3] + tol


def path_shape(e: dict, clips: dict, page_w: float, page_h: float, stats: Counter) -> Shape | Leftover | None:
    """A path element as a Shape; None when it paints nothing visible."""
    P = e["properties"]
    items = _v(P, "items", []) or []
    paint = _v(P, "paint", "") or ""
    seq = e.get("seqno") or 0
    if not items:
        return None
    fill = _hex(_v(P, "fill_hex") or _v(P, "fill_color")) if "fill" in paint else None
    f_op = float(_v(P, "fill_opacity", 1.0) or 0) if fill else 0.0
    stroke = _hex(_v(P, "stroke_hex") or _v(P, "stroke_color")) if "stroke" in paint else None
    s_op = float(_v(P, "stroke_opacity", 1.0) or 0) if stroke else 0.0
    if f_op < 0.01:
        fill = None
    if s_op < 0.01:
        stroke = None
    if not fill and not stroke:
        stats["paths-invisible"] += 1
        return None
    bbox = tuple(e["bbox"])
    if fill and not stroke and _near_white_hex(fill) and (bbox[2] - bbox[0]) * (bbox[3] - bbox[1]) >= BACKGROUND * page_w * page_h:
        stats["page-backgrounds-skipped"] += 1  # white page background: the Word page is white already
        return None
    clip = _clip_box(e, clips)
    kinds = {it[0] for it in items}
    if clip is not None and not _contains(clip, bbox):
        if kinds == {"re"}:
            cut = []
            for it in items:
                x0, y0, x1, y1 = it[1]
                x0, y0, x1, y1 = max(x0, clip[0]), max(y0, clip[1]), min(x1, clip[2]), min(y1, clip[3])
                if x1 > x0 and y1 > y0:
                    cut.append(["re", [x0, y0, x1, y1], -1])
            if not cut:
                stats["paths-clipped-away"] += 1
                return None
            items = cut
            stats["shapes-clipped-to-rect"] += 1
        elif clip[0] >= bbox[2] or clip[2] <= bbox[0] or clip[1] >= bbox[3] or clip[3] <= bbox[1]:
            stats["paths-clipped-away"] += 1
            return None
        else:
            return Leftover(e["id"], "path", bbox, seq, "curved path partly clipped")
    ops = path_ops(items, bool(_v(P, "close_path", False)))
    if not ops:
        return None
    x0, y0, x1, y1 = _ops_box(ops)
    dashes = _v(P, "dashes") or []
    dash = "solid"
    if stroke and dashes and str(dashes) not in ("[] 0", "[]"):
        nums = [float(v) for v in dashes if isinstance(v, (int, float))] if isinstance(dashes, list) else []
        lw = float(_v(P, "line_width", 1.0) or 1.0)
        dash = "dot" if nums and max(nums) <= 1.5 * lw else "dash"
    if _v(P, "even_odd", False) and sum(1 for op in ops if op[0] == "M") > 1:
        stats["shapes-even-odd-multi"] += 1
    return Shape(
        x=x0,
        y=y0,
        w=x1 - x0,
        h=y1 - y0,
        path=ops,
        fill=fill,
        fill_alpha=f_op if fill else 1.0,
        stroke=stroke,
        stroke_alpha=s_op if stroke else 1.0,
        stroke_width=float(_v(P, "line_width", 1.0) or 1.0) if stroke else 0.0,
        dash=dash,
        seq=seq,
        source_ids=[e["id"]],
    )


class ImageCache:
    """Image bytes ready for Word, per extracted image resource (masks merged)."""

    def __init__(self, data: dict, read: Callable[[str], bytes]) -> None:
        self.by_id = {i["id"]: i for i in data.get("images") or []}
        self.read = read
        self.cache: dict[str, tuple[bytes, str, str]] = {}

    def get(self, res_id: str) -> tuple[bytes, str, str] | None:
        """(bytes, ext, media name) or None when the resource has no asset."""
        if res_id in self.cache:
            return self.cache[res_id]
        info = self.by_id.get(res_id)
        if not info or not info.get("asset"):
            return None
        raw = self.read(info["asset"])
        stem = info["asset"].rsplit("/", 1)[-1].rsplit(".", 1)[0]
        ext = info["asset"].rsplit(".", 1)[-1].lower()
        if info.get("mask_asset") or ext not in MEDIA_EXT:
            from PIL import Image

            im = Image.open(io.BytesIO(raw))
            if info.get("mask_asset"):
                mask = Image.open(io.BytesIO(self.read(info["mask_asset"]))).convert("L")
                if mask.size != im.size:
                    mask = mask.resize(im.size, Image.BILINEAR)
                im = im.convert("RGBA")
                im.putalpha(mask)
            elif im.mode not in ("RGB", "RGBA", "L", "LA", "P"):
                im = im.convert("RGB")
            buf = io.BytesIO()
            im.save(buf, "PNG")
            raw, ext = buf.getvalue(), "png"
        out = (raw, ext, f"{stem}.{ext}")
        self.cache[res_id] = out
        return out


def image_picture(e: dict, clips: dict, images: ImageCache, stats: Counter) -> Picture | Leftover | None:
    P = e["properties"]
    role = _v(P, "role", "page-content")
    seq = e.get("seqno") or 0
    bbox = tuple(e["bbox"])
    if role == "soft-mask-content":
        stats["soft-mask-images-not-painted"] += 1  # the mask of something else, not painted itself
        return None
    if role != "page-content" or not e.get("resources"):
        return Leftover(e["id"], "image", bbox, seq, "image not tied to an extracted resource")
    a, b, c, d = (_v(P, "transform") or [1, 0, 0, 1, 0, 0])[:4]
    if abs(b) > 1e-3 * abs(a or 1) or abs(c) > 1e-3 * abs(d or 1):
        return Leftover(e["id"], "image", bbox, seq, "rotated or skewed image")
    got = images.get(e["resources"][0])
    if got is None:
        return Leftover(e["id"], "image", bbox, seq, "image resource has no asset")
    raw, ext, name = got
    x0, y0, x1, y1 = bbox
    if x1 - x0 <= 0 or y1 - y0 <= 0:
        return None
    crop = (0.0, 0.0, 0.0, 0.0)
    clip = _clip_box(e, clips)
    if clip is not None and not _contains(clip, bbox):
        cx0, cy0, cx1, cy1 = max(x0, clip[0]), max(y0, clip[1]), min(x1, clip[2]), min(y1, clip[3])
        if cx1 <= cx0 or cy1 <= cy0:
            stats["images-clipped-away"] += 1
            return None
        W, H = x1 - x0, y1 - y0
        l, t, r, bt = (cx0 - x0) / W, (cy0 - y0) / H, (x1 - cx1) / W, (y1 - cy1) / H
        flip_h, flip_v = a < 0, d < 0
        if flip_h:
            l, r = r, l
        if flip_v:
            t, bt = bt, t
        crop = (l, t, r, bt)
        x0, y0, x1, y1 = cx0, cy0, cx1, cy1
        stats["images-cropped"] += 1
        for cid in e.get("clip_ids") or []:
            cl = clips.get(cid)
            if cl and _v(cl["properties"], "shape_kind") != "rectangle" and not _contains(cl["bbox"], bbox):
                stats["images-clip-approximated-by-box"] += 1
                break
    stats["pictures"] += 1
    return Picture(
        x=x0,
        y=y0,
        w=x1 - x0,
        h=y1 - y0,
        data=raw,
        ext=MEDIA_EXT[ext],
        crop=crop,
        flip_h=a < 0,
        flip_v=d < 0,
        seq=seq,
        source_ids=[e["id"]],
        name=name,
    )


def anchor(section: Section, objs: list, blocks: list | None = None) -> None:
    """Anchor each object to the body paragraph (or, given blocks, a header/footer
    paragraph) whose top (space before included) is the last at or above the
    object's top; objects above the first paragraph hang from it with a negative offset."""
    paras = [b for b in (section.blocks if blocks is None else blocks) if isinstance(b, Paragraph) and b.y is not None]
    if not paras:
        return
    for o in sorted(objs, key=lambda o: o.seq):
        host = paras[0]
        for p in paras:
            if p.y <= o.y + EPS:
                host = p
            else:
                break
        host.floats.append(Anchored(o, o.x - section.margin_left, o.y - host.y))


# ------------------------------------------------------------ soft-masked fills


def soft_masked(e: dict, masks: list[tuple[float, float, float, float]], tol: float = 1.0) -> bool:
    """A fill painted through a soft mask: Chrome paints shadows as a faint fill
    right after the mask image of the same box (role soft-mask-content)."""
    b = e["bbox"]
    return any(all(abs(b[i] - m[i]) <= tol for i in range(4)) for m in masks)


# --------------------------------------------------- objects on shaded cells

INSIDE = 0.8  # share of an object's area inside a cell for it to sit on the cell


def release_cell_fills(tables: list, objs: list, stats: Counter) -> list[Shape]:
    """Word paints table cell shading over objects behind the text, so an
    object drawn on a shaded cell would disappear. Such a cell's fill becomes a
    rectangle shape just below the lowest object on it (the cell loses its
    w:shd; its text and borders stay in the table)."""
    out: list[Shape] = []
    for t in tables:
        nr = len(t.rows)
        for row in t.rows:
            for tc in row:
                if not tc.shading or tc.vmerge == "continue":
                    continue
                r1 = tc.r + 1
                if tc.vmerge == "restart":
                    while r1 < nr and any(c.c == tc.c and c.vmerge == "continue" for c in t.rows[r1]):
                        r1 += 1
                x0, x1, y0, y1 = t.xs[tc.c], t.xs[tc.c + tc.span], t.ys[tc.r], t.ys[r1]
                on = []
                for o in objs:
                    a = max(o.w, 0.01) * max(o.h, 0.01)
                    ix = max(0.0, min(o.x + o.w, x1) - max(o.x, x0))
                    iy = max(0.0, min(o.y + o.h, y1) - max(o.y, y0))
                    cx, cy = o.x + o.w / 2, o.y + o.h / 2
                    if x0 <= cx <= x1 and y0 <= cy <= y1 and (ix * iy >= INSIDE * a or min(o.w, o.h) < 0.01):
                        on.append(o)
                if not on:
                    continue
                seq = min(o.seq for o in on) - 0.5
                out.append(
                    Shape(x0, y0, x1 - x0, y1 - y0, [("M", x0, y0), ("L", x1, y0), ("L", x1, y1), ("L", x0, y1), ("Z",)], fill=tc.shading, seq=seq, source_ids=[])
                )
                tc.shading = None
                stats["cell-fills-moved-behind-objects"] += 1
    return out
