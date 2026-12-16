"""Fallback pictures (M3): what the written objects do not reproduce.

Some content has no native Word form here: shadings (gradients), images MuPDF
could not tie to a resource, fills painted through soft masks, partly clipped
curves. The extraction does not always say where they paint (a shading's box is
unbounded, clip scopes are inferred), so their area is found by comparison:

  A  the page as the raw engine regenerates it from `raw/store/` (never the
     original PDF), with all text removed (the text is written as Word text);
  B  a render of what the export writes natively: its shapes and pictures,
     plus the paths its tables are built from, drawn from the same geometry.

Pixels where A differs clearly from B, and A is not white, are what is missing.
They are cut into areas and written as transparent pictures holding A's pixels
there only, so a picture never repeats or covers a written object; it adds
what is missing on top of the shapes, behind the text.
"""

from __future__ import annotations

import io
import tempfile
from pathlib import Path

import numpy as np

DPI = 150
DIFF = 12  # max channel difference (0..255) that counts as missing content
WHITE = 10  # A within this of white (every channel) is empty page
MIN_PIXELS = 40  # smaller areas are noise (about 2.5 x 2.5 pt at 150 dpi)
JOIN = 4  # pixels: areas closer than this become one picture
OPEN = 5  # pixels (about 2.4 pt): thinner differences are edges, not missing content


class Rasterizer:
    def __init__(self, extraction_dir: Path, keep_text: bool = False) -> None:
        """keep_text: the whole page as regenerated (the AI engine's page image)."""
        self.extraction_dir = extraction_dir
        self.keep_text = keep_text
        self._doc = None
        self.error: str | None = None
        self.used = False  # the raw store was read

    def _open(self):
        if self._doc is not None or self.error:
            return self._doc
        try:
            import pymupdf

            from ..reconstruction.raw_engine import reconstruct_raw

            with tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp) / "regenerated.pdf"
                reconstruct_raw(self.extraction_dir, out)
                doc = pymupdf.open(stream=out.read_bytes(), filetype="pdf")
            for page in doc:
                if self.keep_text:
                    page.set_rotation(0)
                    continue
                page.add_redact_annot(page.rect, fill=False)
                page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE, graphics=pymupdf.PDF_REDACT_LINE_ART_NONE, text=pymupdf.PDF_REDACT_TEXT_REMOVE)
                page.set_rotation(0)  # extraction geometry is unrotated
            self._doc = doc
            self.used = True
        except AssertionError:  # test guards (e.g. a forbidden file read) must fail loudly
            raise
        except Exception as exc:  # reported as a limitation by the caller
            self.error = f"{type(exc).__name__}: {exc}"
        return self._doc

    def page_rgb(self, page_no: int, width: float, height: float) -> np.ndarray | None:
        """A: the text-free page (1-based number) as RGB at DPI, or None."""
        doc = self._open()
        if doc is None:
            return None
        import pymupdf

        page = doc[page_no - 1]
        pix = page.get_pixmap(dpi=DPI, clip=pymupdf.Rect(0, 0, width, height), alpha=False)
        return np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, pix.n)[:, :, :3].copy()

    def page_png(self, page_no: int, width: float, height: float, dpi: int, texts: list | None = None) -> tuple[bytes, int] | None:
        """The page as PNG. texts: (x0, y0, x1, y1, baseline, size, text, color)
        of text the extraction has (color: 'rrggbb' or None); any of it that does not show on the render (form-field
        values: the raw engine does not carry widget appearances) is drawn in at
        its place, so the image shows what the document will hold. Returns the
        PNG and the number of texts drawn in."""
        doc = self._open()
        if doc is None:
            return None
        import pymupdf

        page = doc[page_no - 1]
        clip = pymupdf.Rect(0, 0, width, height)
        pix = page.get_pixmap(dpi=dpi, clip=clip, alpha=False)
        if not texts:
            return pix.tobytes("png"), 0
        a = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, pix.n)[:, :, :3]
        k = dpi / 72
        missing = []
        for x0, y0, x1, y1, base, size, text, color in texts:
            rgb = _text_rgb(color)
            box = a[max(0, int(y0 * k)) : int(y1 * k) + 1, max(0, int(x0 * k)) : int(x1 * k) + 1].astype(np.int16)
            # ink: pixels that differ clearly from the box's most common colour
            if box.size == 0:
                continue
            flat = box.reshape(-1, 3)
            bg = np.median(flat, axis=0)
            # text barely darker than its background (faint labels) can't be
            # told from no text: leave it, rather than draw it in darker
            if np.abs(np.array(rgb) * 255 - bg).max() <= 60:
                continue
            if (np.abs(flat - bg).max(axis=1) > 30).mean() < 0.01:
                missing.append((x0, base, size, text, rgb))
        if not missing:
            return pix.tobytes("png"), 0
        tmp = pymupdf.open()
        tmp.insert_pdf(doc, from_page=page_no - 1, to_page=page_no - 1)
        tp = tmp[0]
        for x0, base, size, text, rgb in missing:
            tp.insert_text((x0, base), text, fontsize=size, fontname="helv", color=rgb)
        png = tp.get_pixmap(dpi=dpi, clip=clip, alpha=False).tobytes("png")
        tmp.close()
        return png, len(missing)

    def close(self) -> None:
        if self._doc is not None:
            self._doc.close()
            self._doc = None


def _rgb(hex6: str | None):
    return tuple(int(hex6[i : i + 2], 16) / 255 for i in (0, 2, 4)) if hex6 else None


def render_written(width: float, height: float, objs: list, size: tuple[int, int]) -> np.ndarray:
    """B: the written shapes and pictures (and table paths as shapes), RGB at
    the size of A."""
    import pymupdf
    from PIL import Image

    from .model import Picture, Shape

    doc = pymupdf.open()
    page = doc.new_page(width=width, height=height)
    for o in sorted(objs, key=lambda o: o.seq):
        if isinstance(o, Shape):
            sh = page.new_shape()
            cur = start = None
            for op in o.path:
                if op[0] == "M":
                    cur = start = pymupdf.Point(op[1], op[2])
                elif op[0] == "L":
                    q = pymupdf.Point(op[1], op[2])
                    sh.draw_line(cur, q)
                    cur = q
                elif op[0] == "C":
                    q = pymupdf.Point(op[5], op[6])
                    sh.draw_bezier(cur, (op[1], op[2]), (op[3], op[4]), q)
                    cur = q
                elif op[0] == "Z" and cur is not None and start is not None and (cur.x, cur.y) != (start.x, start.y):
                    sh.draw_line(cur, start)
                    cur = start
            sh.finish(
                color=_rgb(o.stroke),
                fill=_rgb(o.fill),
                width=o.stroke_width if o.stroke else 0,
                fill_opacity=o.fill_alpha,
                stroke_opacity=o.stroke_alpha,
                closePath=False,
                even_odd=False,
            )
            sh.commit()
        elif isinstance(o, Picture):
            im = Image.open(io.BytesIO(o.data))
            l, t, r, b = o.crop
            if any(v > 1e-4 for v in o.crop):
                W, H = im.size
                if o.flip_h:
                    l, r = r, l
                if o.flip_v:
                    t, b = b, t
                im = im.crop((round(l * W), round(t * H), round(W - r * W), round(H - b * H)))
            if o.flip_h:
                im = im.transpose(Image.FLIP_LEFT_RIGHT)
            if o.flip_v:
                im = im.transpose(Image.FLIP_TOP_BOTTOM)
            buf = io.BytesIO()
            im.save(buf, "PNG")
            page.insert_image(pymupdf.Rect(o.x, o.y, o.x + o.w, o.y + o.h), stream=buf.getvalue(), keep_proportion=False)
    pix = page.get_pixmap(dpi=DPI, alpha=False)
    out = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, pix.n)[:, :, :3]
    h, w = size
    canvas = np.full((h, w, 3), 255, np.uint8)
    canvas[: min(h, out.shape[0]), : min(w, out.shape[1])] = out[:h, :w]
    doc.close()
    return canvas


def missing_areas(a: np.ndarray, b: np.ndarray) -> list[tuple[tuple[float, float, float, float], bytes, int]]:
    """Areas of A that B does not reproduce: (box in points, RGBA PNG, pixels)."""
    import cv2
    from PIL import Image

    diff = np.abs(a.astype(np.int16) - b.astype(np.int16)).max(axis=2) > DIFF
    inked = (255 - a.astype(np.int16)).max(axis=2) > WHITE
    mask = (diff & inked).astype(np.uint8)
    k3 = np.ones((3, 3), np.uint8)
    # drop hairlines: anti-aliased edges of written shapes, and sub-point placement
    # differences along them (thinner than OPEN pixels)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((OPEN, OPEN), np.uint8))
    if not mask.any():
        return []
    mask = cv2.dilate(mask, k3)  # take back the soft edge of what is missing
    keep = mask & inked.astype(np.uint8)
    groups = cv2.dilate(keep, np.ones((2 * JOIN + 1, 2 * JOIN + 1), np.uint8))
    n, labels, stats, _ = cv2.connectedComponentsWithStats(groups, connectivity=8)
    k = DPI / 72
    out = []
    for i in range(1, n):
        x, y, w, h, _ = stats[i]
        sel = (labels[y : y + h, x : x + w] == i) & (keep[y : y + h, x : x + w] > 0)
        px = int(sel.sum())
        if px < MIN_PIXELS:
            continue
        rows, cols = np.flatnonzero(sel.any(axis=1)), np.flatnonzero(sel.any(axis=0))
        sel = sel[rows[0] : rows[-1] + 1, cols[0] : cols[-1] + 1]  # tight box: no grouping margin
        x, y, h, w = x + cols[0], y + rows[0], rows[-1] - rows[0] + 1, cols[-1] - cols[0] + 1
        rgba = np.dstack([a[y : y + h, x : x + w], (sel * 255).astype(np.uint8)])
        buf = io.BytesIO()
        Image.fromarray(rgba, "RGBA").save(buf, "PNG", optimize=True)
        out.append(((x / k, y / k, (x + w) / k, (y + h) / k), buf.getvalue(), px))
    return out


def _text_rgb(color: str | None) -> tuple[float, float, float]:
    """'#rrggbb' as 0..1 floats; near-black when unknown."""
    try:
        c = color.lstrip("#")
        return tuple(int(c[i : i + 2], 16) / 255 for i in (0, 2, 4))  # type: ignore[return-value]
    except (AttributeError, ValueError, IndexError):
        return (0.1, 0.1, 0.1)
