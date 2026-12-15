"""FastAPI application: PDF Extraction & Reconstruction Workbench."""

from __future__ import annotations

import json
import shutil
import time
from pathlib import Path
from typing import Literal, Optional

from fastapi import FastAPI, File, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

from . import storage
from .comparison.engine import compare_documents
from .extraction.engine import extract_document
from .reconstruction.engine import reconstruct
from .reconstruction.raw_engine import reconstruct_raw
from .schemas import ComparisonResult, DocumentInfo, Element, ExtractionSummary, ReconstructionReport
from .services.upload import InvalidPDF, inspect_pdf

MAX_UPLOAD_BYTES = 100 * 1024 * 1024

app = FastAPI(title="PDF Extraction & Reconstruction Workbench", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)


def _dir(doc_id: str) -> Path:
    try:
        return storage.doc_dir(doc_id)
    except storage.DocumentNotFound:
        raise HTTPException(404, f"Document {doc_id} not found")


def _meta(doc_id: str) -> DocumentInfo:
    return DocumentInfo.model_validate(storage.read_json(_dir(doc_id) / "meta.json"))


def _set_status(doc_id: str, **flags: bool) -> None:
    info = _meta(doc_id)
    info.status.update(flags)
    storage.write_json(_dir(doc_id) / "meta.json", info.model_dump())


def _require(path: Path, what: str) -> Path:
    if not path.exists():
        raise HTTPException(409, f"{what} has not been produced yet")
    return path


# ------------------------------------------------------------------ documents


@app.get("/api/health")
def health() -> dict:
    return {"ok": True}


@app.get("/api/pdf", response_model=list[DocumentInfo])
def list_documents() -> list[DocumentInfo]:
    out = []
    for d in storage.list_documents():
        try:
            out.append(_meta(d))
        except Exception:
            continue
    return out


@app.post("/api/pdf/upload", response_model=DocumentInfo)
async def upload(file: UploadFile = File(...)) -> DocumentInfo:
    name = Path(file.filename or "upload.pdf").name
    if not name.lower().endswith(".pdf") and file.content_type not in ("application/pdf", "application/x-pdf"):
        raise HTTPException(415, "Only PDF files are accepted")
    data = await file.read()
    if not data:
        raise HTTPException(400, "Empty file")
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, f"File exceeds {MAX_UPLOAD_BYTES // (1024 * 1024)} MB")
    if b"%PDF-" not in data[:1024]:
        raise HTTPException(415, "File is not a PDF (missing %PDF- header)")
    doc_id = storage.new_document_id()
    d = storage.create_doc_dir(doc_id)
    (d / "original.pdf").write_bytes(data)
    try:
        info = inspect_pdf(d / "original.pdf", doc_id, name)
    except InvalidPDF as exc:
        shutil.rmtree(d, ignore_errors=True)
        raise HTTPException(422, str(exc))
    storage.write_json(d / "meta.json", info.model_dump())
    return info


@app.get("/api/pdf/{document_id}", response_model=DocumentInfo)
def get_document(document_id: str) -> DocumentInfo:
    return _meta(document_id)


@app.delete("/api/pdf/{document_id}")
def delete_document(document_id: str) -> dict:
    shutil.rmtree(_dir(document_id))
    return {"deleted": document_id}


@app.get("/api/pdf/{document_id}/original")
def get_original(document_id: str) -> FileResponse:
    p = _dir(document_id) / "original.pdf"
    return FileResponse(p, media_type="application/pdf", filename=_meta(document_id).file_name)


# ----------------------------------------------------------------- extraction


@app.post("/api/pdf/{document_id}/extract", response_model=ExtractionSummary)
def extract(document_id: str) -> ExtractionSummary:
    d = _dir(document_id)
    info = _meta(document_id)
    if not info.supported:
        raise HTTPException(422, "Scanned/image-only PDFs are not supported by this prototype")
    t0 = time.perf_counter()
    result = extract_document(d / "original.pdf", d / "extraction", document_id)
    # downstream results are stale now
    for stale in ("reconstructed.pdf", "reconstruction.json"):
        (d / stale).unlink(missing_ok=True)
    shutil.rmtree(d / "comparison", ignore_errors=True)
    _set_status(document_id, extracted=True, reconstructed=False, compared=False)
    counts: dict[str, int] = {}
    for e in result.elements:
        counts[e.type] = counts.get(e.type, 0) + 1
    return ExtractionSummary(
        document_id=document_id,
        page_count=result.page_count,
        element_counts=counts,
        font_count=len(result.fonts),
        image_count=len(result.images),
        limitations=result.limitations,
        duration_ms=round((time.perf_counter() - t0) * 1000, 1),
    )


@app.get("/api/pdf/{document_id}/extraction", response_model=None)
def get_extraction(document_id: str, include_elements: bool = Query(True)) -> FileResponse | JSONResponse:
    p = _require(_dir(document_id) / "extraction" / "extraction.json", "Extraction")
    if include_elements:
        return FileResponse(p, media_type="application/json")
    data = json.loads(p.read_text(encoding="utf-8"))
    data.pop("elements", None)
    return JSONResponse(data)


@app.get("/api/pdf/{document_id}/pages/{page_number}/elements", response_model=list[Element])
def page_elements(document_id: str, page_number: int, type: Optional[str] = None) -> list[dict]:
    p = _require(_dir(document_id) / "extraction" / "extraction.json", "Extraction")
    data = json.loads(p.read_text(encoding="utf-8"))
    if page_number < 1 or page_number > data["page_count"]:
        raise HTTPException(404, "Page out of range")
    return [e for e in data["elements"] if e["page"] == page_number and (type is None or e["type"] == type)]


@app.get("/api/pdf/{document_id}/assets/{kind}/{name}")
def get_asset(document_id: str, kind: str, name: str) -> FileResponse:
    if kind not in ("fonts", "images") or "/" in name or "\\" in name or name.startswith("."):
        raise HTTPException(400, "Invalid asset path")
    p = _dir(document_id) / "extraction" / "assets" / kind / name
    return FileResponse(_require(p, "Asset"))


@app.get("/api/pdf/{document_id}/raw/{name}")
def get_raw(document_id: str, name: str) -> FileResponse:
    if "/" in name or "\\" in name or name.startswith("."):
        raise HTTPException(400, "Invalid path")
    p = _dir(document_id) / "extraction" / "raw" / name
    return FileResponse(_require(p, "Raw file"), media_type="text/plain; charset=latin-1")


# ------------------------------------------------------------- reconstruction


@app.post("/api/pdf/{document_id}/reconstruct", response_model=ReconstructionReport)
def run_reconstruct(document_id: str, engine: Literal["raw", "json"] = Query("raw")) -> ReconstructionReport:
    """engine=raw (default): rebuild from the raw store (content streams + PDF objects).
    engine=json: rebuild from extraction.json + assets."""
    d = _dir(document_id)
    _require(d / "extraction" / "extraction.json", "Extraction")
    # Both engines are given the extraction directory only - never the original file.
    if engine == "raw":
        _require(d / "extraction" / "raw" / "store" / "manifest.json", "Raw store (re-run extraction)")
        report = reconstruct_raw(d / "extraction", d / "reconstructed.pdf", document_id)
    else:
        report = reconstruct(d / "extraction", d / "reconstructed.pdf", document_id)
    storage.write_json(d / "reconstruction.json", report.model_dump())
    shutil.rmtree(d / "comparison", ignore_errors=True)
    _set_status(document_id, reconstructed=True, compared=False)
    return report


@app.get("/api/pdf/{document_id}/reconstruction", response_model=ReconstructionReport)
def get_reconstruction(document_id: str) -> ReconstructionReport:
    p = _require(_dir(document_id) / "reconstruction.json", "Reconstruction")
    return ReconstructionReport.model_validate(storage.read_json(p))


@app.get("/api/pdf/{document_id}/preview")
def preview(document_id: str, download: bool = False) -> FileResponse:
    p = _require(_dir(document_id) / "reconstructed.pdf", "Reconstructed PDF")
    stem = Path(_meta(document_id).file_name).stem
    return FileResponse(
        p,
        media_type="application/pdf",
        filename=f"{stem}.regenerated.pdf",
        content_disposition_type="attachment" if download else "inline",
        headers={"Cache-Control": "no-store"},
    )


# ----------------------------------------------------------------- comparison


@app.post("/api/pdf/{document_id}/compare", response_model=ComparisonResult)
def run_compare(document_id: str, dpi: int = Query(110, ge=36, le=300), threshold: int = Query(32, ge=1, le=254)) -> ComparisonResult:
    d = _dir(document_id)
    _require(d / "reconstructed.pdf", "Reconstructed PDF")
    result = compare_documents(d / "original.pdf", d / "reconstructed.pdf", d / "comparison", document_id, dpi=dpi, threshold=threshold)
    storage.write_json(d / "comparison" / "comparison.json", result.model_dump())
    _set_status(document_id, compared=True)
    return result


@app.get("/api/pdf/{document_id}/comparison", response_model=ComparisonResult)
def get_comparison(document_id: str) -> ComparisonResult:
    p = _require(_dir(document_id) / "comparison" / "comparison.json", "Comparison")
    return ComparisonResult.model_validate(storage.read_json(p))


@app.get("/api/pdf/{document_id}/comparison/pages/{page}/{kind}.png")
def comparison_image(document_id: str, page: int, kind: str) -> FileResponse:
    if kind not in ("original", "regenerated", "heatmap"):
        raise HTTPException(404, "Unknown image kind")
    p = _dir(document_id) / "comparison" / f"page-{page}-{kind}.png"
    return FileResponse(_require(p, "Comparison image"), media_type="image/png", headers={"Cache-Control": "no-store"})
