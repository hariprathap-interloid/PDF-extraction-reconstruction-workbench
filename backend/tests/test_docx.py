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
WP = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
WPS = "http://schemas.microsoft.com/office/word/2010/wordprocessingShape"

# schema sequence of the children we write (ECMA-376 CT_PPr / CT_RPr / CT_SectPr)
PPR_ORDER = ["pStyle", "keepNext", "widowControl", "numPr", "tabs", "spacing", "ind", "jc", "rPr", "sectPr"]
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
    # the 90-degree span becomes a rotated text box
    assert rep.counts.get("text-boxes") == 1
    boxes = list(body.iter(f"{{{WPS}}}txbx"))
    assert len(boxes) == 1 and "".join(boxes[0].itertext()).strip()
    # images become pictures, each media part referenced; the soft-masked one keeps its alpha
    assert rep.counts.get("pictures", 0) >= 1 and rep.counts.get("media-parts", 0) >= 1
    with zipfile.ZipFile(path) as z:
        media = [n for n in z.namelist() if n.startswith("word/media/")]
        assert media
        from PIL import Image

        modes = {Image.open(io.BytesIO(z.read(n))).mode for n in media}
    assert "RGBA" in modes
    # every floating object hangs from a paragraph, never from the page
    anchors = list(body.iter(f"{{{WP}}}anchor"))
    assert anchors
    for a in anchors:
        assert a.find(f"{{{WP}}}positionV").get("relativeFrom") == "paragraph"
        assert a.find(f"{{{WP}}}positionH").get("relativeFrom") == "margin"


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
        def __init__(self, data, read_asset, raw=None):
            super().__init__(data, read_asset, raw)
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


TCPR_ORDER = ["cnfStyle", "tcW", "gridSpan", "hMerge", "vMerge", "tcBorders", "shd", "noWrap", "tcMar", "textDirection", "tcFitText", "vAlign", "hideMark"]
TRPR_ORDER = ["cantSplit", "trHeight", "tblHeader"]
BORDER_ORDER = ["top", "left", "bottom", "right", "insideH", "insideV"]


@pytest.fixture(scope="module")
def ruled_table(tmp_path_factory):
    """A ruled 3-column table (header fill, right-aligned numbers, one row whose
    first two cells are merged), plus decoys that must not become tables: an
    underlined heading and a vertical accent bar beside it."""
    from app.docx.engine import build_docx
    from app.extraction.engine import extract_document

    tmp = tmp_path_factory.mktemp("ruled")
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    # decoys
    page.draw_rect(pymupdf.Rect(60, 66, 63, 82), color=None, fill=(0.8, 0.4, 0.2))
    page.insert_text((70, 80), "Quarterly Figures", fontname="helv", fontsize=14)
    page.draw_line((70, 86), (300, 86), color=(0, 0, 0), width=1)
    # table: x 70 | 250 | 400 | 520 ; rows of 22 pt from y 120
    xs, y0, rh = [70, 250, 400, 520], 120, 22
    rows = [("Region", "Units", "Revenue"), ("North", "1,204", "88,100"), ("Total of all regions", None, "102,955"), ("South", "982", "14,855")]
    page.draw_rect(pymupdf.Rect(xs[0], y0, xs[-1], y0 + rh), color=None, fill=(0.15, 0.39, 0.92))
    for i in range(len(rows) + 1):
        page.draw_line((xs[0], y0 + i * rh), (xs[-1], y0 + i * rh), color=(0.58, 0.77, 0.99), width=0.75)
    for x in xs:
        for i, r in enumerate(rows):
            if x == xs[1] and r[1] is None:
                continue  # merged: no rule between the first two cells of this row
            page.draw_line((x, y0 + i * rh), (x, y0 + (i + 1) * rh), color=(0.58, 0.77, 0.99), width=0.75)
    for i, (a, b, c) in enumerate(rows):
        base = y0 + i * rh + 15
        col = (1, 1, 1) if i == 0 else (0, 0, 0)
        page.insert_text((xs[0] + 6, base), a, fontname="helv", fontsize=10, color=col)
        for x_right, text in ((xs[2] - 6, b), (xs[3] - 6, c)):
            if text:
                page.insert_text((x_right - pymupdf.get_text_length(text, "helv", 10), base), text, fontname="helv", fontsize=10, color=col)
    page.insert_text((70, 250), "Text after the table continues in the normal flow.", fontname="helv", fontsize=10)
    doc.save(tmp / "ruled.pdf")
    extract_document(tmp / "ruled.pdf", tmp / "extraction", "a" * 32)
    rep = build_docx(tmp / "extraction", tmp / "out.docx")
    return tmp, rep


def test_docx_ruled_table_becomes_word_table(ruled_table):
    tmp, rep = ruled_table
    body = etree.fromstring(zipfile.ZipFile(tmp / "out.docx").read("word/document.xml")).find(f"{{{W}}}body")
    tbls = body.findall(f"{{{W}}}tbl")
    assert len(tbls) == 1, "decoys (underline, accent bar) must not become tables"
    assert rep.counts["grid-tables"] == 1
    tbl = tbls[0]
    _check_order(tbl.find(f"{{{W}}}tblPr"), TBLPR_ORDER)
    assert [round(int(g.get(f"{{{W}}}w")) / 20) for g in tbl.find(f"{{{W}}}tblGrid")] == [180, 150, 120]
    rows = tbl.findall(f"{{{W}}}tr")
    assert len(rows) == 4
    texts = [[" ".join("".join(c.itertext()).split()) for c in r.findall(f"{{{W}}}tc")] for r in rows]
    assert texts[0] == ["Region", "Units", "Revenue"]
    assert texts[1] == ["North", "1,204", "88,100"]
    assert texts[2] == ["Total of all regions", "102,955"]  # merged first two cells
    for r in rows:
        trpr = r.find(f"{{{W}}}trPr")
        _check_order(trpr, TRPR_ORDER)
        assert trpr.find(f"{{{W}}}trHeight").get(f"{{{W}}}hRule") == "atLeast"
        for tc in r.findall(f"{{{W}}}tc"):
            tcpr = tc.find(f"{{{W}}}tcPr")
            _check_order(tcpr, TCPR_ORDER)
            _check_order(tcpr.find(f"{{{W}}}tcBorders"), BORDER_ORDER)
    merged = rows[2].findall(f"{{{W}}}tc")[0].find(f"{{{W}}}tcPr")
    assert merged.find(f"{{{W}}}gridSpan").get(f"{{{W}}}val") == "2"
    head = rows[0].findall(f"{{{W}}}tc")[0].find(f"{{{W}}}tcPr")
    assert head.find(f"{{{W}}}shd").get(f"{{{W}}}fill") == "2663EB"
    top = rows[1].findall(f"{{{W}}}tc")[1].find(f"{{{W}}}tcPr/{{{W}}}tcBorders/{{{W}}}top")
    assert top.get(f"{{{W}}}val") == "single" and top.get(f"{{{W}}}sz") == "6" and top.get(f"{{{W}}}color") == "94C4FC"
    # numbers keep their column's right alignment
    num = rows[1].findall(f"{{{W}}}tc")[1].find(f"{{{W}}}p/{{{W}}}pPr/{{{W}}}jc")
    assert num is not None and num.get(f"{{{W}}}val") == "right"
    # the table's paths are written; only the two decoys are reported as not written
    # the decoys are written as shapes (floating, anchored), nothing is left out
    assert rep.counts.get("shapes") == 2
    assert not [l.message for l in rep.limitations if l.category == "not-written"]


def test_word_renders_ruled_table_in_place(ruled_table):
    from app.docx.measure import text_placement
    from app.docx.render import docx_to_pdf, word_available

    if not word_available():
        pytest.skip("Microsoft Word not installed")
    tmp, _ = ruled_table
    assert docx_to_pdf(tmp / "out.docx", tmp / "word.pdf") == [1]
    data = __import__("json").loads((tmp / "extraction" / "extraction.json").read_text(encoding="utf-8"))
    placed = text_placement(data, tmp / "word.pdf")
    assert placed["text_spans_found"] == placed["text_spans_checked"], placed
    assert placed["text_within_1pt_pct"] == 100.0, placed
    # Word draws the ruled grid where the PDF has it, and the heading's underline (a shape)
    rules = [d["rect"] for d in pymupdf.open(tmp / "word.pdf")[0].get_drawings() if d["rect"].height < 2 and d["rect"].width > 50]
    ys = sorted({round(r.y0 + r.height / 2) for r in rules})
    assert ys == [86, 120, 142, 164, 186, 208], ys


def test_word_table_row_added_reflows_page(ruled_table):
    """Editability: add a row to the table in Word; the text below moves down by
    about one row and the new row continues the table's formatting."""
    from app.docx.render import docx_to_pdf, word_available

    if not word_available():
        pytest.skip("Microsoft Word not installed")
    tmp, _ = ruled_table
    docx_to_pdf(tmp / "out.docx", tmp / "plain.pdf")
    # as a user does it: cursor in the 'North' row, Insert Rows Below (works on merged tables too)
    docx_to_pdf(
        tmp / "out.docx",
        tmp / "added.pdf",
        edit="$r = $doc.Tables.Item(1).Range; [void]$r.Find.Execute('North'); $r.Select(); [void]$word.Selection.InsertRowsBelow(1)",
    )

    def after_y(pdf):
        page = pymupdf.open(pdf)[0]
        hit = page.search_for("Text after the table")
        assert hit, "text after the table missing"
        return hit[0].y1, sum(1 for d in page.get_drawings() if d["rect"].height < 2 and d["rect"].width > 50)

    y_plain, rules_plain = after_y(tmp / "plain.pdf")
    y_added, rules_added = after_y(tmp / "added.pdf")
    assert 18 <= y_added - y_plain <= 26, (y_plain, y_added)  # one 22 pt row
    assert rules_added > rules_plain  # the new row is ruled like the others


# ------------------------------------------------------------ M3: floating objects


@pytest.fixture(scope="module")
def floating(tmp_path_factory):
    """A header bar with white text, a rounded callout card, a photo with a soft
    mask (transparent corners), a rotated side note, and an orange pill inside
    a shaded table cell (Word paints cell shading over objects behind text)."""
    from PIL import Image, ImageDraw

    from app.docx.engine import build_docx
    from app.extraction.engine import extract_document

    tmp = tmp_path_factory.mktemp("floating")
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.draw_rect(pymupdf.Rect(0, 0, 595, 60), color=None, fill=(0.12, 0.23, 0.37))
    page.insert_text((40, 40), "SITE REPORT", fontname="helv", fontsize=20, color=(1, 1, 1))
    page.insert_text((40, 100), "Body line one of the introduction.", fontname="helv", fontsize=11)
    page.insert_text((40, 114), "Body line two of the introduction.", fontname="helv", fontsize=11)
    page.draw_rect(pymupdf.Rect(40, 150, 300, 220), color=(0.95, 0.66, 0), fill=(1, 0.97, 0.9), width=1, radius=0.15)
    page.insert_text((55, 190), "Callout text inside the card.", fontname="helv", fontsize=10)
    im = Image.new("RGBA", (200, 200), (0, 0, 0, 0))
    ImageDraw.Draw(im).ellipse((0, 0, 199, 199), fill=(200, 30, 30, 255))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    page.insert_image(pymupdf.Rect(350, 150, 450, 250), stream=buf.getvalue())
    page.insert_text((560, 520), "Document ref QF-014", fontname="helv", fontsize=7, rotate=90)
    # a two-column ruled table with a grey header cell holding an orange pill
    xs, y0, rh = [40, 240, 440], 300, 24
    page.draw_rect(pymupdf.Rect(xs[0], y0, xs[-1], y0 + rh), color=None, fill=(0.9, 0.9, 0.9))
    page.draw_rect(pymupdf.Rect(250, y0 + 5, 300, y0 + 19), color=None, fill=(0.76, 0.39, 0.17), radius=0.4)
    for i in range(4):
        page.draw_line((xs[0], y0 + i * rh), (xs[-1], y0 + i * rh), color=(0.5, 0.5, 0.5), width=0.75)
    for x in xs:
        page.draw_line((x, y0), (x, y0 + 3 * rh), color=(0.5, 0.5, 0.5), width=0.75)
    for i, (a, b) in enumerate([("Status", "LIVE"), ("Alpha", "12"), ("Beta", "34")]):
        page.insert_text((xs[0] + 6, y0 + i * rh + 16), a, fontname="helv", fontsize=10)
        page.insert_text((xs[1] + 18, y0 + i * rh + 16), b, fontname="helv", fontsize=9 if i == 0 else 10, color=(1, 1, 1) if i == 0 else (0, 0, 0))
    page.insert_text((40, 420), "Text below everything.", fontname="helv", fontsize=11)
    pdf = tmp / "floating.pdf"
    doc.save(pdf)
    extract_document(pdf, tmp / "extraction", "f" * 32)
    rep = build_docx(tmp / "extraction", tmp / "out.docx")
    return tmp, rep


def test_docx_floating_objects_written(floating):
    tmp, rep = floating
    c = rep.counts
    assert c.get("pictures") == 1 and c.get("text-boxes") == 1 and c.get("media-parts") == 1
    assert c.get("shapes", 0) >= 3  # bar, card, pill (table rules and the header fill are the table's)
    assert c.get("cell-fills-moved-behind-objects") == 1
    assert not [l.message for l in rep.limitations if l.category in ("not-written", "fallback-picture")]
    with zipfile.ZipFile(tmp / "out.docx") as z:
        doc = etree.fromstring(z.read("word/document.xml"))
        ct = z.read("[Content_Types].xml").decode()
    assert 'Extension="png"' in ct
    body = doc.find(f"{{{W}}}body")
    # the pill's cell has no w:shd any more: its fill is a shape just below the pill
    shd = [s.get(f"{{{W}}}fill") for s in body.iter(f"{{{W}}}shd")]
    assert "E6E6E6" not in shd, shd
    heights = sorted(int(a.get("relativeHeight")) for a in body.iter(f"{{{WP}}}anchor"))
    assert len(heights) == len(set(heights)), "paint order must be unambiguous"


def _word_page(pdf):
    return pymupdf.open(pdf)[0]


def _filled(page, rgb, tol=0.03):
    return [d["rect"] for d in page.get_drawings() if d.get("fill") and all(abs(a - b) <= tol for a, b in zip(d["fill"], rgb))]


def test_word_renders_floating_objects_in_place(floating):
    from app.docx.measure import text_placement
    from app.docx.render import docx_to_pdf, word_available

    if not word_available():
        pytest.skip("Microsoft Word not installed")
    tmp, _ = floating
    assert docx_to_pdf(tmp / "out.docx", tmp / "word.pdf") == [1]
    data = __import__("json").loads((tmp / "extraction" / "extraction.json").read_text(encoding="utf-8"))
    placed = text_placement(data, tmp / "word.pdf")
    assert placed["text_spans_found"] == placed["text_spans_checked"], placed
    assert placed["text_within_1pt_pct"] == 100.0, placed
    page = _word_page(tmp / "word.pdf")

    def near(r, box, tol=1.0):
        return all(abs(a - b) <= tol for a, b in zip(tuple(r), box))

    assert any(near(r, (0, 0, 595, 60)) for r in _filled(page, (0.12, 0.23, 0.37))), "header bar"
    assert any(near(r, (40, 150, 300, 220), 1.5) for r in _filled(page, (1, 0.97, 0.9))), "card"
    assert any(near(r, (250, 305, 300, 319)) for r in _filled(page, (0.76, 0.39, 0.17))), "pill"
    # (Word's PDF export also draws rotated text boxes as images: look for the photo by its box)
    imgs = page.get_image_info()
    assert any(near(i["bbox"], (350, 150, 450, 250)) and i["width"] == 200 for i in imgs), imgs
    side = [l for b in page.get_text("rawdict")["blocks"] for l in b.get("lines", []) if abs(l["dir"][1]) > 0.5]
    assert len(side) == 1
    o = side[0]["spans"][0]["chars"][0]["origin"]
    assert abs(o[0] - 560) <= 1 and abs(o[1] - 520) <= 1, o


def test_word_objects_move_with_their_paragraph(floating):
    """Editability: type more words into the paragraph above the card in Word, so
    it wraps onto more lines; the card, the photo and the text below move down
    together (anchored to paragraphs, not the page)."""
    from app.docx.render import docx_to_pdf, word_available

    if not word_available():
        pytest.skip("Microsoft Word not installed")
    tmp, _ = floating
    docx_to_pdf(tmp / "out.docx", tmp / "plain.pdf")
    docx_to_pdf(
        tmp / "out.docx",
        tmp / "added.pdf",
        edit="$r = $doc.Content; [void]$r.Find.Execute('two of the introduction.'); $r.InsertAfter(' ' + ('More words typed here. ' * 6))",
    )

    def where(pdf):
        page = _word_page(pdf)
        card = [r for r in _filled(page, (1, 0.97, 0.9)) if r.width > 200]
        assert card, "card missing"
        photo = [i["bbox"] for i in page.get_image_info() if i["width"] == 200]
        return card[0].y0, photo[0][1], page.search_for("Callout text")[0].y0

    a, b = where(tmp / "plain.pdf"), where(tmp / "added.pdf")
    dy = b[2] - a[2]
    assert 10 <= dy <= 100, (a, b)  # the paragraph wraps at the PDF line width (about 200 pt): several lines
    assert abs((b[0] - a[0]) - dy) <= 0.5 and abs((b[1] - a[1]) - dy) <= 0.5, (a, b)


def test_docx_fallback_picture_holds_only_missing_content(tmp_path):
    """A gradient (shading) has no native form: it becomes a transparent picture
    of its area, found by comparing the written content with the raw-store page.
    The green rectangle beside it is written as a shape, and is not repeated in
    any picture."""
    from PIL import Image

    from app.docx.engine import build_docx
    from app.extraction.engine import extract_document

    pdf = pikepdf.new()
    shading = pikepdf.Dictionary(
        ShadingType=2,
        ColorSpace=pikepdf.Name.DeviceRGB,
        Coords=[300, 0, 500, 0],
        Function=pikepdf.Dictionary(FunctionType=2, Domain=[0, 1], C0=[0.9, 0.2, 0.1], C1=[0.1, 0.2, 0.9], N=1),
        Extend=[True, True],
    )
    font = pikepdf.Dictionary(Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=pikepdf.Name.Helvetica)
    content = b"0.2 0.6 0.3 rg 50 692 200 100 re f q 300 692 200 100 re W n /Sh0 sh Q BT /F1 12 Tf 50 600 Td (Gradient test) Tj ET"
    page = pikepdf.Dictionary(
        Type=pikepdf.Name.Page,
        MediaBox=[0, 0, 595, 842],
        Resources=pikepdf.Dictionary(Shading=pikepdf.Dictionary(Sh0=shading), Font=pikepdf.Dictionary(F1=font)),
        Contents=pdf.make_stream(content),
    )
    pdf.pages.append(pikepdf.Page(page))
    pdf.save(tmp_path / "gradient.pdf")
    extract_document(tmp_path / "gradient.pdf", tmp_path / "extraction", "g" * 32)
    rep = build_docx(tmp_path / "extraction", tmp_path / "out.docx")
    assert rep.counts.get("shapes") == 1 and rep.counts.get("shading-not-native") == 1
    assert rep.counts.get("fallback-pictures") == 1
    assert any("transparent picture" in l.message for l in rep.limitations)
    assert any(u.startswith("raw/store") for u in rep.inputs_used)
    with zipfile.ZipFile(tmp_path / "out.docx") as z:
        doc = etree.fromstring(z.read("word/document.xml"))
        area = [n for n in z.namelist() if n.startswith("word/media/area-")]
        assert len(area) == 1
        im = Image.open(io.BytesIO(z.read(area[0])))
    assert im.mode == "RGBA"
    pics = [a for a in doc.iter(f"{{{WP}}}anchor") if a.find(f"{{{WP}}}docPr").get("name").startswith("Picture")]
    assert len(pics) == 1
    cx = int(pics[0].find(f"{{{WP}}}extent").get("cx")) / 12700
    cy = int(pics[0].find(f"{{{WP}}}extent").get("cy")) / 12700
    assert abs(cx - 200) <= 2 and abs(cy - 100) <= 2, (cx, cy)  # the gradient's area, not the green box's


# ------------------------------------------------------ M4: headers, footers, lists


NUMBERED = ["First numbered step.", "Second numbered step.", "Third numbered step."]


@pytest.fixture(scope="module")
def running(tmp_path_factory):
    """Three pages with a running header (text + rule), a 'Page N of 3' footer,
    a bulleted list (one item wraps under its text), a numbered list 1-3 that
    continues 4-5 on page 2, a separate list 8-9 at another indent, and lines
    that only look like list items. On page 3 the header touches the body."""
    from app.docx.engine import build_docx
    from app.extraction.engine import extract_document

    tmp = tmp_path_factory.mktemp("running")
    doc = pymupdf.open()
    for n in range(1, 4):
        page = doc.new_page(width=595, height=842)
        page.insert_text((40, 40), "ACME Survey Report", fontname="helv", fontsize=9)
        page.draw_line((40, 47), (555, 47), color=(0.2, 0.4, 0.7), width=1)
        page.insert_text((40, 810), "Confidential", fontname="helv", fontsize=8)
        page.insert_text((500, 810), f"Page {n} of 3", fontname="helv", fontsize=8)
        if n == 1:
            page.insert_text((40, 100), "Introduction to the survey and its findings.", fontname="helv", fontsize=10)
            page.insert_text((50, 130), "\u2022 First bullet item.", fontname="helv", fontsize=10)
            page.insert_text((50, 144), "\u2022 Second bullet item that is long enough to wrap onto", fontname="helv", fontsize=10)
            text_x = 50 + pymupdf.get_text_length("\u2022 ", "helv", 10)
            page.insert_text((text_x, 158), "a second line under its text.", fontname="helv", fontsize=10)
            page.insert_text((50, 172), "\u2022 Third bullet item.", fontname="helv", fontsize=10)
            for i, t in enumerate(NUMBERED):
                page.insert_text((50, 210 + 16 * i), f"{i + 1}. {t}", fontname="helv", fontsize=10)
            page.insert_text((40, 280), "R. Okafor signed the report.", fontname="helv", fontsize=10)
            page.insert_text((40, 300), "(a) Year-to-date figures only.", fontname="helv", fontsize=10)
        elif n == 2:
            page.insert_text((40, 100), "Continued from the previous page.", fontname="helv", fontsize=10)
            for i, t in enumerate(["Fourth numbered step.", "Fifth numbered step."]):
                page.insert_text((50, 130 + 16 * i), f"{i + 4}. {t}", fontname="helv", fontsize=10)
            page.insert_text((40, 190), "A separate list:", fontname="helv", fontsize=10)
            for i, t in enumerate(["Eighth rule of the club.", "Ninth rule of the club."]):
                page.insert_text((80, 210 + 16 * i), f"{i + 8}. {t}", fontname="helv", fontsize=10)
        else:
            page.insert_text((40, 51), "Body text right under the header line.", fontname="helv", fontsize=9)
            page.insert_text((40, 100), "Last page body.", fontname="helv", fontsize=10)
    pdf = tmp / "running.pdf"
    doc.save(pdf)
    extract_document(pdf, tmp / "extraction", "e" * 32)
    rep = build_docx(tmp / "extraction", tmp / "out.docx")
    return tmp, rep


def _paras(root):
    for p in root.iter(f"{{{W}}}p"):
        text = "".join(t.text or "" for t in p.iter(f"{{{W}}}t"))
        num = p.find(f"{{{W}}}pPr/{{{W}}}numPr/{{{W}}}numId")
        yield text, (num.get(f"{{{W}}}val") if num is not None else None)


def test_docx_headers_footers_and_lists(running):
    tmp, rep = running
    c = rep.counts
    assert c["header-pages"] == 2 and c["header-kept-in-body"] == 1, c  # page 3: no gap to the body
    assert c["footer-pages"] == 3 and c["footer-parts"] == 1, c  # pages differ only in the page number
    assert c["header-parts"] == 2, c  # pages 1-2 share one; page 3 gets an empty one (no inheritance)
    assert c["header-objects"] == 2, c  # the rule under the header, on pages 1-2
    assert any("header" in l.message and "1 page(s)" in l.message and "gap" in l.message for l in rep.limitations)
    z = zipfile.ZipFile(tmp / "out.docx")
    ct = z.read("[Content_Types].xml").decode()
    for part in ("/word/header1.xml", "/word/header2.xml", "/word/footer1.xml", "/word/numbering.xml"):
        assert part in ct, part
    rels = z.read("word/_rels/document.xml.rels").decode()
    assert "relationships/header" in rels and "relationships/footer" in rels and "relationships/numbering" in rels
    doc = etree.fromstring(z.read("word/document.xml"))
    for sp in doc.iter(f"{{{W}}}sectPr"):
        _check_order(sp, SECT_ORDER)
        assert sp.find(f"{{{W}}}headerReference") is not None and sp.find(f"{{{W}}}footerReference") is not None
    for p in doc.iter(f"{{{W}}}pPr"):
        _check_order(p, PPR_ORDER)
    # footer: page number fields; header: the text, the rule as a shape
    ftr = etree.fromstring(z.read("word/footer1.xml"))
    instr = [t.text.strip() for t in ftr.iter(f"{{{W}}}instrText")]
    assert instr == ["PAGE", "NUMPAGES"], instr
    hdr = [etree.fromstring(z.read(f"word/header{i}.xml")) for i in (1, 2)]
    texts = ["".join(t.text or "" for t in h.iter(f"{{{W}}}t")) for h in hdr]
    assert "ACME Survey Report" in texts and "" in texts, texts
    assert any(len(list(h.iter(f"{{{WPS}}}wsp"))) == 1 for h in hdr)
    body = "".join(t.text or "" for t in doc.iter(f"{{{W}}}t"))
    assert body.count("ACME Survey Report") == 1 and "Confidential" not in body  # only page 3's stays in the body
    # lists
    paras = dict(_paras(doc))
    nums = {t: paras[t] for t in [*NUMBERED, "Fourth numbered step.", "Fifth numbered step."]}
    assert len(set(nums.values())) == 1 and None not in nums.values(), nums  # one list across the page break
    eight, nine = paras["Eighth rule of the club."], paras["Ninth rule of the club."]
    assert eight == nine and eight not in nums.values()
    bullets = [n for t, n in paras.items() if "bullet item" in t]
    assert len(bullets) == 3 and len(set(bullets)) == 1 and None not in bullets
    assert any("a second line under its text." in t for t, n in paras.items() if n == bullets[0])  # wrapped item stays one paragraph
    for t in ("R. Okafor signed the report.", "(a) Year-to-date figures only."):
        assert paras.get(t, "missing") is None, (t, paras.get(t, "missing"))  # literal text, not a list
    num = etree.fromstring(z.read("word/numbering.xml"))
    lvl_order = ["start", "numFmt", "suff", "lvlText", "lvlJc", "pPr", "rPr"]
    absn = {a.get(f"{{{W}}}abstractNumId"): a for a in num.iter(f"{{{W}}}abstractNum")}
    for a in absn.values():
        _check_order(a.find(f"{{{W}}}lvl"), lvl_order)
    names = [_local(c) for c in num]
    assert names == sorted(names), names  # all abstractNums before the nums

    def lvl(num_id, tag):
        a = absn[num.find(f"{{{W}}}num[@{{{W}}}numId='{num_id}']/{{{W}}}abstractNumId").get(f"{{{W}}}val")]
        return a.find(f"{{{W}}}lvl/{{{W}}}{tag}").get(f"{{{W}}}val")

    assert lvl(nums[NUMBERED[0]], "start") == "1" and lvl(eight, "start") == "8"
    assert lvl(nums[NUMBERED[0]], "lvlText") == "%1." and lvl(bullets[0], "numFmt") == "bullet"


def test_word_renders_running_text_and_lists_in_place(running):
    from app.docx.measure import text_placement
    from app.docx.render import docx_to_pdf, word_available

    if not word_available():
        pytest.skip("Microsoft Word not installed")
    tmp, _ = running
    assert docx_to_pdf(tmp / "out.docx", tmp / "word.pdf") == [1, 2, 3]
    data = __import__("json").loads((tmp / "extraction" / "extraction.json").read_text(encoding="utf-8"))
    placed = text_placement(data, tmp / "word.pdf")
    assert placed["text_spans_found"] == placed["text_spans_checked"], placed
    assert placed["text_within_1pt_pct"] == 100.0, placed
    doc = pymupdf.open(tmp / "word.pdf")
    for i, page in enumerate(doc):
        assert page.search_for(f"Page {i + 1} of 3"), i


def test_word_list_item_inserted_renumbers(running):
    """Editability: add an item after 'Second numbered step.' (Enter at its end,
    as a user does): the new item is numbered 3, and the items after it,
    including those on the next page, move up by one."""
    from app.docx.render import docx_to_pdf, word_available

    if not word_available():
        pytest.skip("Microsoft Word not installed")
    tmp, _ = running
    docx_to_pdf(
        tmp / "out.docx",
        tmp / "added.pdf",
        edit="$r = $doc.Content; [void]$r.Find.Execute('Second numbered step.'); $r.InsertParagraphAfter(); $r.Paragraphs.Item(1).Next().Range.InsertBefore('Inserted step.')",
    )
    doc = pymupdf.open(tmp / "added.pdf")
    text = " ".join(" ".join(p.get_text().split()) for p in doc)
    for n, t in [(3, "Inserted step."), (4, "Third numbered step."), (5, "Fourth numbered step."), (6, "Fifth numbered step."), (8, "Eighth rule")]:
        assert f"{n}. {t}" in text, (n, t, text)


def test_word_overflow_repeats_header_and_footer(running):
    """A section that overflows onto a new Word page carries its header, its
    footer and an updated page number with it."""
    from app.docx.render import docx_to_pdf, word_available

    if not word_available():
        pytest.skip("Microsoft Word not installed")
    tmp, _ = running
    docx_to_pdf(
        tmp / "out.docx",
        tmp / "long.pdf",
        edit="$r = $doc.Content; [void]$r.Find.Execute('Introduction to the survey'); $r.InsertAfter(' ' + ('Many more words typed into the introduction. ' * 400))",
    )
    doc = pymupdf.open(tmp / "long.pdf")
    assert doc.page_count >= 4
    for i, page in enumerate(doc):
        assert page.search_for(f"Page {i + 1} of {doc.page_count}"), (i, doc.page_count)
    assert page_has_header(doc[1]), "the overflow page repeats page 1's header"


def page_has_header(page) -> bool:
    hit = page.search_for("ACME Survey Report")
    return bool(hit) and hit[0].y1 < 60


# ---------------------------------------------------------------- M5: converted fonts

CFF_TEXT = ["Converted CFF text: the quick brown fox", "jumps over the lazy dog, 0123456789."]
T3_TEXT = ["Type3 glyphs drawn as paths: quick brown", "foxes jump over lazy dogs again."]
NESTED_TEXT = "Nested"
T3_UPM = 2048


def _glyph_source():
    path = Path("C:/Windows/Fonts/arial.ttf")
    if not path.exists():
        pytest.skip("C:/Windows/Fonts/arial.ttf not available")
    return TTFont(path)


def _cff_program(src, chars: str) -> tuple[bytes, dict[int, float]]:
    """A name-keyed CFF (as FontFile3 /Type1C holds it) with the glyphs of chars;
    returns the program and code -> width (1000 units)."""
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.t2CharStringPen import T2CharStringPen

    cmap, gs, hmtx = src.getBestCmap(), src.getGlyphSet(), src["hmtx"]
    names = [".notdef"] + sorted({cmap[ord(c)] for c in chars})
    strings = {}
    for n in names:
        pen = T2CharStringPen(hmtx[n][0], None)
        if n != ".notdef":
            gs[n].draw(pen)
        strings[n] = pen.getCharString()
    fb = FontBuilder(2048, isTTF=False)
    fb.setupGlyphOrder(names)
    fb.setupCharacterMap({ord(c): cmap[ord(c)] for c in chars})
    fb.setupCFF("M5TestSans", {"FullName": "M5 Test Sans"}, strings, {})
    fb.setupHorizontalMetrics({n: (hmtx[n][0], 0) for n in names})
    fb.setupHorizontalHeader(ascent=1854, descent=-434)
    fb.setupNameTable({"familyName": "M5 Test Sans", "styleName": "Regular"})
    fb.setupOS2()
    fb.setupPost()
    widths = {ord(c): hmtx[cmap[ord(c)]][0] * 1000 / 2048 for c in chars}
    return fb.font["CFF "].compile(fb.font), widths


def _type3_procs(src, chars: str, nested: bool) -> tuple[dict[int, bytes], dict[int, float]]:
    """code -> glyph procedure, Chrome style: y-down glyph space (FontMatrix flips it), d1, filled paths."""
    from fontTools.pens.basePen import BasePen

    class PathPen(BasePen):
        def __init__(self):
            super().__init__(None)
            self.ops = []

        def _moveTo(self, p):
            self.ops.append(f"{p[0]:g} {-p[1]:g} m")

        def _lineTo(self, p):
            self.ops.append(f"{p[0]:g} {-p[1]:g} l")

        def _curveToOne(self, a, b, c):
            self.ops.append(" ".join(f"{q[0]:g} {-q[1]:g}" for q in (a, b, c)) + " c")

        def _closePath(self):
            self.ops.append("h")

    cmap, gs, hmtx = src.getBestCmap(), src.getGlyphSet(), src["hmtx"]
    procs, widths = {}, {}
    for c in set(chars):
        n = cmap[ord(c)]
        adv = hmtx[n][0]
        pen = PathPen()
        gs[n].draw(pen)
        body = pen.ops + (["f"] if pen.ops else [])
        if nested:  # a transform inside the procedure: not converted
            body = ["q", "1 0 0 1 0 0 cm", *body, "Q"]
        procs[ord(c)] = (f"{adv} 0 0 -1854 {adv} 434 d1\n" + "\n".join(body)).encode()
        widths[ord(c)] = adv
    return procs, widths


def _type3_font(pdf, procs: dict[int, bytes], widths: dict[int, float], family: str):
    codes = sorted(procs)
    diffs = []
    for c in codes:
        diffs += [c, pikepdf.Name(f"/g{c}")]
    tounicode = "\n".join(f"<{c:02X}> <{c:04X}>" for c in codes)
    cmap = (
        "/CIDInit /ProcSet findresource begin 12 dict begin begincmap /CMapName /M5 def\n"
        "1 begincodespacerange <00> <FF> endcodespacerange\n"
        f"{len(codes)} beginbfchar\n{tounicode}\nendbfchar\nendcmap CMapName currentdict /CMap defineresource pop end end"
    )
    s = 1 / T3_UPM
    return pdf.make_indirect(pikepdf.Dictionary(
        Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type3,
        FontMatrix=[s, 0, 0, -s, 0, 0], FontBBox=[0, -1854, T3_UPM, 434],
        CharProcs=pikepdf.Dictionary({f"/g{c}": pdf.make_stream(procs[c]) for c in codes}),
        Encoding=pikepdf.Dictionary(Type=pikepdf.Name.Encoding, Differences=diffs),
        FirstChar=codes[0], LastChar=codes[-1],
        Widths=[widths.get(c, 0) for c in range(codes[0], codes[-1] + 1)],
        ToUnicode=pdf.make_stream(cmap.encode()),
        FontDescriptor=pdf.make_indirect(pikepdf.Dictionary(
            Type=pikepdf.Name.FontDescriptor, FontName=pikepdf.Name("/" + family.replace(" ", "")),
            FontFamily=pikepdf.String(family), FontWeight=400, Flags=32, ItalicAngle=0,
            FontBBox=[0, -434, 2048, 1854], Ascent=905, Descent=-212, CapHeight=716, StemV=80,
        )),
        Resources=pikepdf.Dictionary(),
    ))


@pytest.fixture(scope="module")
def converted(tmp_path_factory):
    """One page with text in a CFF font (FontFile3 /Type1C), a Type3 font whose
    glyphs are filled paths, and a Type3 font whose procedures nest a transform
    (not convertible). Families that are not installed, so they must be converted."""
    from app.docx.engine import build_docx
    from app.extraction.engine import extract_document

    src = _glyph_source()
    tmp = tmp_path_factory.mktemp("conv")
    pdf = pikepdf.new()
    cff, cff_w = _cff_program(src, "".join(CFF_TEXT))
    lo, hi = min(cff_w), max(cff_w)
    f_cff = pdf.make_indirect(pikepdf.Dictionary(
        Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=pikepdf.Name("/ABCDEF+M5TestSans"),
        FirstChar=lo, LastChar=hi, Widths=[cff_w.get(c, 0) for c in range(lo, hi + 1)],
        Encoding=pikepdf.Name.WinAnsiEncoding,
        FontDescriptor=pdf.make_indirect(pikepdf.Dictionary(
            Type=pikepdf.Name.FontDescriptor, FontName=pikepdf.Name("/ABCDEF+M5TestSans"),
            FontFamily=pikepdf.String("M5 Test Sans"), FontWeight=400, Flags=32, ItalicAngle=0,
            FontBBox=[-665, -325, 2000, 1006], Ascent=905, Descent=-212, CapHeight=716, StemV=80,
            FontFile3=pdf.make_stream(cff, Subtype=pikepdf.Name("/Type1C")),
        )),
    ))
    f_t3 = _type3_font(pdf, *_type3_procs(src, "".join(T3_TEXT), False), "M5 Test Glyphs")
    f_st = _type3_font(pdf, *_type3_procs(src, NESTED_TEXT, True), "M5 Nested Glyphs")
    lines = [("/C", 12, 72, 720, t) for t in CFF_TEXT[:1]] + [("/C", 12, 72, 704, CFF_TEXT[1])]
    lines += [("/G", 14, 72, 640, T3_TEXT[0]), ("/G", 14, 72, 622, T3_TEXT[1]), ("/S", 12, 72, 560, NESTED_TEXT)]
    content = "".join(f"BT {f} {s} Tf {x} {y} Td ({t}) Tj ET\n" for f, s, x, y, t in lines)
    page = pikepdf.Page(pikepdf.Dictionary(
        Type=pikepdf.Name.Page, MediaBox=[0, 0, 595, 842],
        Resources=pikepdf.Dictionary(Font=pikepdf.Dictionary(C=f_cff, G=f_t3, S=f_st)),
        Contents=pdf.make_stream(content.encode()),
    ))
    pdf.pages.append(page)
    pdf.save(tmp / "conv.pdf")
    extract_document(tmp / "conv.pdf", tmp / "extraction", "e" * 32)
    rep = build_docx(tmp / "extraction", tmp / "out.docx")
    return tmp, rep


def _embedded_programs(path) -> dict[str, TTFont]:
    out = {}
    with zipfile.ZipFile(path) as z:
        table = etree.fromstring(z.read("word/fontTable.xml"))
        rels = {r.get("Id"): r.get("Target") for r in etree.fromstring(z.read("word/_rels/fontTable.xml.rels"))}
        for font in table:
            for emb in font:
                if _local(emb).startswith("embed"):
                    data = bytearray(z.read("word/" + rels[emb.get(f"{{{R}}}id")]))
                    kb = bytes.fromhex(emb.get(f"{{{W}}}fontKey").strip("{}").replace("-", ""))[::-1]
                    for i in range(32):
                        data[i] ^= kb[i % 16]
                    out[font.get(f"{{{W}}}name")] = TTFont(io.BytesIO(bytes(data)))
    return out


def test_docx_converts_cff_and_type3_fonts(converted):
    from app.docx.fonts import CONVERTED_CFF, CONVERTED_TYPE3

    tmp, rep = converted
    by_family = {f.family: f for f in rep.fonts}
    cff, t3 = by_family["M5 Test Sans (PDF)"], by_family["M5 Test Glyphs (PDF)"]
    assert cff.strategy == "embedded" and CONVERTED_CFF in cff.notes
    assert t3.strategy == "embedded" and CONVERTED_TYPE3 in t3.notes
    # a procedure with other operators is not converted: substituted, the report says why, the text stays
    nested = [f for f in rep.fonts if any("'q'" in n for n in f.notes)]
    assert len(nested) == 1 and nested[0].strategy == "substitute"
    assert NESTED_TEXT in zipfile.ZipFile(tmp / "out.docx").read("word/document.xml").decode("utf-8")
    assert "raw/store/ (Type3 glyph procedures)" in rep.inputs_used

    src = _glyph_source()
    progs = _embedded_programs(tmp / "out.docx")
    for family, text in (("M5 Test Sans (PDF)", "".join(CFF_TEXT)), ("M5 Test Glyphs (PDF)", "".join(T3_TEXT))):
        t = progs[family]
        assert "glyf" in t and t["OS/2"].ulCodePageRange1 and t["OS/2"].fsType == 8
        cmap = t.getBestCmap()
        scmap = src.getBestCmap()
        upm, supm = t["head"].unitsPerEm, src["head"].unitsPerEm
        for ch in set(text):
            assert ord(ch) in cmap, (family, ch)
            # advance as the PDF drew it; outline the same as the source glyph within the curve tolerance
            assert abs(t["hmtx"][cmap[ord(ch)]][0] / upm - src["hmtx"][scmap[ord(ch)]][0] / supm) < 2 / supm, (family, ch)
            g, sg = t["glyf"][cmap[ord(ch)]], src["glyf"][scmap[ord(ch)]]
            if sg.numberOfContours:
                g.recalcBounds(t["glyf"])
                assert abs(g.xMax / upm - sg.xMax / supm) < 3 / supm and abs(g.yMax / upm - sg.yMax / supm) < 3 / supm, (family, ch)


def test_converted_family_names_fit_windows_face_names():
    from app.docx.fonts import FACE_NAME_MAX, converted_family

    assert converted_family("Noto Sans") == "Noto Sans (PDF)"
    long = converted_family("ITC Franklin Gothic Std Book")
    assert len(long) <= FACE_NAME_MAX and long.endswith(" (PDF)")
    assert len(converted_family("ITC Franklin Gothic Std Book", 2)) <= FACE_NAME_MAX


def test_word_renders_converted_fonts_in_place(converted):
    """Word draws the converted faces from the package (not a substitute), with the PDF's advances."""
    from app.docx.measure import text_placement
    from app.docx.render import docx_to_pdf, word_available

    if not word_available():
        pytest.skip("Microsoft Word not installed")
    tmp, _ = converted
    docx_to_pdf(tmp / "out.docx", tmp / "word.pdf")
    doc = pymupdf.open(tmp / "word.pdf")
    by_text = {}
    for b in doc[0].get_text("dict")["blocks"]:
        for ln in b.get("lines", []):
            for s in ln["spans"]:
                if s["text"].strip():
                    by_text[s["text"].strip()[:12]] = s["font"]
    for text in CFF_TEXT + T3_TEXT:
        assert "WRD_EMBED" in by_text[text[:12]], (text, by_text)
    data = __import__("json").loads((tmp / "extraction" / "extraction.json").read_text(encoding="utf-8"))
    placed = text_placement(data, tmp / "word.pdf")
    assert placed["text_within_1pt_pct"] == 100.0, placed


# ---------------------------------------------------------------- template mapping (API fields)

TEMPLATE_MAPPING = {
    "fields": [
        {"key": "title", "label": "Report title", "element_ids": ["p1-t1"]},
        {"key": "body", "element_ids": ["p1-t3"]},
        {"key": "regions", "type": "table_row", "columns": [
            {"key": "region", "element_ids": ["p1-t12"]}, {"key": "q1", "element_ids": ["p1-t13"]},
            {"key": "q2", "element_ids": ["p1-t14"]}, {"key": "q3", "element_ids": ["p1-t15"]},
        ]},
    ]
}
SDTPR_ORDER = ["rPr", "alias", "tag", "id", "lock", "placeholder", "temporary", "showingPlcHdr", "dataBinding", "label", "tabIndex"]


def test_template_mapping_api(client, sample_pdf):  # noqa: F811
    """Mapping round trip: validation, content controls in the .docx, the API JSON,
    and the mapping surviving a re-extraction."""
    r = client.post("/api/pdf/upload", files={"file": ("test.pdf", sample_pdf.read_bytes(), "application/pdf")})
    doc = r.json()["document_id"]
    assert client.post(f"/api/pdf/{doc}/extract").status_code == 200
    assert client.get(f"/api/pdf/{doc}/mapping").json()["fields"] == []

    bad = {"fields": [{"key": "a", "element_ids": ["p1-t1"]}, {"key": "b", "element_ids": ["p1-t1"]}, {"key": "c", "element_ids": ["p1-p1"]}]}
    r = client.put(f"/api/pdf/{doc}/mapping", json=bad)
    assert r.status_code == 422 and "both 'a' and 'b'" in r.text, r.text
    assert client.put(f"/api/pdf/{doc}/mapping", json={"fields": [{"key": "Bad Key", "element_ids": ["p1-t1"]}]}).status_code == 422

    r = client.put(f"/api/pdf/{doc}/mapping", json=TEMPLATE_MAPPING)
    assert r.status_code == 200, r.text
    api = client.get(f"/api/pdf/{doc}/mapping/api-json").json()
    assert api["template_current"] is False  # not built with it yet
    assert api["example_payload"] == {
        "title": "Quarterly Report — Test Document",
        "body": api["example_payload"]["body"],
        "regions": [{"region": "North", "q1": "1,204", "q2": "1,388", "q3": "1,502"}],
    }
    assert api["example_payload"]["body"].startswith("Serif body text")
    assert api["json_schema"]["properties"]["regions"]["items"]["required"] == ["region", "q1", "q2", "q3"]

    rep = client.post(f"/api/pdf/{doc}/docx").json()
    assert rep["template_controls"] == {"body": 1, "regions": 1, "regions.q1": 1, "regions.q2": 1, "regions.q3": 1, "regions.region": 1, "title": 1}
    api = client.get(f"/api/pdf/{doc}/mapping/api-json").json()
    assert api["template_current"] is True and [f["controls"] for f in api["fields"]] == [1, 1, 1]
    assert client.get(f"/api/pdf/{doc}/mapping/api-json?download=true").headers["content-disposition"].startswith("attachment")

    body = etree.fromstring(zipfile.ZipFile(io.BytesIO(client.get(f"/api/pdf/{doc}/docx/download").content)).read("word/document.xml"))
    sdts = body.iter(f"{{{W}}}sdt")
    by_tag = {}
    for s in sdts:
        pr = s.find(f"{{{W}}}sdtPr")
        _check_order(pr, SDTPR_ORDER)
        by_tag[pr.find(f"{{{W}}}tag").get(f"{{{W}}}val")] = s
    row = by_tag["regions"].find(f"{{{W}}}sdtContent")
    assert [_local(c) for c in row] == ["tr"] and _local(by_tag["regions"].getparent()) == "tbl"
    text = lambda el: "".join(t.text or "" for t in el.iter(f"{{{W}}}t"))  # noqa: E731
    assert text(by_tag["title"]) == "Quarterly Report — Test Document"
    assert text(by_tag["regions.q1"]) == "1,204"
    assert len({s.find(f"{{{W}}}sdtPr/{{{W}}}id").get(f"{{{W}}}val") for s in by_tag.values()}) == len(by_tag)

    # re-extracting keeps the mapping (it is user input, outside extraction/)
    assert client.post(f"/api/pdf/{doc}/extract").status_code == 200
    assert [f["key"] for f in client.get(f"/api/pdf/{doc}/mapping").json()["fields"]] == ["title", "body", "regions"]


def test_word_template_controls_fill_and_reflow(tmp_path, sample_pdf):  # noqa: F811
    """Word finds the controls by tag; the template looks like the PDF (every span
    in place), and a long value put into a control rewraps and moves the text below."""
    from app.docx.engine import build_docx
    from app.docx.measure import text_placement
    from app.docx.render import docx_to_pdf, word_available
    from app.extraction.engine import extract_document
    from app.schemas import Mapping

    if not word_available():
        pytest.skip("Microsoft Word not installed")
    extract_document(sample_pdf, tmp_path / "extraction", "b" * 32)
    build_docx(tmp_path / "extraction", tmp_path / "t.docx", mapping=Mapping.model_validate(TEMPLATE_MAPPING))
    docx_to_pdf(tmp_path / "t.docx", tmp_path / "plain.pdf")
    data = __import__("json").loads((tmp_path / "extraction" / "extraction.json").read_text(encoding="utf-8"))
    assert text_placement(data, tmp_path / "plain.pdf")["text_within_1pt_pct"] == 100.0
    value = "Filled from the API: " + "a much longer value than the PDF had, " * 6
    docx_to_pdf(
        tmp_path / "t.docx",
        tmp_path / "filled.pdf",
        edit=(
            "foreach ($t in @('title', 'body', 'regions', 'regions.q1')) { if ($doc.SelectContentControlsByTag($t).Count -ne 1) { throw \"tag $t\" } }; "
            f"$doc.SelectContentControlsByTag('body').Item(1).Range.Text = '{value}'"
        ),
    )

    def below(pdf):
        page = pymupdf.open(pdf)[0]
        return page.search_for("Italic red Arial")[0].y0, page

    y0, _ = below(tmp_path / "plain.pdf")
    y1, page = below(tmp_path / "filled.pdf")
    assert page.search_for("Filled from the API")
    assert y1 - y0 > 10, (y0, y1)  # the value wrapped onto more lines and pushed the next paragraph down


BOUND_MAPPING = {
    "source": "test_document",
    "fields": [
        {"key": "title", "element_ids": ["p1-t1"], "path": "report.title"},
        {"key": "subtitle", "element_ids": ["p1-t2"], "path": "report.not_there"},
        {"key": "body", "element_ids": ["p1-t3"], "path": "report.body"},
        {"key": "regions", "type": "table_row", "path": "regions", "columns": [
            {"key": "region", "element_ids": ["p1-t12"], "path": "name"},
            {"key": "q1", "element_ids": ["p1-t13"], "path": "q1", "format": "number"},
            {"key": "q2", "element_ids": ["p1-t14"], "path": "q2", "format": "number"},
            {"key": "q3", "element_ids": ["p1-t15"], "path": "q3", "format": "number"},
        ], "drop_element_ids": [f"p1-t{i}" for i in range(16, 28)]},
    ],
}


def test_fill_template_with_mock_data(client, sample_pdf, monkeypatch):  # noqa: F811
    """Mock API data fills the tagged template: one row per item (the PDF's other
    sample rows removed), formatted numbers, the PDF's text kept where the data has
    no value, controls kept so the result stays a template; Word lays it out."""
    from app.docx.render import word_available

    assert "test_document" in [s["id"] for s in client.get("/api/mock/sources").json()["sources"]]
    r = client.post("/api/pdf/upload", files={"file": ("test.pdf", sample_pdf.read_bytes(), "application/pdf")})
    doc = r.json()["document_id"]
    assert client.post(f"/api/pdf/{doc}/extract").status_code == 200
    assert client.put(f"/api/pdf/{doc}/mapping", json={**BOUND_MAPPING, "source": "nope"}).status_code == 422
    assert client.put(f"/api/pdf/{doc}/mapping", json=BOUND_MAPPING).status_code == 200
    api = client.get(f"/api/pdf/{doc}/mapping/api-json").json()
    assert [f["path"] for f in api["fields"]] == ["report.title", "report.not_there", "report.body", "regions"]

    rep = client.post(f"/api/pdf/{doc}/docx/fill").json()  # builds the template first, data from the mapping's source
    assert rep["source"] == "test_document" and rep["rows_written"] == 5 and rep["rows_removed"] == 3
    status = {f["tag"]: f["status"] for f in rep["fields"]}
    assert status["subtitle"] == "missing" and status["title"] == "filled" and status["regions"] == "rows"
    assert client.get(f"/api/pdf/{doc}/docx/fill/report").json()["rows_written"] == 5

    body = etree.fromstring(zipfile.ZipFile(io.BytesIO(client.get(f"/api/pdf/{doc}/docx/fill/download").content)).read("word/document.xml"))
    text = lambda el: "".join(t.text or "" for t in el.iter(f"{{{W}}}t"))  # noqa: E731
    tags = [(s.find(f"{{{W}}}sdtPr/{{{W}}}tag").get(f"{{{W}}}val"), s) for s in body.iter(f"{{{W}}}sdt")]
    rows = [s for t, s in tags if t == "regions"]
    assert [text(s) for s in rows] == ["North1,3101,4221,588", "South9901,1041,270", "East1,7021,6551,801", "West9059771,069", "Central1,1201,2101,333"]
    assert not [t for t, _ in tags if t.endswith(":pdf-row")]
    assert text(next(s for t, s in tags if t == "title")) == "Quarterly Report — Mock API Data"
    assert text(next(s for t, s in tags if t == "subtitle")) == "Generated for extraction tests"  # kept, reported missing
    ids = [s.find(f"{{{W}}}sdtPr/{{{W}}}id").get(f"{{{W}}}val") for _, s in tags]
    assert len(set(ids)) == len(ids)

    # the API's own response in the body, instead of the mock; an object is never written as text
    rep = client.post(f"/api/pdf/{doc}/docx/fill", json={"report": {"title": {"a": 1}}, "regions": [{"name": "Only", "q1": 1, "q2": 2, "q3": 3}]}).json()
    assert rep["source"] is None and rep["rows_written"] == 1
    assert {f["tag"]: f["status"] for f in rep["fields"]}["title"] == "missing"
    assert any("report.title is an object or array" in n for n in rep["notes"]), rep["notes"]

    # Open in Word: a copy goes to word_edits/ (the filled file stays the workbench's)
    import os

    from app import storage

    if os.name == "nt":
        opened = []
        monkeypatch.setattr(os, "startfile", lambda p: opened.append(Path(p)))
        r = client.post(f"/api/pdf/{doc}/docx/fill/open")
        assert r.status_code == 200, r.text
        assert opened and opened[0].parent == storage.DATA_DIR / doc / "word_edits" and opened[0].suffix == ".docx"
        assert opened[0].read_bytes() == client.get(f"/api/pdf/{doc}/docx/fill/download").content

    if word_available():
        client.post(f"/api/pdf/{doc}/docx/fill")
        r = client.post(f"/api/pdf/{doc}/docx/fill/render")
        assert r.status_code == 200, r.text
        page = pymupdf.open(stream=client.get(f"/api/pdf/{doc}/docx/fill/rendered").content, filetype="pdf")[0]
        words = page.get_text()
        for v in ("Mock API Data", "Central", "1,333", "Generated for extraction tests"):
            assert v in words, v


def test_suggest_bindings_from_data(tmp_path, sample_pdf):  # noqa: F811
    """Values found in the PDF's text (in any display format) become suggested
    bindings: a text field, and a repeating row from an array of objects."""
    import json

    from app.docx.binding import suggest
    from app.extraction.engine import extract_document

    extract_document(sample_pdf, tmp_path / "extraction", "c" * 32)
    ex = json.loads((tmp_path / "extraction" / "extraction.json").read_text(encoding="utf-8"))
    data = {"doc": {"title": "Quarterly Report — Test Document"}, "regions": [
        {"name": "North", "q1": 1204, "q2": 1388, "q3": 1502}, {"name": "South", "q1": 0, "q2": 0, "q3": 0}]}
    s = suggest(data, ex, set())
    title = next(t for t in s["text"] if t["path"] == "doc.title")
    assert title["element_ids"] == ["p1-t1"]
    row = next(r for r in s["rows"] if r["path"] == "regions")
    cols = {c["path"]: (c["format"], c["element_ids"]) for c in row["columns"]}
    assert cols["q1"] == ("number", ["p1-t13"]) and cols["name"][1] == ["p1-t12"], cols
    assert not suggest(data, ex, {"p1-t1"})["text"] or all(t["path"] != "doc.title" for t in suggest(data, ex, {"p1-t1"})["text"])


def test_fill_keeps_capitals_and_empties_unbound_cells(tmp_path, sample_pdf):  # noqa: F811
    """Text the PDF sets in capitals stays in capitals; in written rows, cells
    outside the mapped columns are left empty (the PDF's sample values are not
    repeated as if they were data) and the report says so."""
    from app.docx.engine import build_docx
    from app.docx.fill import fill_docx
    from app.extraction.engine import extract_document
    from app.schemas import Mapping

    extract_document(sample_pdf, tmp_path / "extraction", "d" * 32)
    m = Mapping.model_validate({**BOUND_MAPPING, "fields": [
        {"key": "regions", "type": "table_row", "path": "regions", "columns": [
            {"key": "region", "element_ids": ["p1-t12"], "path": "name"}, {"key": "q1", "element_ids": ["p1-t13"], "path": "q1"}],
         "drop_element_ids": [f"p1-t{i}" for i in range(16, 28)]},
    ]})
    build_docx(tmp_path / "extraction", tmp_path / "t.docx", mapping=m)
    rep = fill_docx(tmp_path / "t.docx", tmp_path / "f.docx", m, {"regions": [{"name": "A", "q1": 1}, {"name": "B", "q1": 2}]})
    body = etree.fromstring(zipfile.ZipFile(tmp_path / "f.docx").read("word/document.xml"))
    rows = [s for s in body.iter(f"{{{W}}}sdt") if s.find(f"{{{W}}}sdtPr/{{{W}}}tag").get(f"{{{W}}}val") == "regions"]
    assert ["".join(t.text or "" for t in r.iter(f"{{{W}}}t")) for r in rows] == ["A1", "B2"]  # q2, q3 not repeated
    assert any("left empty" in n for n in rep.notes), rep.notes

    from app.docx.fill import _fill_text

    sdt = etree.fromstring(f'<w:sdt xmlns:w="{W}"><w:sdtContent><w:r><w:t>4810 SAN SIMEON DR</w:t></w:r></w:sdtContent></w:sdt>')
    assert _fill_text(sdt, "4810 San Simeon Dr") is None  # the same text, kept as built
    _fill_text(sdt, "12 Oak Ave")
    assert "".join(sdt.itertext()) == "12 OAK AVE"
