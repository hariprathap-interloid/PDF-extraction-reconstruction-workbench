from __future__ import annotations

import builtins
import io
import shutil
import sys
from pathlib import Path

import pikepdf
import pymupdf
import pytest
from fastapi.testclient import TestClient
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))


@pytest.fixture(scope="session")
def sample_pdf(tmp_path_factory) -> Path:
    import make_test_pdf

    out = tmp_path_factory.mktemp("sample") / "test_document.pdf"
    make_test_pdf.main(str(out))
    return out


@pytest.fixture()
def client(tmp_path, monkeypatch):
    from app import storage

    monkeypatch.setattr(storage, "DATA_DIR", tmp_path / "data")
    from app.main import app

    return TestClient(app)


def test_full_api_pipeline(client, sample_pdf):
    r = client.post("/api/pdf/upload", files={"file": ("test.pdf", sample_pdf.read_bytes(), "application/pdf")})
    assert r.status_code == 200, r.text
    info = r.json()
    doc = info["document_id"]
    assert info["page_count"] == 2 and info["supported"]
    assert info["pages"][1]["rotation"] == 90

    r = client.post(f"/api/pdf/{doc}/extract")
    assert r.status_code == 200, r.text
    counts = r.json()["element_counts"]
    assert counts["text"] > 20 and counts["path"] > 20 and counts["image"] == 3 and counts["clip"] >= 1

    ex = client.get(f"/api/pdf/{doc}/extraction").json()
    el = ex["elements"][0]
    for key in ("id", "type", "page", "bbox", "properties", "resources", "extraction"):
        assert key in el
    sources = {p["source"] for e in ex["elements"] for p in e["properties"].values()}
    assert sources == {"extracted", "calculated", "inferred"}

    page_els = client.get(f"/api/pdf/{doc}/pages/1/elements").json()
    assert page_els and all(e["page"] == 1 for e in page_els)

    # JSON engine
    r = client.post(f"/api/pdf/{doc}/reconstruct?engine=json")
    assert r.status_code == 200, r.text
    assert r.json()["engine"] == "json"

    # raw engine (default)
    r = client.post(f"/api/pdf/{doc}/reconstruct")
    assert r.status_code == 200, r.text
    rep = r.json()
    assert rep["engine"] == "raw"
    assert all(p.startswith("raw/store/") for p in rep["inputs_used"])
    assert client.get(f"/api/pdf/{doc}/preview").headers["content-type"] == "application/pdf"

    r = client.post(f"/api/pdf/{doc}/compare")
    assert r.status_code == 200, r.text
    cmp = client.get(f"/api/pdf/{doc}/comparison").json()
    assert len(cmp["pages"]) == 2
    for p in cmp["pages"]:
        assert p["dimensions_match"]
        assert p["ssim"] > 0.98, p
    img = client.get(cmp["pages"][0]["images"]["heatmap"])
    assert img.status_code == 200 and img.headers["content-type"] == "image/png"


def test_reconstruction_never_reads_original(tmp_path, sample_pdf, monkeypatch):
    """Reconstruct from a copy of the extraction directory with the original
    out of reach; any attempt to open a PDF other than the output fails."""
    from app.extraction.engine import extract_document
    from app.reconstruction.engine import reconstruct

    work = tmp_path / "work"
    work.mkdir()
    shutil.copy(sample_pdf, work / "original.pdf")
    extract_document(work / "original.pdf", work / "extraction", "a" * 32)
    isolated = tmp_path / "isolated" / "extraction"
    shutil.copytree(work / "extraction", isolated)
    shutil.rmtree(work)  # the original no longer exists anywhere

    real_open = builtins.open
    opened: list[str] = []

    def guarded_open(file, *a, **k):
        opened.append(str(file))
        if str(file).lower().endswith(".pdf") and "out.pdf" not in str(file):
            raise AssertionError(f"reconstruction opened a PDF: {file}")
        return real_open(file, *a, **k)

    def guarded_fitz(*a, **k):
        if a and str(a[0]).lower().endswith(".pdf"):
            raise AssertionError(f"reconstruction opened a PDF with PyMuPDF: {a[0]}")
        return real_fitz(*a, **k)

    real_fitz = pymupdf.open
    real_pike = pikepdf.open
    monkeypatch.setattr(builtins, "open", guarded_open)
    monkeypatch.setattr(pymupdf, "open", guarded_fitz)
    monkeypatch.setattr(pikepdf, "open", lambda *a, **k: (_ for _ in ()).throw(AssertionError("pikepdf.open called")))
    rep = reconstruct(isolated, tmp_path / "out.pdf")
    monkeypatch.setattr(builtins, "open", real_open)
    monkeypatch.setattr(pikepdf, "open", real_pike)
    assert rep.elements_written["text"] > 20
    assert all(u.startswith("assets/") or u == "extraction.json" for u in rep.inputs_used)


def test_raw_engine_never_reads_original(tmp_path, sample_pdf, monkeypatch):
    """Raw engine: rebuild from a copy of raw/store only, original deleted, PDF opens blocked."""
    from app.extraction.engine import extract_document
    from app.reconstruction.raw_engine import reconstruct_raw

    work = tmp_path / "work"
    work.mkdir()
    shutil.copy(sample_pdf, work / "original.pdf")
    extract_document(work / "original.pdf", work / "extraction", "c" * 32)
    isolated = tmp_path / "isolated" / "extraction"
    shutil.copytree(work / "extraction" / "raw" / "store", isolated / "raw" / "store")
    shutil.rmtree(work)

    real_open = builtins.open

    def guarded_open(file, *a, **k):
        if str(file).lower().endswith(".pdf") and "out.pdf" not in str(file):
            raise AssertionError(f"raw engine opened a PDF: {file}")
        return real_open(file, *a, **k)

    real_pike = pikepdf.open

    def guarded_pike(src, *a, **k):
        if not isinstance(src, io.BytesIO):
            raise AssertionError(f"raw engine opened a PDF file with pikepdf: {src}")
        return real_pike(src, *a, **k)

    monkeypatch.setattr(builtins, "open", guarded_open)
    monkeypatch.setattr(pikepdf, "open", guarded_pike)
    rep = reconstruct_raw(isolated, tmp_path / "out.pdf")
    monkeypatch.undo()
    assert rep.engine == "raw" and rep.page_count == 2
    assert all(u.startswith("raw/store/") for u in rep.inputs_used)
    out = pymupdf.open(tmp_path / "out.pdf")
    assert out.page_count == 2 and out[1].rotation == 90
    assert "Quarterly Report" in out[0].get_text()


def test_regenerated_has_no_page_sized_images(tmp_path, sample_pdf):
    """The output's image XObjects are exactly the extracted image resources: no
    page-sized background raster is introduced."""
    from app.extraction.engine import extract_document
    from app.reconstruction.engine import reconstruct

    ex = extract_document(sample_pdf, tmp_path / "extraction", "b" * 32)
    reconstruct(tmp_path / "extraction", tmp_path / "out.pdf")
    doc = pymupdf.open(tmp_path / "out.pdf")
    sizes = sorted((i[2], i[3]) for p in doc for i in p.get_images(full=True))
    expected = sorted((i.width, i.height) for i in ex.images)
    assert set(sizes) == set(expected)
    for p in doc:
        for info in p.get_image_info():
            assert abs(pymupdf.Rect(info["bbox"])) < 0.5 * abs(p.rect)


def test_scanned_pdf_rejected(client):
    img = Image.new("RGB", (1200, 1600), "white")
    buf = io.BytesIO()
    img.save(buf, "JPEG")
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_image(page.rect, stream=buf.getvalue())
    data = doc.tobytes()
    r = client.post("/api/pdf/upload", files={"file": ("scan.pdf", data, "application/pdf")})
    assert r.status_code == 200
    info = r.json()
    assert info["supported"] is False and info["pages"][0]["image_only"]
    assert client.post(f"/api/pdf/{info['document_id']}/extract").status_code == 422


def test_non_pdf_rejected(client):
    r = client.post("/api/pdf/upload", files={"file": ("x.pdf", b"hello world", "application/pdf")})
    assert r.status_code == 415
