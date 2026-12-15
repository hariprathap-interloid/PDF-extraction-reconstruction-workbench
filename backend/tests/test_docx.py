from __future__ import annotations

import builtins
import io
import shutil
import sys
import zipfile
from pathlib import Path

import pikepdf
import pymupdf
import pytest
from fontTools.ttLib import TTFont
from lxml import etree

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from test_pipeline import client, sample_pdf  # noqa: E402,F401  (fixtures)

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"

# schema sequence of the children we write (ECMA-376 CT_PPr / CT_RPr / CT_SectPr)
PPR_ORDER = ["pStyle", "keepNext", "widowControl", "tabs", "spacing", "ind", "jc", "rPr", "sectPr"]
RPR_ORDER = ["rStyle", "rFonts", "b", "bCs", "i", "iCs", "color", "spacing", "w", "kern", "position", "sz", "szCs", "lang"]
SECT_ORDER = ["headerReference", "footerReference", "type", "pgSz", "pgMar", "cols", "docGrid"]


@pytest.fixture(scope="module")
def built_docx(tmp_path_factory, sample_pdf):  # noqa: F811
    from app.docx.engine import build_docx
    from app.extraction.engine import extract_document

    tmp = tmp_path_factory.mktemp("docx")
    extract_document(sample_pdf, tmp / "extraction", "d" * 32)
    rep = build_docx(tmp / "extraction", tmp / "out.docx")
    return tmp / "out.docx", rep


def _local(el) -> str:
    return etree.QName(el).localname


def _check_order(parent, order: list[str]) -> None:
    names = [_local(c) for c in parent]
    idx = [order.index(n) for n in names]
    assert idx == sorted(idx), f"{_local(parent)} children out of schema order: {names}"


def test_docx_engine_never_reads_original(tmp_path, sample_pdf, monkeypatch):  # noqa: F811
    """Build the .docx from a copy of the extraction directory, original deleted, PDF opens blocked."""
    from app.docx.engine import build_docx
    from app.extraction.engine import extract_document

    work = tmp_path / "work"
    work.mkdir()
    shutil.copy(sample_pdf, work / "original.pdf")
    extract_document(work / "original.pdf", work / "extraction", "e" * 32)
    isolated = tmp_path / "isolated" / "extraction"
    shutil.copytree(work / "extraction", isolated)
    shutil.rmtree(work)

    real_open = builtins.open

    def guarded_open(file, *a, **k):
        if str(file).lower().endswith(".pdf"):
            raise AssertionError(f"docx engine opened a PDF: {file}")
        return real_open(file, *a, **k)

    def blocked(*a, **k):
        raise AssertionError("docx engine opened a PDF with a PDF library")

    monkeypatch.setattr(builtins, "open", guarded_open)
    monkeypatch.setattr(pymupdf, "open", blocked)
    monkeypatch.setattr(pikepdf, "open", blocked)
    rep = build_docx(isolated, tmp_path / "out.docx")
    monkeypatch.undo()
    assert rep.page_count == 2
    assert all(u.startswith("assets/") or u == "extraction.json" for u in rep.inputs_used)
    with zipfile.ZipFile(tmp_path / "out.docx") as z:
        assert "Quarterly Report" in z.read("word/document.xml").decode("utf-8")


def test_docx_package_structure(built_docx):
    path, rep = built_docx
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        for part in ("[Content_Types].xml", "_rels/.rels", "word/document.xml", "word/styles.xml", "word/settings.xml", "word/fontTable.xml"):
            assert part in names
        # every relationship target exists
        for rels in [n for n in names if n.endswith(".rels")]:
            base = rels.replace("_rels/", "").removesuffix(".rels")
            folder = base.rsplit("/", 1)[0] + "/" if "/" in base else ""
            for rel in etree.fromstring(z.read(rels)):
                target = rel.get("Target")
                assert (folder + target if rels != "_rels/.rels" else target) in names, f"{rels}: missing {target}"
        doc = etree.fromstring(z.read("word/document.xml"))
    body = doc.find(f"{{{W}}}body")
    sections = body.findall(f".//{{{W}}}sectPr")
    assert len(sections) == rep.page_count == 2
    for ppr in body.iter(f"{{{W}}}pPr"):
        _check_order(ppr, PPR_ORDER)
    for rpr in body.iter(f"{{{W}}}rPr"):
        _check_order(rpr, RPR_ORDER)
    for sp in sections:
        _check_order(sp, SECT_ORDER)
    # page 2 is stored landscape (/Rotate 90): laid out unrotated, reported
    pg = sections[-1].find(f"{{{W}}}pgSz")
    assert pg.get(f"{{{W}}}orient") == "landscape"
    assert any(l.category == "page-rotation" for l in rep.limitations)
    # the 90-degree span is reported, not silently dropped
    assert rep.skipped.get("rotated-text") == 1
    # white text whose dark fill is not drawn yet is reported
    assert any("near-white" in l.message for l in rep.limitations)


def test_docx_fonts_embedded_with_unicode_cmap(built_docx):
    """Embedded fonts de-obfuscate to valid TrueType with a Unicode cmap that
    covers the text they render."""
    path, rep = built_docx
    embedded = [f for f in rep.fonts if f.strategy == "embedded"]
    assert len(embedded) == 5 and all(f.cmap_entries > 0 for f in embedded)
    with zipfile.ZipFile(path) as z:
        table = etree.fromstring(z.read("word/fontTable.xml"))
        rels = {r.get("Id"): r.get("Target") for r in etree.fromstring(z.read("word/_rels/fontTable.xml.rels"))}
        seen = 0
        for font in table:
            for emb in font:
                if not _local(emb).startswith("embed"):
                    continue
                key = emb.get(f"{{{W}}}fontKey")
                data = bytearray(z.read("word/" + rels[emb.get(f"{{{R}}}id")]))
                kb = bytes.fromhex(key.strip("{}").replace("-", ""))[::-1]
                for i in range(32):
                    data[i] ^= kb[i % 16]
                t = TTFont(io.BytesIO(bytes(data)))
                assert t["name"].getDebugName(1) == font.get(f"{{{W}}}name")
                cmap = t.getBestCmap()
                assert cmap and ord("e") in cmap
                seen += 1
    assert seen == 5
    arial = [f for f in rep.fonts if f.family == "Arial" and f.strategy == "embedded"]
    assert {(f.bold, f.italic) for f in arial} == {(True, False), (False, False), (False, True)}


def test_docx_api(client, sample_pdf):  # noqa: F811
    from app.docx.render import word_available

    r = client.post("/api/pdf/upload", files={"file": ("test.pdf", sample_pdf.read_bytes(), "application/pdf")})
    doc = r.json()["document_id"]
    assert client.post(f"/api/pdf/{doc}/docx").status_code == 409  # not extracted yet
    assert client.post(f"/api/pdf/{doc}/extract").status_code == 200
    r = client.post(f"/api/pdf/{doc}/docx")
    assert r.status_code == 200, r.text
    assert r.json()["page_count"] == 2
    assert client.get(f"/api/pdf/{doc}/docx/report").json()["output_file"] == "reconstructed.docx"
    dl = client.get(f"/api/pdf/{doc}/docx/download")
    assert dl.status_code == 200 and dl.headers["content-type"].startswith("application/vnd.openxmlformats-officedocument.wordprocessingml")
    assert client.get(f"/api/pdf/{doc}").json()["status"]["docx"] is True
    if not word_available():
        pytest.skip("Microsoft Word not installed: Word render + comparison not tested")
    r = client.post(f"/api/pdf/{doc}/docx/compare")
    assert r.status_code == 200, r.text
    cmp = r.json()
    assert cmp["page_count_regenerated"] == 2
    assert cmp["summary"]["word_pages"] == 2 and cmp["summary"]["extra_word_pages"] == 0
    # text layout is measured separately from graphics (not written yet in M1)
    assert cmp["summary"]["text_spans_found"] == cmp["summary"]["text_spans_checked"]
    assert cmp["summary"]["text_dy_max_pt"] < 1.0 and cmp["summary"]["text_dx_max_pt"] < 1.0
    img = client.get(cmp["pages"][0]["images"]["heatmap"])
    assert img.status_code == 200 and img.headers["content-type"] == "image/png"
    assert client.get(f"/api/pdf/{doc}/docx/rendered").headers["content-type"] == "application/pdf"


def test_word_uses_embedded_fonts(tmp_path, sample_pdf, monkeypatch):  # noqa: F811
    """Decisive embedding check: give every embedded face a family name that is
    not installed anywhere. If Word renders it with its embedded-font loader
    (font names '___WRD_EMBED_SUB_*') at the right positions, the obfuscation,
    fontTable entries and relationships are correct."""
    from app.docx import engine
    from app.docx import fonts as F
    from app.docx.measure import text_placement
    from app.docx.render import docx_to_pdf, word_available
    from app.extraction.engine import extract_document

    if not word_available():
        pytest.skip("Microsoft Word not installed")
    extract_document(sample_pdf, tmp_path / "extraction", "f" * 32)

    class Renamed(F.FontSet):
        def __init__(self, data, read_asset):
            super().__init__(data, read_asset)
            observed: dict[str, dict[int, int]] = {}
            for e in data["elements"]:
                if e["type"] == "text" and e["resources"]:
                    for g in e["properties"]["glyphs"]["value"]:
                        if g[0] > 0:
                            observed.setdefault(e["resources"][0], {}).setdefault(g[0], g[1])
            assets = {f["id"]: f["asset"] for f in data["fonts"]}
            for fid, p in self.plans.items():
                if p.strategy == "embedded":
                    p.family = "WBTest " + p.family
                    p.program, p.metrics, _, _ = F.repair_truetype(
                        read_asset(assets[fid]), observed.get(fid, {}), p.family, F._style_name(p.bold, p.italic), p.bold, p.italic
                    )

    monkeypatch.setattr(engine, "FontSet", Renamed)
    engine.build_docx(tmp_path / "extraction", tmp_path / "out.docx")
    docx_to_pdf(tmp_path / "out.docx", tmp_path / "word.pdf")
    used = {f[3] for p in pymupdf.open(tmp_path / "word.pdf") for f in p.get_fonts()}
    assert sum("WRD_EMBED" in name for name in used) >= 5, used
    data = __import__("json").loads((tmp_path / "extraction" / "extraction.json").read_text(encoding="utf-8"))
    placed = text_placement(data, tmp_path / "word.pdf")
    assert placed["text_within_1pt_pct"] == 100.0, placed


TBLPR_ORDER = ["tblStyle", "tblpPr", "tblOverlap", "bidiVisual", "tblStyleRowBandSize", "tblStyleColBandSize", "tblW", "jc",
               "tblCellSpacing", "tblInd", "tblBorders", "shd", "tblLayout", "tblCellMar", "tblLook"]

LEFT = "Left column text that wraps over several lines of the narrow column on the page. " * 4
RIGHT = "Right column words continue here beside the left one, flowing down this column. " * 4


@pytest.fixture(scope="module")
def two_column(tmp_path_factory):
    """A full-width title above two text columns, drawn with base-14 Helvetica."""
    from app.docx.engine import build_docx
    from app.extraction.engine import extract_document

    tmp = tmp_path_factory.mktemp("cols")
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 80), "Two Column Layout Title Across The Page", fontname="helv", fontsize=16)
    assert page.insert_textbox(pymupdf.Rect(72, 110, 282, 400), LEFT, fontname="helv", fontsize=10) >= 0
    assert page.insert_textbox(pymupdf.Rect(313, 110, 523, 400), RIGHT, fontname="helv", fontsize=10) >= 0
    doc.save(tmp / "cols.pdf")
    extract_document(tmp / "cols.pdf", tmp / "extraction", "c" * 32)
    rep = build_docx(tmp / "extraction", tmp / "out.docx")
    return tmp, rep


def test_docx_columns_become_layout_table(two_column):
    tmp, rep = two_column
    body = etree.fromstring(zipfile.ZipFile(tmp / "out.docx").read("word/document.xml")).find(f"{{{W}}}body")
    blocks = [_local(c) for c in body]
    assert blocks.count("tbl") == 1, blocks
    # the title is a paragraph above the table, not inside it
    first_text = "".join(body[0].itertext())
    assert "Two Column Layout Title" in first_text
    tbl = body.find(f"{{{W}}}tbl")
    _check_order(tbl.find(f"{{{W}}}tblPr"), TBLPR_ORDER)
    cells = tbl.findall(f"{{{W}}}tr/{{{W}}}tc")
    assert len(cells) == 2
    left, right = (" ".join("".join(c.itertext()).split()) for c in cells)
    assert left.startswith("Left column text") and "Right" not in left
    assert right.startswith("Right column words") and "Left" not in right
    assert rep.counts["layout-tables"] == 1, rep.counts


def test_word_renders_columns_in_place(two_column):
    from app.docx.measure import text_placement
    from app.docx.render import docx_to_pdf, word_available

    if not word_available():
        pytest.skip("Microsoft Word not installed")
    tmp, _ = two_column
    starts = docx_to_pdf(tmp / "out.docx", tmp / "word.pdf")
    assert starts == [1] and pymupdf.open(tmp / "word.pdf").page_count == 1
    data = __import__("json").loads((tmp / "extraction" / "extraction.json").read_text(encoding="utf-8"))
    placed = text_placement(data, tmp / "word.pdf")
    assert placed["text_spans_found"] == placed["text_spans_checked"], placed
    assert placed["text_within_1pt_pct"] >= 95.0, placed
