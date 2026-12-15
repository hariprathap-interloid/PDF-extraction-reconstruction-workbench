"""Image resource extraction to independent assets.

JPEG streams are stored byte-for-byte (DCT pass-through). Everything else is
decoded by MuPDF and stored losslessly as PNG (gray/RGB). Soft masks are
stored as separate grayscale PNGs.
"""

from __future__ import annotations

import io
from pathlib import Path

import pymupdf
from PIL import Image

from ..schemas import ImageResource
from .common import C, E


def _save_pixmap_png(pix: pymupdf.Pixmap, path: Path) -> tuple[int, int, str]:
    notes = ""
    if pix.alpha:
        pix = pymupdf.Pixmap(pix, 0)
    if pix.colorspace is None:
        pass
    elif pix.colorspace.n not in (1, 3):
        pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
        notes = "converted to RGB"
    pix.save(str(path))
    return pix.width, pix.height, notes


def extract_image_resource(doc: pymupdf.Document, xref: int, out_dir: Path) -> ImageResource:
    out_dir.mkdir(parents=True, exist_ok=True)
    info = doc.extract_image(xref)
    props = {}
    ext = info["ext"]
    cs = info.get("cs-name") or ""
    decode_t, decode_v = doc.xref_get_key(xref, "Decode")
    filt = doc.xref_get_key(xref, "Filter")[1]
    props["filter"] = E(filt)
    props["original_colorspace"] = E(cs)
    if decode_t != "null":
        props["decode"] = E(decode_v)
    interp = doc.xref_get_key(xref, "Interpolate")[1]
    props["interpolate"] = E(interp == "true")
    if ext in ("jpeg", "jpg") and info.get("colorspace") in (1, 3, 4):
        name = f"img-{xref}.jpg"
        (out_dir / name).write_bytes(info["image"])
        stored_cs = {1: "DeviceGray", 3: "DeviceRGB", 4: "DeviceCMYK"}[info["colorspace"]]
        props["storage"] = C("JPEG pass-through (original DCT bytes)")
        if info["colorspace"] == 4 and decode_t != "null":
            props["cmyk_decode_inverted"] = E(True)
    else:
        name = f"img-{xref}.png"
        pix = pymupdf.Pixmap(doc, xref)
        w, h, note = _save_pixmap_png(pix, out_dir / name)
        stored_cs = "DeviceGray" if Image.open(out_dir / name).mode in ("L", "1", "LA") else "DeviceRGB"
        props["storage"] = C("decoded by MuPDF, stored as lossless PNG" + (f" ({note})" if note else ""))
    mask_asset = None
    smask = info.get("smask") or 0
    if smask:
        try:
            mpix = pymupdf.Pixmap(doc, smask)
            if mpix.n != 1:
                mpix = pymupdf.Pixmap(pymupdf.csGRAY, mpix)
            mname = f"img-{xref}-smask.png"
            mpix.save(str(out_dir / mname))
            mask_asset = f"images/{mname}"
            props["smask_xref"] = E(smask)
            props["smask_size_px"] = E([mpix.width, mpix.height])
        except Exception as exc:  # pragma: no cover
            props["smask_error"] = E(str(exc))
    return ImageResource(
        id=f"image:{xref}",
        xref=xref,
        width=info["width"],
        height=info["height"],
        colorspace=stored_cs,
        bpc=info.get("bpc", 8),
        ext=name.rsplit(".", 1)[1],
        asset=f"images/{name}",
        mask_asset=mask_asset,
        properties=props,
    )


def extract_inline_images(page: pymupdf.Page, out_dir: Path) -> tuple[dict[int, str], list[ImageResource]]:
    """Inline images (BI..EI) have xref 0; take their pixels from the text dict.

    Returns {index in get_image_info(): resource id} and the resources.
    """
    infos = page.get_image_info(xrefs=True)
    wanted = [k for k, i in enumerate(infos) if not i.get("xref")]
    if not wanted:
        return {}, []
    blocks = [b for b in page.get_text("dict")["blocks"] if b.get("type") == 1]
    res: list[ImageResource] = []
    mapping: dict[int, str] = {}
    for n, k in enumerate(wanted):
        bbox = pymupdf.Rect(infos[k]["bbox"])
        blk = next((b for b in blocks if pymupdf.Rect(b["bbox"]).intersect(bbox).get_area() > 0.9 * bbox.get_area()), None)
        if not blk:
            continue
        name = f"inline-p{page.number + 1}-{n + 1}.png"
        img = Image.open(io.BytesIO(blk["image"]))
        if img.mode not in ("L", "RGB"):
            img = img.convert("RGB")
        img.save(out_dir / name)
        rid = f"image:inline-p{page.number + 1}-{n + 1}"
        res.append(
            ImageResource(
                id=rid,
                xref=0,
                width=img.width,
                height=img.height,
                colorspace="DeviceGray" if img.mode == "L" else "DeviceRGB",
                bpc=8,
                ext="png",
                asset=f"images/{name}",
                properties={"inline": E(True), "storage": C("inline image decoded by MuPDF, stored as PNG")},
            )
        )
        mapping[k] = rid
    return mapping, res
