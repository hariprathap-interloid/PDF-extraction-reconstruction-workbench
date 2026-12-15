"""Extraction orchestrator: original.pdf -> extraction/{extraction.json, assets/, raw/}."""

from __future__ import annotations

import shutil
import time
from collections import Counter
from pathlib import Path

import pymupdf

from ..schemas import ExtractionResult, Limitation, PageInfo
from ..services.upload import page_is_image_only
from .common import C, E, mat_t, rect_t
from .fonts import extract_fonts
from .images import extract_image_resource, extract_inline_images
from .page import (
    PageContext,
    build_containers,
    detect_background,
    extract_containers,
    extract_images_and_shadings,
    extract_paths,
    extract_text,
)
from .raw_store import build_raw_store
from .resources import extract_raw


def extract_document(pdf_path: Path, out_dir: Path, document_id: str) -> ExtractionResult:
    if out_dir.exists():
        shutil.rmtree(out_dir)
    assets = out_dir / "assets"
    (assets / "fonts").mkdir(parents=True)
    (assets / "images").mkdir(parents=True)
    t0 = time.perf_counter()
    limitations: list[Limitation] = []
    doc = pymupdf.open(pdf_path)
    try:
        raw = extract_raw(pdf_path, out_dir / "raw")
        raw_store = build_raw_store(pdf_path, out_dir / "raw" / "store")
        fonts, tounicode = extract_fonts(doc, assets / "fonts")
        font_by_xref = {f.xref: f for f in fonts}
        for f in fonts:
            if f.strategy == "substitute":
                limitations.append(
                    Limitation(
                        scope=f"font:{f.xref}",
                        category="font",
                        message=f"{f.name} ({f.subtype}) cannot be re-embedded; a standard font will be substituted. "
                        + " ".join(f.notes),
                    )
                )
            elif f.strategy == "reference":
                limitations.append(
                    Limitation(scope=f"font:{f.xref}", category="font", message=f"{f.name} is not embedded in the original; the reference is kept.")
                )
        unicode_sets = {x: set(m.values()) for x, m in tounicode.items()}
        glyph_counts = {}
        for f in fonts:
            for k in ("program_num_glyphs",):
                if k in f.properties and f.properties[k].value:
                    glyph_counts[f.xref] = int(f.properties[k].value)

        images: dict[int, object] = {}
        image_res = []
        pages: list[PageInfo] = []
        elements = []
        for page in doc:
            pno = page.number + 1
            # image resources referenced by this page
            img_ids: dict[int, str] = {}
            for img in page.get_images(full=True):
                xref = img[0]
                if xref not in images:
                    try:
                        images[xref] = extract_image_resource(doc, xref, assets / "images")
                        image_res.append(images[xref])
                    except Exception as exc:
                        limitations.append(Limitation(scope=f"image:{xref}", category="image", message=f"Image extraction failed: {exc}"))
                        continue
                img_ids[xref] = images[xref].id
            raw_page = raw["pages"][page.number] if page.number < len(raw["pages"]) else {}
            inline_map, inline_res = ({}, [])
            if raw_page.get("inline_images"):
                inline_map, inline_res = extract_inline_images(page, assets / "images")
            image_res.extend(inline_res)

            def mask_resource(xref: int) -> str | None:
                if xref not in images:
                    try:
                        images[xref] = extract_image_resource(doc, xref, assets / "images")
                        image_res.append(images[xref])
                    except Exception:
                        return None
                return images[xref].id

            font_lookup: dict[str, list[int]] = {}
            for xref, *_rest in page.get_fonts(full=True):
                f = font_by_xref.get(xref)
                if not f:
                    continue
                font_lookup.setdefault(f.base_name, []).append(xref)
                if f.name != f.base_name:
                    font_lookup.setdefault(f.name, []).append(xref)

            ctx = PageContext(
                page=page,
                pno=pno,
                font_lookup=font_lookup,
                font_unicode_sets=unicode_sets,
                font_glyph_counts=glyph_counts,
                limitations=limitations,
            )
            drawings = page.get_drawings(extended=True)
            containers, path_cont = build_containers(drawings)
            extract_containers(ctx, containers)
            extract_paths(ctx, drawings, containers, path_cont)
            extract_text(ctx, containers)
            extract_images_and_shadings(ctx, containers, img_ids, inline_map, raw_page.get("smask_images"), mask_resource)
            ctx.elements.sort(key=lambda e: (e.seqno if e.seqno is not None else -1, 0 if e.type in ("clip", "group") else 1))

            _, image_only = page_is_image_only(page)
            if image_only:
                limitations.append(
                    Limitation(scope=f"page:{pno}", category="scanned", message="Page looks scanned/image-only; only the image is reconstructed.")
                )
            counts = Counter(e.type for e in ctx.elements)
            boxes = {}
            for name in ("bleedbox", "trimbox", "artbox"):
                try:
                    boxes[name] = rect_t(getattr(page, name))
                except Exception:
                    boxes[name] = None
            pages.append(
                PageInfo(
                    number=pno,
                    width=round(page.rect.width, 4),
                    height=round(page.rect.height, 4),
                    rotation=page.rotation,
                    mediabox=rect_t(page.mediabox),
                    cropbox=rect_t(page.cropbox),
                    boxes=boxes,
                    pdf_boxes={k: tuple(round(x, 4) for x in v) for k, v in raw_page.get("boxes", {}).items()},
                    to_pdf_matrix=mat_t(~page.transformation_matrix),
                    rotation_matrix=mat_t(page.rotation_matrix),
                    background=detect_background(page, ctx.elements),
                    element_counts=dict(counts),
                    image_only=image_only,
                    raw_content_file=raw_page.get("content_file"),
                    raw_resources_file=raw_page.get("resources_file"),
                )
            )
            elements.extend(ctx.elements)

        # Per-element limitation roll-up
        for e in elements:
            if e.extraction.status != "ok" and e.type != "shading":
                limitations.append(Limitation(scope=f"element:{e.id}", category=e.type, message="; ".join(e.extraction.notes)))
        for gs in raw["graphics_states"]:
            ent = gs["entries"]
            if ent.get("/SMask") not in (None, "/None"):
                limitations.append(
                    Limitation(scope=f"page:{gs['page']}", category="transparency", message=f"Soft mask in ExtGState {gs['name']} is not reconstructed.")
                )
            bm = ent.get("/BM")
            if bm not in (None, "/Normal", "/Compatible") and not isinstance(bm, list):
                limitations.append(
                    Limitation(scope=f"page:{gs['page']}", category="transparency", message=f"Blend mode {bm} in {gs['name']} is not reconstructed.")
                )
        limitations.append(
            Limitation(
                scope="document",
                category="color",
                message="Vector path colours are reported by MuPDF in RGB; original colour spaces (CMYK, ICC, spot) "
                "are listed in color_spaces but paths are rebuilt in DeviceRGB.",
            )
        )
        meta = {k: v for k, v in (doc.metadata or {}).items() if v}
        counts_all = Counter(e.type for e in elements)
        result = ExtractionResult(
            document_id=document_id,
            source_file="original.pdf",
            page_count=doc.page_count,
            metadata=meta,
            pages=pages,
            elements=elements,
            fonts=fonts,
            images=image_res,
            graphics_states=raw["graphics_states"],
            color_spaces=raw["color_spaces"],
            limitations=limitations,
            stats={
                "element_counts": dict(counts_all),
                "duration_ms": round((time.perf_counter() - t0) * 1000, 1),
                "pdf_version": raw.get("pdf_version"),
                "raw_pages": [{k: v for k, v in p.items() if k not in ("boxes",)} for p in raw["pages"]],
                "libraries": {"pymupdf": pymupdf.VersionBind},
                "raw_store": {
                    "manifest": "raw/store/manifest.json",
                    "objects": len(raw_store["objects"]),
                    "stream_objects": sum(1 for o in raw_store["objects"] if o["stream"]),
                    "content_bytes": sum(p["content_bytes"] for p in raw_store["pages"]),
                },
            },
        )
    finally:
        doc.close()
    (out_dir / "extraction.json").write_text(result.model_dump_json(indent=1), encoding="utf-8")
    return result
