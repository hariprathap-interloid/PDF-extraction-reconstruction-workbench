# PDF Extraction & Reconstruction Workbench

A prototype that extracts the visual and structural content of a digitally generated PDF, regenerates a **new** PDF from the extracted data alone, and measures how close the result is to the original.

```
upload ─▶ extract (PyMuPDF · pikepdf · FontTools) ─┬─▶ raw/store/   content streams + PDF objects, lossless
                                                  └─▶ extraction.json + assets/   structured model (Inspector)
                                                          │
   reconstruct ─┬─ engine=raw  (default): raw/store only ─┼─▶ reconstructed.pdf
                └─ engine=json: extraction.json + assets ─┘
                                                          │
              compare (same renderer, same DPI · NumPy/OpenCV) ─▶ SSIM, pixel diff, heatmaps
```

## Running

One command (Windows): double-click `run.bat`, or from a terminal:

```powershell
.\run.bat
```

It installs dependencies on first run (`backend/.venv`, `frontend/node_modules`), starts the API on http://127.0.0.1:8000 with auto-reload and the UI on http://localhost:5173. Ctrl+C stops both.

Or start them separately. Backend (Python 3.11+; tested on 3.14):

```bash
cd backend
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt     # Windows (use .venv/bin/python elsewhere)
.venv/Scripts/python -m uvicorn app.main:app --port 8000
```

Frontend:

```bash
cd frontend
npm install
npm run dev        # http://localhost:5173  (proxies /api to :8000)
```

Test document and headless pipeline:

```bash
cd backend
.venv/Scripts/python scripts/make_test_pdf.py samples/test_document.pdf
.venv/Scripts/python scripts/pipeline.py samples/test_document.pdf ../tmp_out/run                 # raw engine; prints SSIM per page
.venv/Scripts/python scripts/pipeline.py samples/test_document.pdf ../tmp_out/run --engine=json   # JSON engine
.venv/Scripts/python -m pytest -q tests
```

`make_test_pdf.py` uses fonts from `C:/Windows/Fonts` (Arial, Georgia, Consolas). On other systems point `FONT_DIR` at equivalent TrueType files.

## Layout

```
backend/app/
  main.py                 FastAPI routes
  schemas.py              Pydantic models (extraction model + API payloads)
  storage.py              data/<doc_id>/ layout
  services/upload.py      validation, page inventory, scanned-page detection
  extraction/             engine.py · page.py (text/paths/clips/images) · fonts.py · images.py
                          resources.py (readable raw layer) · raw_store.py (lossless raw store)
  reconstruction/         raw_engine.py (raw store -> PDF) · engine.py + fonts.py (JSON -> PDF)
  comparison/engine.py    rendering + metrics + heatmaps
frontend/src/
  views/                  Upload · Extraction · Inspector · Preview · Comparison
  components/             PdfPage / PdfViewer (pdf.js), shadcn/ui primitives
```

Per document, under `backend/data/<id>/`:

| Path | Content |
|---|---|
| `original.pdf` | uploaded file: extraction input and comparison reference only |
| `extraction/raw/store/` | **input of the raw engine**: `manifest.json` (page boxes, rotation and /Resources in PDF syntax), `content/page-N.bin` (decoded page content), `objects/N_G.obj` + `.bin` (every object the pages use, in exact PDF syntax; stream data still in its original encoding) |
| `extraction/extraction.json` | structured model: pages, elements, fonts, images, graphics states, colour spaces, limitations |
| `extraction/assets/fonts/*`, `assets/images/*` | font programs and images used by the JSON engine and the Inspector |
| `extraction/raw/*.txt`, `*.json` | readable content streams and resource summaries for the Extraction view |
| `reconstructed.pdf`, `reconstruction.json` | output + report (engine used, every file it read) |
| `comparison/*` | renders, heatmaps, `comparison.json` |

## API

| Method | Path | |
|---|---|---|
| POST | `/api/pdf/upload` | multipart `file`; validates and returns page inventory |
| POST | `/api/pdf/{id}/extract` | runs extraction (raw store + JSON model) |
| GET | `/api/pdf/{id}/extraction` | full JSON (`?include_elements=false` for the header only) |
| GET | `/api/pdf/{id}/pages/{n}/elements` | elements of one page (`?type=text`) |
| POST | `/api/pdf/{id}/reconstruct` | builds the new PDF; `?engine=raw` (default) or `?engine=json` |
| GET | `/api/pdf/{id}/preview` | regenerated PDF (`?download=true` to download) |
| POST | `/api/pdf/{id}/compare` | `?dpi=110&threshold=32` |
| GET | `/api/pdf/{id}/comparison` | per-page metrics |

Supporting routes: `GET /api/pdf`, `GET/DELETE /api/pdf/{id}`, `/original`, `/reconstruction`, `/assets/{fonts|images}/{name}`, `/raw/{name}`, `/comparison/pages/{n}/{original|regenerated|heatmap}.png`.

## Extraction model (extraction.json)

Every element has `id`, `type` (`text`, `path`, `image`, `clip`, `group`, `shading`), `page`, `seqno` (paint order), `bbox`, `clip_ids`, `properties`, `resources`, and `extraction {method, status, notes}`.

Every property is `{value, source, note}`, and `source` is one of:

- **extracted**: read from PDF operators, dictionaries or font programs.
- **calculated**: derived arithmetically, e.g. the PDF-space bbox or character spacing worked out from glyph origins.
- **inferred**: a heuristic, e.g. bold/italic from font flags, shape kind, clip scope, page background.

Geometry is stored in PyMuPDF's unrotated page space (origin top-left, y down). `page.to_pdf_matrix` maps it to PDF user space.

## How reconstruction works

There are two engines. Both receive only the extraction directory, never the original file.

### Raw engine (default)

During extraction, `raw_store.py` copies everything each page needs, without interpreting it, into `raw/store/`. That covers:

- the decoded page content streams;
- every indirect object reachable from the page resources: fonts (including Type3), images, Form XObjects, shadings, patterns, ExtGStates with soft masks, colour spaces and optional-content groups.

Objects are written with pikepdf `unparse()`, and stream data stays in its original encoding.

`raw_engine.py` then writes a **new PDF file byte by byte**: the stored objects under their original numbers, a new catalog, a new page tree, new page objects (attributes and /Resources from the manifest) and new content streams, followed by an xref table and trailer. qpdf (via pikepdf) re-reads and normalises the file. Nothing passes through an intermediate model, so nothing is lost in conversion.

`test_raw_engine_never_reads_original` copies only `raw/store/`, deletes the original and blocks every file-based PDF open during reconstruction.

Not carried over: annotations and form fields, the tagged-PDF structure tree, outlines and XMP metadata. Each is reported as a limitation.

### JSON engine (`?engine=json`)

- **Pages.** New pikepdf pages get the original MediaBox, CropBox and other boxes plus `/Rotate`. Each content stream is written operator by operator from the elements, in `seqno` order.
- **Text.** Each glyph is placed at its extracted origin with `Tm` + `TJ`, using the extracted font program and the glyph id MuPDF reported.
  - TrueType → Type0/CIDFontType2 (Identity-H, CID = GID).
  - CID-keyed CFF → Type0/CIDFontType0.
  - Name-keyed CFF and Type1 → simple fonts with a `/Differences` encoding built from the program's glyph names.
  - Every rebuilt font gets a ToUnicode CMap.
- **Paths.** Rebuilt as `m/l/c/re/h` plus `f/f*/S/B/B*`, with colour, width, cap, join, dash and opacity (through ExtGState).
- **Clips.** Rebuilt as nested `q … W n … Q`.
- **Images.** Rebuilt as image XObjects from the assets, keeping their transformation matrix and soft mask.
- **Isolation.** `test_reconstruction_never_reads_original` deletes the original and blocks all PDF opens during reconstruction.

Gaps of the JSON engine (all reported in the UI; the raw engine has none of them):

- **Shadings and patterns.** Smooth shadings and gradients are detected and listed but not reconstructed; tiling patterns are not reconstructed either.
- **Soft masks and blend modes.** ExtGState soft masks and non-Normal blend modes are not reconstructed. Images that belong to a soft mask are tagged `role: soft-mask-content` and are not painted, so effects such as drop shadows are missing.
- **Type3 fonts.** These are replaced by a standard-14 font: positions are preserved, glyph shapes are not.
- **Colour spaces.** Vector colours come back from MuPDF in RGB, so paths are rebuilt in DeviceRGB.
- **Text effects.** Text used as a clip (Tr 7), horizontal scaling (`Tz`) and synthetic skew are not reproduced.
- **Stencil masks.** Stencil image masks are painted black.

## Measured results (local corpus, 110 DPI, threshold 32)

| Document | Producer traits | Raw engine | JSON engine |
|---|---|---|---|
| `samples/test_document.pdf` | embedded TTF, base-14, clip, alpha PNG, JPEG, rotated page | 1.0000 | 0.9998 |
| IRS form W-9 (6 pp) | name-keyed CFF subsets, clips, 23 form fields | 1.0000 every page (form fields not carried over) | ≥ 0.9967 per page |
| ReportLab inspection report (3 pp) | base-14 fonts, images | 1.0000 | 1.0000 |
| Chrome-printed report (16 pp) | Type3 fonts, shadings, ExtGState soft masks | 1.0000 every page, 0% differing pixels | 0.84–0.97 |
