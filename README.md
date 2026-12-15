# PDF Extraction & Reconstruction Workbench

A prototype that extracts the visual and structural content of a digitally generated PDF into structured JSON plus independent assets, regenerates a **new** PDF from that data alone, and measures how close the result is to the original.

```
upload ─▶ extract (PyMuPDF · pikepdf · FontTools) ─▶ extraction.json + assets/
                                                          │
                       reconstruct (pikepdf, JSON + assets only) ─▶ reconstructed.pdf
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
.venv/Scripts/python scripts/pipeline.py samples/test_document.pdf ../tmp_out/run   # prints SSIM per page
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
  extraction/             engine.py · page.py (text/paths/clips/images) · fonts.py · images.py · resources.py (pikepdf raw layer)
  reconstruction/         engine.py (content-stream writer) · fonts.py (font re-embedding)
  comparison/engine.py    rendering + metrics + heatmaps
frontend/src/
  views/                  Upload · Extraction · Inspector · Preview · Comparison
  components/             PdfPage / PdfViewer (pdf.js), shadcn/ui primitives
```

Per document, under `backend/data/<id>/`:

| Path | Content |
|---|---|
| `original.pdf` | uploaded file: extraction input and comparison reference only |
| `extraction/extraction.json` | pages, elements, fonts, images, graphics states, colour spaces, limitations |
| `extraction/assets/fonts/*` | embedded font programs (TTF / CFF / Type1) |
| `extraction/assets/images/*` | images (JPEG kept byte-for-byte, others lossless PNG) + soft masks |
| `extraction/raw/*` | decoded content streams and resource dictionaries (reference only) |
| `reconstructed.pdf`, `reconstruction.json` | output + report (including every file the engine read) |
| `comparison/*` | renders, heatmaps, `comparison.json` |

## API

| Method | Path | |
|---|---|---|
| POST | `/api/pdf/upload` | multipart `file`; validates and returns page inventory |
| POST | `/api/pdf/{id}/extract` | runs extraction |
| GET | `/api/pdf/{id}/extraction` | full JSON (`?include_elements=false` for the header only) |
| GET | `/api/pdf/{id}/pages/{n}/elements` | elements of one page (`?type=text`) |
| POST | `/api/pdf/{id}/reconstruct` | builds the new PDF |
| GET | `/api/pdf/{id}/preview` | regenerated PDF (`?download=true` to download) |
| POST | `/api/pdf/{id}/compare` | `?dpi=110&threshold=32` |
| GET | `/api/pdf/{id}/comparison` | per-page metrics |

Supporting routes: `GET /api/pdf`, `GET/DELETE /api/pdf/{id}`, `/original`, `/reconstruction`, `/assets/{fonts|images}/{name}`, `/raw/{name}`, `/comparison/pages/{n}/{original|regenerated|heatmap}.png`.

## Extraction model

Every element has `id`, `type` (`text`, `path`, `image`, `clip`, `group`, `shading`), `page`, `seqno` (paint order), `bbox`, `clip_ids`, `properties`, `resources`, and `extraction {method, status, notes}`.

Every property is `{value, source, note}`, and `source` is one of:

- **extracted**: read from PDF operators, dictionaries or font programs.
- **calculated**: derived arithmetically, e.g. the PDF-space bbox or character spacing worked out from glyph origins.
- **inferred**: a heuristic, e.g. bold/italic from font flags, shape kind, clip scope, page background.

Geometry is stored in PyMuPDF's unrotated page space (origin top-left, y down). `page.to_pdf_matrix` maps it to PDF user space.

## How reconstruction works

- **Pages.** New pikepdf pages get the original MediaBox, CropBox and other boxes plus `/Rotate`. Each content stream is written operator by operator from the elements, in `seqno` order.
- **Text.** Each glyph is placed at its extracted origin with `Tm` + `TJ`, using the extracted font program and the glyph id MuPDF reported. This works even for subset fonts that have no usable cmap.
  - TrueType → Type0/CIDFontType2 (Identity-H, CID = GID).
  - CID-keyed CFF → Type0/CIDFontType0.
  - Name-keyed CFF and Type1 → simple fonts with a `/Differences` encoding built from the program's glyph names.
  - Every rebuilt font gets a ToUnicode CMap.
- **Paths.** Rebuilt as `m/l/c/re/h` plus `f/f*/S/B/B*`, with colour, width, cap, join, dash and opacity (through ExtGState).
- **Clips.** Rebuilt as nested `q … W n … Q`.
- **Images.** Rebuilt as image XObjects from the assets, keeping their transformation matrix and soft mask.
- **Isolation.** The engine receives only the extraction directory. `tests/test_pipeline.py::test_reconstruction_never_reads_original` deletes the original and blocks all PDF opens during reconstruction.

## Known limitations (all reported in the UI)

- **Smooth shadings and shading patterns** (`sh`, gradients) are detected and listed, but not reconstructed.
- **ExtGState soft masks** (luminosity masks, e.g. Chrome's drop shadows) and **non-Normal blend modes** are reported but not reconstructed. Images that MuPDF reports while building a soft mask are tagged `role: soft-mask-content` and are not painted, so the masked effect (such as a shadow) is simply missing. Any other xref-0 image that is neither inline nor mask content is tagged `unresolved` and skipped.
- **Tiling patterns** are not reconstructed.
- **Type3 fonts** are replaced by a standard-14 font: positions are preserved, glyph shapes are not.
- **Vector colours** come back from MuPDF in RGB, so CMYK, ICC and spot colour spaces are listed but paths are rebuilt in DeviceRGB.
- **Text used as a clip (Tr 7)** keeps its text but loses the clip effect. Horizontal scaling (`Tz`) and synthetic skew are not reproduced.
- **Stencil image masks** are painted black.

## Measured results (local corpus, 110 DPI, threshold 32)

| Document | Producer traits | Mean SSIM |
|---|---|---|
| `samples/test_document.pdf` | embedded TTF, base-14, clip, alpha PNG, JPEG, rotated page | 0.9998 |
| IRS form W-9 (6 pp) | name-keyed CFF subsets, clips | ≥ 0.9967 per page |
| ReportLab inspection report (3 pp) | base-14 fonts, images | 1.0000 |
| Chrome-printed report (16 pp) | Type3 fonts, shadings, ExtGState soft masks | 0.84–0.97 (the limitations above) |
