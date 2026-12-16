"""AI conversion engine: everything after the model's answer, without Ollama.

The model only names layout regions; these tests give recorded or synthetic
answers and check what code makes of them: parsing, piece assignment, tables
from rules, columns, the build, the API, and that the original PDF is never read.
"""

from __future__ import annotations

import builtins
import json
import shutil
import sys
import zipfile
from dataclasses import dataclass
from pathlib import Path

import pymupdf
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from test_pipeline import client, sample_pdf  # noqa: E402,F401  (fixtures)

from app.docx.ai.description import check  # noqa: E402
from app.docx.ai.regions import Region, arrange, parse_regions, table_grid, to_description  # noqa: E402
from app.docx.tables import Edge  # noqa: E402


@dataclass
class U:
    """A stand-in for prepare.Unit."""

    id: str
    x0: float
    y0: float
    x1: float
    y1: float
    size: float = 7.0
    bold: bool = False
    text: str = "x"


def _leaves(desc):
    for b in desc["blocks"]:
        if b["type"] == "columns":
            for col in b["columns"]:
                yield from col
        else:
            yield b


# ------------------------------------------------------------------ parsing


def test_parse_regions_formats():
    qwen = '```json\n[\n {"bbox_2d": [100, 50, 500, 80], "label": "title"},\n {"bbox_2d": [100, 100, 900, 300], "label": "Table"}\n]\n```'
    rs = parse_regions(qwen, 612, 792)
    assert [r.label for r in rs] == ["title", "table"]
    assert rs[0].box == pytest.approx([61.2, 39.6, 306.0, 63.36])
    # Qwen2.5-VL answers in pixels of the image it was given
    px = parse_regions('[{"bbox_2d": [0, 0, 408, 528], "label": "chart"}]', 612, 792, "pixels", 816, 1056)
    assert px[0].label == "chart" and px[0].box == pytest.approx([0, 0, 306, 396])
    # cut off by the output limit: the complete items still count
    cut = parse_regions('[{"bbox_2d": [10, 10, 20, 20], "label": "text"}, {"bbox_2d": [30, 3', 1000, 1000)
    assert len(cut) == 1
    # a drifting model that writes lines; unknown labels become text, synonyms are mapped
    lines = parse_regions("paragraph 10 10 500 40\nsection_header 10 50 200 60\nwhatever 1 2 3 4", 1000, 1000)
    assert [r.label for r in lines] == ["text", "heading", "text"]


# ------------------------------------------------------------- regions -> structure


def test_table_rows_and_columns_from_rules():
    """Label/value cells (two lines each) are rows between rules, not one row per line;
    a value set off its column (form field) still lands in the column the fill sides give."""
    us = [
        U("a", 50, 100, 90, 105, text="LABEL A"), U("b", 50, 107, 80, 113, text="1"),
        U("c", 160, 100, 200, 105, text="LABEL B"), U("d", 160, 107, 190, 113, text="2"),
        U("e", 50, 130, 90, 135, text="LABEL C"), U("f", 50, 137, 80, 143, text="3"),
        U("g", 152, 130, 170, 135, text="N/A"),
    ]
    edges = [Edge("h", 120.0, 40, 260, None, "fill"), Edge("v", 150.0, 95, 150, None, "fill")]
    rows = table_grid(us, edges)
    assert [[sorted(u.id for u in c) for c in r] for r in rows] == [[["a", "b"], ["c", "d"]], [["e", "f"], ["g"]]]
    # without rules: rows from line gaps, columns from gutters
    plain = [U("h1", 10, 10, 40, 16, text="YEAR"), U("h2", 100, 10, 140, 16, text="TOTAL"), U("r1", 10, 30, 30, 36, text="2025"), U("r2", 100, 30, 140, 36, text="$1")]
    assert [[[u.id for u in c] for c in r] for r in table_grid(plain, [])] == [[["h1"], ["h2"]], [["r1"], ["r2"]]]


def test_description_columns_titles_and_figures():
    units = [
        U("t1", 40, 50, 300, 65, size=15, bold=True, text="Executive Summary"),
        U("t2", 530, 52, 565, 60, size=7, text="PART I"),  # beside the title
        U("t3", 40, 80, 290, 88, size=8, bold=True, text="Salient Facts"),
        U("t4", 320, 80, 420, 88, size=8, bold=True, text="Assessed Value by Tax Year"),
        U("t5", 50, 100, 100, 106, text="FACT"), U("t6", 50, 108, 100, 114, text="value"),
        U("t7", 320, 100, 340, 106, text="YEAR"), U("t8", 500, 100, 540, 106, text="TOTAL"),
        U("t9", 320, 112, 340, 118, text="2025"), U("t10", 500, 112, 540, 118, text="$9"),
        U("t11", 320, 124, 340, 130, text="2024"), U("t12", 500, 124, 540, 130, text="$8"),
        U("t13", 320, 150, 420, 158, size=8, bold=True, text="Trend"),
        U("t14", 420, 151, 460, 158, size=7, text="$9"),  # a value on the chart, inside the heading's box
        U("t15", 340, 240, 360, 246, text="2024"),
    ]
    regions = [
        Region("title", [38, 48, 310, 67]), Region("text", [525, 50, 570, 62]),
        Region("heading", [38, 78, 295, 90]), Region("table", [45, 95, 290, 118]),
        # the model's table box takes in its title: split off again
        Region("table", [315, 78, 560, 132]),
        Region("heading", [315, 148, 470, 160]), Region("chart", [315, 145, 560, 250]),
    ]
    desc, warns = to_description(regions, units, [])
    desc, more = check(desc, {u.id: u for u in units})
    assert not warns and not more
    leaves = list(_leaves(desc))
    ids = [i for b in leaves for i in (b.get("ids") or [x for r in b.get("rows", []) for c in r for x in c])]
    assert sorted(ids) == sorted(u.id for u in units)  # every piece once
    # title and PART I side by side; one two-column section below (headings, tables, chart)
    cols = [b for b in desc["blocks"] if b["type"] == "columns"]
    assert len(cols) == 2
    left, right = cols[1]["columns"]
    assert [b["type"] for b in right] == ["text", "table", "text", "figure"]
    table = right[1]
    assert table["header_rows"] == 1 and table["rows"][0] == [["t7"], ["t8"]]
    assert right[0]["ids"] == ["t4"]  # the table's title
    assert right[2]["ids"] == ["t13"] and set(right[3]["ids"]) == {"t14", "t15"}  # chart value left the heading


def test_arrange_keeps_full_width_text_out_of_columns():
    a = ({"type": "text", "ids": ["a"]}, [40, 100, 280, 200])
    b = ({"type": "text", "ids": ["b"]}, [320, 100, 560, 200])
    full = ({"type": "text", "ids": ["c"]}, [40, 220, 560, 260])
    out = arrange([a, b, full])
    assert [x["type"] for x in out] == ["columns", "text"]


# ------------------------------------------------------------------ build


def _guard_original(monkeypatch):
    real_open, real_pdf = builtins.open, pymupdf.open

    def guarded_open(file, *a, **k):
        if Path(str(file)).name == "original.pdf":
            raise AssertionError(f"AI engine opened the original: {file}")
        return real_open(file, *a, **k)

    def guarded_pdf(*a, **k):
        if a and isinstance(a[0], (str, Path)) and Path(str(a[0])).name == "original.pdf":
            raise AssertionError("AI engine opened the original with PyMuPDF")
        return real_pdf(*a, **k)

    monkeypatch.setattr(builtins, "open", guarded_open)
    monkeypatch.setattr(pymupdf, "open", guarded_pdf)


def test_ai_engine_builds_from_regions_and_never_reads_original(tmp_path, sample_pdf, monkeypatch):
    from app.docx.ai import engine as ai
    from app.docx.ai.prepare import prepare
    from app.docx.engine import build_docx
    from app.extraction.engine import extract_document

    work = tmp_path / "doc"
    work.mkdir()
    shutil.copy(sample_pdf, work / "original.pdf")
    extract_document(work / "original.pdf", work / "extraction", "a" * 32)
    (work / "original.pdf").unlink()
    _guard_original(monkeypatch)
    P = prepare(work / "extraction", pages=[1])
    pin = P.pages[0]
    assert pin.image and pin.image[:4] == b"\x89PNG" and pin.units
    # a recorded answer: one text region over the whole page
    rec = {"number": 1, "key": pin.key("m"), "model": "m", "regions": [{"label": "text", "box": [0, 0, pin.width, pin.height]}], "user_regions": None, "answer": "", "stats": {}}
    ai.save_record(work, 1, rec)
    desc, warns, src = ai.derive(P, 1, rec)
    assert src == "model" and not warns and len(desc["blocks"]) == 1
    planner, info = ai.planner_for(work, work / "extraction")
    assert info["pages"] == [1]
    rep = build_docx(work / "extraction", tmp_path / "out.docx", planner=planner)
    monkeypatch.undo()
    assert rep.page_count == len(P.pages)
    with zipfile.ZipFile(tmp_path / "out.docx") as z:
        assert "word/document.xml" in z.namelist()


def test_ai_api_review_correct_and_build(client, sample_pdf, monkeypatch):  # noqa: F811
    monkeypatch.setenv("OLLAMA_HOST", "http://127.0.0.1:9")  # nothing listens there
    r = client.post("/api/pdf/upload", files={"file": ("test.pdf", sample_pdf.read_bytes(), "application/pdf")})
    doc = r.json()["document_id"]
    assert client.post(f"/api/pdf/{doc}/extract").status_code == 200
    m = client.get("/api/ai/models").json()
    assert m["reachable"] is False and "not running" in m["error"]
    # analysing needs Ollama: a clear error, not a crash
    r = client.post(f"/api/pdf/{doc}/ai/analyze", json={"model": "x", "pages": [1]})
    assert r.status_code == 503
    st = client.get(f"/api/pdf/{doc}/ai").json()
    assert [p["status"] for p in st["pages"]] == ["none", "none"]
    # the user can draw regions without a model
    rv = client.get(f"/api/pdf/{doc}/ai/pages/1").json()
    assert rv["regions_source"] == "none" and rv["units"]
    W, H = rv["width"], rv["height"]
    rv = client.put(f"/api/pdf/{doc}/ai/pages/1/regions", json={"regions": [{"label": "text", "box": [0, 0, W, H]}]}).json()
    assert rv["regions_source"] == "user" and rv["outline"][0]["type"] == "text"
    assert client.get(f"/api/pdf/{doc}/ai/pages/1/image.png").headers["content-type"] == "image/png"
    rep = client.post(f"/api/pdf/{doc}/docx?engine=ai").json()
    assert rep["engine"] == "ai" and rep["ai_pages"] == [1] and rep["ai_reviewed_pages"] == [1]
    assert rep["limitations"][0]["category"] == "engine"
    # a rebuild without an engine keeps the last one; rules can be chosen again
    assert client.post(f"/api/pdf/{doc}/docx").json()["engine"] == "ai"
    assert client.post(f"/api/pdf/{doc}/docx?engine=rules").json()["engine"] == "rules"
    # back to the model's regions (none): the page is the rules' again
    rv = client.delete(f"/api/pdf/{doc}/ai/pages/1/regions").json()
    assert rv["regions_source"] == "model" and rv["outline"] == []
    assert json.loads(json.dumps(client.get(f"/api/pdf/{doc}/ai").json()))["pages"][0]["status"] == "none"  # built by the rules: no regions
