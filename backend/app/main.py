"""FastAPI application: PDF Extraction & Reconstruction Workbench."""

from __future__ import annotations

import json
import os
import re
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, Optional

from fastapi import Body, FastAPI, File, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

from . import mock_sources, storage
from .comparison.engine import compare_documents
from .docx.ai import engine as ai_engine, jobs as ai_jobs, ollama as ai_ollama
from .docx.binding import suggest as suggest_bindings
from .docx.engine import build_docx
from .docx.fill import fill_docx
from .docx.mapping import api_json, validate as validate_mapping
from .docx.measure import align_pages, text_placement
from .docx.render import WordUnavailable, docx_to_pdf
from .extraction.engine import extract_document
from .reconstruction.engine import reconstruct
from .reconstruction.raw_engine import reconstruct_raw
from .schemas import ComparisonResult, DocumentInfo, DocxReport, Element, ExtractionSummary, FillReport, Limitation, Mapping, ReconstructionReport, TemplateApi
from .services.upload import InvalidPDF, inspect_pdf

MAX_UPLOAD_BYTES = 100 * 1024 * 1024
FILL_FILES = ("filled.docx", "fill_report.json", "filled_render.pdf")
DOCX_FILES = ("reconstructed.docx", "docx_report.json", "docx_render.pdf", "docx_render.aligned.pdf", *FILL_FILES)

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


def _mapping(doc_id: str) -> Mapping | None:
    """The template mapping (user input). Kept outside extraction/: re-extracting keeps it."""
    p = _dir(doc_id) / "mapping.json"
    return Mapping.model_validate(storage.read_json(p)) if p.exists() else None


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
    for stale in ("reconstructed.pdf", "reconstruction.json", *DOCX_FILES):
        (d / stale).unlink(missing_ok=True)
    for stale_dir in ("comparison", "docx_comparison"):
        shutil.rmtree(d / stale_dir, ignore_errors=True)
    # AI layout regions are kept (user work, in page points); the page images are regenerated
    for img in ai_engine.ai_dir(d).glob("page-*.png"):
        img.unlink(missing_ok=True)
    _set_status(document_id, extracted=True, reconstructed=False, compared=False, docx=False, docx_compared=False)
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


# ----------------------------------------------------------------- word export


def _last_engine(d: Path) -> str:
    try:
        return storage.read_json(d / "docx_report.json").get("engine") or "rules"
    except Exception:
        return "rules"


@app.post("/api/pdf/{document_id}/docx", response_model=DocxReport)
def run_docx(document_id: str, engine: Optional[Literal["rules", "ai"]] = Query(None)) -> DocxReport:
    """Build an editable .docx from the extraction directory only (never the original).
    engine: rules (structure from geometry) or ai (pages with layout regions from a
    local model, reviewed or not, laid out from them; the other pages by rules).
    Default: the engine of the last build."""
    d = _dir(document_id)
    _require(d / "extraction" / "extraction.json", "Extraction")
    engine = engine or _last_engine(d)
    planner, info = (None, None)
    if engine == "ai":
        planner, info = ai_engine.planner_for(d, d / "extraction")
    report = build_docx(d / "extraction", d / "reconstructed.docx", document_id, title=Path(_meta(document_id).file_name).stem, mapping=_mapping(document_id), planner=planner)
    report.engine = engine
    if info is not None:
        report.ai_pages, report.ai_reviewed_pages, report.ai_models = info["pages"], info["reviewed"], info["models"]
        pages = ", ".join(map(str, info["pages"])) or "none"
        report.limitations.insert(
            0,
            Limitation(
                scope="document",
                category="engine",
                message=f"AI engine: page structure (text, tables, figures, columns) on page(s) {pages} comes from layout regions found by a local model "
                f"({', '.join(info['models']) or 'drawn by the user'}, through Ollama on this computer)"
                + (f" and corrected by the user on page(s) {', '.join(map(str, info['reviewed']))}" if info["reviewed"] else "")
                + "; text, fonts, positions and graphics come from the extraction as with the rule engine. Other pages: rule engine."
                + (f" {info['warnings']} placement warning(s): see AI Conversion." if info["warnings"] else ""),
            ),
        )
    storage.write_json(d / "docx_report.json", report.model_dump())
    (d / "docx_render.pdf").unlink(missing_ok=True)
    shutil.rmtree(d / "docx_comparison", ignore_errors=True)
    _set_status(document_id, docx=True, docx_compared=False)
    return report


@app.get("/api/pdf/{document_id}/docx/report", response_model=DocxReport)
def get_docx_report(document_id: str) -> DocxReport:
    p = _require(_dir(document_id) / "docx_report.json", "Word export")
    return DocxReport.model_validate(storage.read_json(p))


@app.get("/api/pdf/{document_id}/docx/download")
def download_docx(document_id: str) -> FileResponse:
    p = _require(_dir(document_id) / "reconstructed.docx", "Word export")
    stem = Path(_meta(document_id).file_name).stem
    return FileResponse(
        p,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        filename=f"{stem}.docx",
        headers={"Cache-Control": "no-store"},
    )


@app.post("/api/pdf/{document_id}/docx/compare", response_model=ComparisonResult)
def run_docx_compare(
    document_id: str, dpi: int = Query(110, ge=36, le=300), threshold: int = Query(32, ge=1, le=254)
) -> ComparisonResult:
    """Render the .docx with Microsoft Word, then measure that render against the original."""
    d = _dir(document_id)
    docx = _require(d / "reconstructed.docx", "Word export")
    try:
        starts = docx_to_pdf(docx, d / "docx_render.pdf")
    except WordUnavailable as exc:
        raise HTTPException(503, str(exc))
    except RuntimeError as exc:
        raise HTTPException(500, str(exc))
    aligned = d / "docx_render.aligned.pdf"
    overflow, overflow_notes = align_pages(d / "docx_render.pdf", starts, aligned)
    result = compare_documents(
        d / "original.pdf", aligned, d / "docx_comparison", document_id, dpi=dpi, threshold=threshold, image_route="docx/comparison"
    )
    data = storage.read_json(d / "extraction" / "extraction.json")
    result.summary.update(overflow)
    result.summary.update(text_placement(data, aligned))
    result.notes.append(
        "Regenerated = the .docx as laid out and exported to PDF by Microsoft Word; PDF page i is compared with the first Word page of section i."
    )
    result.notes += overflow_notes
    storage.write_json(d / "docx_comparison" / "comparison.json", result.model_dump())
    _set_status(document_id, docx_compared=True)
    return result


@app.get("/api/pdf/{document_id}/docx/comparison", response_model=ComparisonResult)
def get_docx_comparison(document_id: str) -> ComparisonResult:
    p = _require(_dir(document_id) / "docx_comparison" / "comparison.json", "Word comparison")
    return ComparisonResult.model_validate(storage.read_json(p))


@app.get("/api/pdf/{document_id}/docx/comparison/pages/{page}/{kind}.png")
def docx_comparison_image(document_id: str, page: int, kind: str) -> FileResponse:
    if kind not in ("original", "regenerated", "heatmap"):
        raise HTTPException(404, "Unknown image kind")
    p = _dir(document_id) / "docx_comparison" / f"page-{page}-{kind}.png"
    return FileResponse(_require(p, "Comparison image"), media_type="image/png", headers={"Cache-Control": "no-store"})


@app.get("/api/pdf/{document_id}/docx/rendered")
def docx_rendered(document_id: str) -> FileResponse:
    p = _require(_dir(document_id) / "docx_render.pdf", "Word render")
    return FileResponse(p, media_type="application/pdf", headers={"Cache-Control": "no-store"})


# ------------------------------------------------------------------ AI conversion


@app.get("/api/ai/models")
def ai_models() -> dict:
    """Local models (Ollama): which can see images, which is recommended."""
    st = ai_ollama.status()
    models = [m.__dict__ for m in st.models]
    vision = [m["name"] for m in models if m["vision"]]
    rec = ai_engine.DEFAULT_MODEL if ai_engine.DEFAULT_MODEL in vision else next((m for m in vision if "instruct" in m), vision[0] if vision else None)
    return {"reachable": st.reachable, "url": st.url, "version": st.version, "error": st.error, "models": models, "recommended": rec}


_prepared: dict[str, tuple[float, object]] = {}  # document id -> (extraction.json mtime, Prepared without images)


def _prepared_for(document_id: str):
    d = _dir(document_id)
    ej = _require(d / "extraction" / "extraction.json", "Extraction")
    m = ej.stat().st_mtime
    hit = _prepared.get(document_id)
    if hit is None or hit[0] != m:
        from .docx.ai.prepare import prepare

        _prepared[document_id] = (m, prepare(d / "extraction", images=False))
    return _prepared[document_id][1]


@app.get("/api/pdf/{document_id}/ai")
def ai_state(document_id: str) -> dict:
    """Per page: whether the AI found its regions (done / reviewed / none), and the running job."""
    d = _dir(document_id)
    info = _meta(document_id)
    job = ai_jobs.current(document_id)
    pages = []
    for p in info.pages:
        rec = ai_engine.load_record(d, p.number)
        pages.append(
            {
                "number": p.number,
                "status": ai_engine.page_status(rec),
                "model": (rec or {}).get("model"),
                "regions": len(((rec or {}).get("user_regions") if (rec or {}).get("user_regions") is not None else (rec or {}).get("regions")) or []),
                "seconds": ((rec or {}).get("stats") or {}).get("total_seconds"),
            }
        )
    report = storage.read_json(d / "docx_report.json") if (d / "docx_report.json").exists() else None
    return {
        "pages": pages,
        "job": job.dump() if job else None,
        "busy_elsewhere": (lambda j: j.document_id if j and j.document_id != document_id else None)(ai_jobs.running()),
        "docx_engine": (report or {}).get("engine"),
        "docx_ai_pages": (report or {}).get("ai_pages") or [],
    }


@app.post("/api/pdf/{document_id}/ai/analyze")
def ai_analyze(document_id: str, body: dict = Body(...)) -> dict:
    """Start finding layout regions with a local model: {model, pages: [n...], force}."""
    d = _dir(document_id)
    _require(d / "extraction" / "extraction.json", "Extraction")
    model = str(body.get("model") or ai_engine.DEFAULT_MODEL)
    n_pages = _meta(document_id).page_count
    pages = sorted({int(n) for n in body.get("pages") or [] if 1 <= int(n) <= n_pages})
    if not pages:
        raise HTTPException(422, "Choose at least one page")
    st = ai_ollama.status()
    if not st.reachable:
        raise HTTPException(503, st.error or "Ollama is not running")
    m = next((x for x in st.models if x.name == model), None)
    if m is None:
        raise HTTPException(422, f"Model {model} is not installed in Ollama (run: ollama pull {model})")
    if not m.vision:
        raise HTTPException(422, f"Model {model} cannot read images; choose a vision model")
    try:
        job = ai_jobs.start(document_id, d, d / "extraction", model, pages, bool(body.get("force")), m.family)
    except ai_jobs.Busy as exc:
        raise HTTPException(409, str(exc))
    return job.dump()


@app.post("/api/pdf/{document_id}/ai/cancel")
def ai_cancel(document_id: str) -> dict:
    return {"cancelled": ai_jobs.cancel(document_id)}


@app.get("/api/pdf/{document_id}/ai/pages/{page}")
def ai_page(document_id: str, page: int) -> dict:
    """Review data: the text pieces, the regions (the user's or the model's) and the structure derived from them."""
    d = _dir(document_id)
    P = _prepared_for(document_id)
    if not 1 <= page <= len(P.pages):
        raise HTTPException(404, "No such page")
    return ai_engine.review(d, P, page)


@app.put("/api/pdf/{document_id}/ai/pages/{page}/regions")
def ai_set_regions(document_id: str, page: int, body: dict = Body(...)) -> dict:
    """The user's corrected regions ({regions: [{label, box}]}, page points); the structure is derived again, without the model."""
    d = _dir(document_id)
    P = _prepared_for(document_id)
    if not 1 <= page <= len(P.pages):
        raise HTTPException(404, "No such page")
    regions = body.get("regions")
    if not isinstance(regions, list):
        raise HTTPException(422, "regions must be a list")
    ai_engine.set_user_regions(d, page, regions)
    return ai_engine.review(d, P, page)


@app.delete("/api/pdf/{document_id}/ai/pages/{page}/regions")
def ai_reset_regions(document_id: str, page: int) -> dict:
    """Back to the model's regions."""
    d = _dir(document_id)
    P = _prepared_for(document_id)
    ai_engine.set_user_regions(d, page, None)
    return ai_engine.review(d, P, page)


@app.get("/api/pdf/{document_id}/ai/pages/{page}/image.png")
def ai_page_image(document_id: str, page: int) -> FileResponse:
    """The page image the model sees (regenerated by the raw engine, form-field text drawn in)."""
    d = _dir(document_id)
    p = ai_engine.ai_dir(d) / f"page-{page}.png"
    if not p.exists():
        from .docx.ai.prepare import prepare

        _require(d / "extraction" / "extraction.json", "Extraction")
        P = prepare(d / "extraction", pages=[page])
        if not 1 <= page <= len(P.pages) or P.pages[page - 1].image is None:
            raise HTTPException(404, "No page image")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(P.pages[page - 1].image)
    return FileResponse(p, media_type="image/png", headers={"Cache-Control": "no-store"})


# ------------------------------------------------------------------ template mapping


@app.get("/api/pdf/{document_id}/mapping", response_model=Mapping)
def get_mapping(document_id: str) -> Mapping:
    """The template mapping; an empty one when none was saved yet."""
    return _mapping(document_id) or Mapping(document_id=document_id)


@app.put("/api/pdf/{document_id}/mapping", response_model=Mapping)
def put_mapping(document_id: str, mapping: Mapping) -> Mapping:
    """Save the mapping (which text elements are API fields). The .docx must be
    rebuilt to carry it (POST /docx applies the saved mapping)."""
    d = _dir(document_id)
    data = storage.read_json(_require(d / "extraction" / "extraction.json", "Extraction"))
    errors = validate_mapping(mapping, data)
    if errors:
        raise HTTPException(422, errors)
    if mapping.source is not None:
        try:
            mock_sources.load_data(mapping.source)
        except mock_sources.UnknownSource:
            raise HTTPException(422, [f"unknown mock data source '{mapping.source}'"])
    mapping.document_id = document_id
    mapping.updated_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    storage.write_json(d / "mapping.json", mapping.model_dump())
    for stale in FILL_FILES:  # filled with the previous mapping
        (d / stale).unlink(missing_ok=True)
    return mapping


@app.get("/api/pdf/{document_id}/mapping/api-json", response_model=TemplateApi)
def get_mapping_api_json(document_id: str, download: bool = Query(False)) -> TemplateApi | JSONResponse:
    """The API contract: fields with their tags and positions, an example payload
    (the PDF's own text) and a JSON Schema for the data the template takes."""
    d = _dir(document_id)
    data = storage.read_json(_require(d / "extraction" / "extraction.json", "Extraction"))
    mapping = _mapping(document_id) or Mapping(document_id=document_id)
    report = DocxReport.model_validate(storage.read_json(d / "docx_report.json")) if (d / "docx_report.json").exists() else None
    current = bool(report and mapping.updated_at and report.mapping_updated_at == mapping.updated_at)
    result = api_json(mapping, data, report.template_controls if current else None, current, f"/api/pdf/{document_id}/docx/download")
    if download:
        stem = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(_meta(document_id).file_name).stem) or "document"
        return JSONResponse(result.model_dump(), headers={"Content-Disposition": f'attachment; filename="{stem}.template-api.json"'})
    return result


# ------------------------------------------------------------------ mock API data and filling


def _mock(source: str):
    try:
        return mock_sources.load_data(source)
    except mock_sources.UnknownSource:
        raise HTTPException(404, f"Unknown mock data source '{source}'")
    except ValueError as exc:
        raise HTTPException(422, f"Mock data source '{source}' is not valid JSON: {exc}")


@app.get("/api/mock/sources")
def mock_source_list() -> dict:
    """Mock GET APIs to fill templates with: backend/mocks/<id>.json (WORKBENCH_MOCK_DIR)."""
    return {"sources": mock_sources.list_sources(), "dir": str(mock_sources.MOCK_DIR)}


@app.get("/api/mock/data")
def mock_data(source: str) -> object:
    """The sample response of one mock API."""
    return _mock(source)


@app.get("/api/pdf/{document_id}/mapping/suggest")
def suggest_mapping(document_id: str, source: str) -> dict:
    """Bindings proposed by matching the mock data's values (in every display format)
    against the extracted text: text fields and repeating table rows. Elements already
    in the saved mapping are skipped."""
    d = _dir(document_id)
    data = storage.read_json(_require(d / "extraction" / "extraction.json", "Extraction"))
    mapping = _mapping(document_id) or Mapping()
    owned = {e for f in mapping.fields for e in [*f.element_ids, *f.drop_element_ids, *(x for c in f.columns for x in c.element_ids)]}
    return suggest_bindings(_mock(source), data, owned)


def _current_template(document_id: str) -> tuple[Path, Mapping]:
    """The tagged .docx built with the saved mapping (rebuilt when it is older)."""
    d = _dir(document_id)
    mapping = _mapping(document_id)
    if mapping is None or not mapping.fields:
        raise HTTPException(409, "Save a template mapping with at least one field first")
    report = DocxReport.model_validate(storage.read_json(d / "docx_report.json")) if (d / "docx_report.json").exists() else None
    if report is None or report.mapping_updated_at != mapping.updated_at or not (d / "reconstructed.docx").exists():
        run_docx(document_id, None)  # the engine of the last build
    return d / "reconstructed.docx", mapping


@app.post("/api/pdf/{document_id}/docx/fill", response_model=FillReport)
def fill_template(document_id: str, source: Optional[str] = Query(None), data: Optional[dict] = Body(None)) -> FillReport:
    """Fill the tagged template with API data: the JSON body when given, else the mock
    source (query, or the mapping's). Writes filled.docx (still editable, controls kept)."""
    d = _dir(document_id)
    template, mapping = _current_template(document_id)
    src = None
    if data is None:
        src = source or mapping.source
        if not src:
            raise HTTPException(422, "Give API data in the request body or a mock source")
        data = _mock(src)
    (d / "filled_render.pdf").unlink(missing_ok=True)
    report = fill_docx(template, d / "filled.docx", mapping, data, document_id, src)
    storage.write_json(d / "fill_report.json", report.model_dump())
    return report


@app.get("/api/pdf/{document_id}/docx/fill/report", response_model=FillReport)
def get_fill_report(document_id: str) -> FillReport:
    return FillReport.model_validate(storage.read_json(_require(_dir(document_id) / "fill_report.json", "Filled document")))


@app.post("/api/pdf/{document_id}/docx/fill/render")
def render_filled(document_id: str) -> dict:
    """Lay the filled document out with Microsoft Word and export it to PDF (preview)."""
    d = _dir(document_id)
    filled = _require(d / "filled.docx", "Filled document")
    try:
        starts = docx_to_pdf(filled, d / "filled_render.pdf")
    except WordUnavailable as exc:
        raise HTTPException(503, str(exc))
    except RuntimeError as exc:
        raise HTTPException(500, str(exc))
    import pymupdf

    with pymupdf.open(d / "filled_render.pdf") as doc:
        pages = doc.page_count
    return {"word_pages": pages, "pdf_pages": _meta(document_id).page_count, "section_starts": starts}


@app.get("/api/pdf/{document_id}/docx/fill/rendered")
def filled_rendered(document_id: str) -> FileResponse:
    p = _require(_dir(document_id) / "filled_render.pdf", "Word render of the filled document")
    return FileResponse(p, media_type="application/pdf", headers={"Cache-Control": "no-store"})


@app.get("/api/pdf/{document_id}/docx/fill/download")
def download_filled(document_id: str) -> FileResponse:
    p = _require(_dir(document_id) / "filled.docx", "Filled document")
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(_meta(document_id).file_name).stem) or "document"
    return FileResponse(
        p,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        filename=f"{stem}.filled.docx",
        headers={"Cache-Control": "no-store"},
    )


@app.post("/api/pdf/{document_id}/docx/fill/open")
def open_filled_in_word(document_id: str) -> dict:
    """Local use only: open a copy of the filled document in Word on this machine, for
    editing (the copy, so the workbench can fill again while it is open)."""
    d = _dir(document_id)
    filled = _require(d / "filled.docx", "Filled document")
    if os.name != "nt":
        raise HTTPException(503, "Opening in Word needs the workbench to run on Windows with Microsoft Word.")
    edits = d / "word_edits"
    edits.mkdir(exist_ok=True)
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(_meta(document_id).file_name).stem) or "document"
    copy = edits / f"{stem}.filled-{time.strftime('%Y%m%d-%H%M%S')}.docx"
    shutil.copyfile(filled, copy)
    os.startfile(copy)  # noqa: S606 - local workbench: the user's own Word
    return {"opened": str(copy)}
