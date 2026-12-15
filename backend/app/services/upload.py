"""Upload validation: format check, page inventory, image-only detection."""

from __future__ import annotations

from pathlib import Path

import pymupdf

from ..schemas import DocumentInfo, PageSummary

IMAGE_ONLY_COVERAGE = 0.80  # an image covering >= 80% of the page and no text => scanned page


class InvalidPDF(Exception):
    pass


def page_is_image_only(page: pymupdf.Page) -> tuple[bool, bool]:
    """Return (has_text, image_only) for a page."""
    has_text = any(t["chars"] and t["type"] != 3 for t in page.get_texttrace())
    if has_text:
        return True, False
    area = abs(page.rect)
    if area <= 0:
        return False, False
    covered = 0.0
    for info in page.get_image_info():
        r = pymupdf.Rect(info["bbox"]) & page.rect
        covered = max(covered, abs(r) / area)
    return False, covered >= IMAGE_ONLY_COVERAGE


def inspect_pdf(path: Path, doc_id: str, file_name: str) -> DocumentInfo:
    head = path.read_bytes()[:1024]
    if b"%PDF-" not in head:
        raise InvalidPDF("File does not start with a PDF header (%PDF-).")
    try:
        doc = pymupdf.open(path)
    except Exception as exc:  # pragma: no cover - depends on file
        raise InvalidPDF(f"PyMuPDF could not open the file: {exc}") from exc
    try:
        if not doc.is_pdf:
            raise InvalidPDF("File is not a PDF document.")
        if doc.needs_pass:
            raise InvalidPDF("Encrypted PDFs requiring a password are not supported.")
        if doc.page_count == 0:
            raise InvalidPDF("PDF has no pages.")
        pages: list[PageSummary] = []
        warnings: list[str] = []
        for page in doc:
            has_text, image_only = page_is_image_only(page)
            r = page.rect  # rotated (display) rectangle
            pages.append(
                PageSummary(
                    number=page.number + 1,
                    width=round(r.width, 3),
                    height=round(r.height, 3),
                    rotation=page.rotation,
                    has_text=has_text,
                    image_only=image_only,
                )
            )
        n_img = sum(p.image_only for p in pages)
        supported = n_img < len(pages)
        if not supported:
            warnings.append(
                "All pages look like scanned/image-only pages (no text layer, a full-page image). "
                "Scanned PDFs are out of scope for this prototype; extraction is disabled."
            )
        elif n_img:
            warnings.append(
                f"{n_img} page(s) look image-only (scanned). They will be reconstructed from the image only "
                "and flagged as unsupported."
            )
        if any(not p.has_text for p in pages) and supported:
            warnings.append("Some pages contain no text.")
        meta_ver = doc.metadata.get("format", "") if doc.metadata else ""
        return DocumentInfo(
            document_id=doc_id,
            file_name=file_name,
            size_bytes=path.stat().st_size,
            page_count=doc.page_count,
            pdf_version=meta_ver or None,
            encrypted=bool(doc.is_encrypted),
            pages=pages,
            supported=supported,
            warnings=warnings,
            status={"uploaded": True, "extracted": False, "reconstructed": False, "compared": False},
        )
    finally:
        doc.close()
