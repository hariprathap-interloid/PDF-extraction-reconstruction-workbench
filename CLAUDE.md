# CLAUDE.md

PDF Extraction & Reconstruction Workbench: upload a digital PDF, extract it, regenerate a new PDF from the extraction, and compare the two visually. The original spec is `instraction.md` (sic). It also exports an editable Word document (.docx) built from the extraction. User-facing docs are in `README.md`, `RAW_EXTRACTION.md` and `DOCX_EXPORT.md`; the Word export plan and milestones are in `DOCX_EXPORT_PLAN.md`.

## Run / test (Windows; Bash tool = Git Bash, PowerShell also available)

- Both servers: `.\run.bat` (calls `run.ps1`: creates the venv / installs npm packages if missing, uvicorn :8000 with `--reload`, vite :5173 with `/api` proxied). Ctrl+C stops both.
- Backend only: `cd backend && .venv/Scripts/python -m uvicorn app.main:app --port 8000`
- Frontend only: `cd frontend && npm run dev`. Type-check with `npx tsc -b`; build with `npm run build`.
- Tests: `cd backend && .venv/Scripts/python -m pytest -q tests` (13 tests, ~35 s). `test_docx_api`, `test_word_uses_embedded_fonts` and `test_word_renders_columns_in_place` drive real Microsoft Word and skip when Word is not installed.
- Headless pipeline: `backend/.venv/Scripts/python backend/scripts/pipeline.py <pdf> <work_dir> [--engine=raw|json|docx]` prints SSIM per page. `docx` also renders the .docx with Word to `word.pdf` and prints text placement. Use `tmp_out/` as the work dir and delete it afterwards (it is gitignored).
- Milestone snapshots (Word export): `backend/.venv/Scripts/python backend/scripts/snapshot.py <label> [--code=<backend dir>]` writes `snapshots/<label>/` (gitignored): per corpus document the .docx, Word's render, the engine report and metrics. `--compare <A> <B>` writes `snapshots/compare_<A>_vs_<B>.md`. To snapshot an older commit: `git worktree add --detach <dir> <commit>`, pass `--code=<dir>/backend`, then `git worktree remove`. Take one at the end of every milestone; the user compares milestones with them.
- Test document: `backend/scripts/make_test_pdf.py` writes `backend/samples/test_document.pdf` (needs `C:/Windows/Fonts`).
- Python 3.14 venv at `backend/.venv`; pinned deps in `backend/requirements.txt`.

## Architecture

- `backend/app/main.py`: FastAPI routes. The spec's 8 endpoints plus helpers; `POST /reconstruct?engine=raw|json` (**raw is the default**).
- `backend/app/storage.py`: `backend/data/<32-hex id>/` holds `original.pdf`, `meta.json`, `extraction/`, `reconstructed.pdf`, `reconstruction.json` and `comparison/`.
- `extraction/engine.py` orchestrates:
  - `raw_store.py`: lossless raw store in `extraction/raw/store/` (manifest, decoded page content, every reachable object written with pikepdf `unparse`, streams still encoded).
  - `page.py`: text (`get_texttrace`), paths/clips/groups (`get_drawings(extended=True)`), images and shadings (`get_image_info` + `get_bboxlog`). Paint order = `seqno`, which equals the bboxlog index.
  - `fonts.py`, `images.py`: assets. `resources.py`: readable raw dumps, inline-image count, soft-mask image list.
  - Also writes `extraction.json` (Pydantic `ExtractionResult`); the Inspector UI needs it.
- `reconstruction/raw_engine.py` (**default**): writes a new PDF byte by byte from the raw store (stored objects keep their numbers; new catalog, page tree, pages, content streams, xref), then normalises with qpdf. SSIM 1.0 on the whole local corpus.
- `reconstruction/engine.py` + `fonts.py`: the JSON engine. Rebuilds operators from elements and re-embeds fonts by glyph id. Known gaps: shadings, patterns, soft masks, Type3 fonts.
- `docx/` (Word export, see `DOCX_EXPORT_PLAN.md`):
  - `engine.py` reads only the extraction dir;
  - `fonts.py` rebuilds a Unicode cmap from the extracted glyphs, embeds TrueType as obfuscated .odttf, and substitutes other fonts with system metrics;
  - `layout.py` goes from spans to per-line fragments, lines, then paragraphs;
  - `regions.py` finds columns and side-by-side blocks (written as borderless layout tables);
  - `model.py` holds the blocks;
  - `ooxml/` holds the lxml writers;
  - `render.py` drives Word COM through PowerShell (measurement only);
  - `measure.py` computes text placement.
- `comparison/engine.py`: PyMuPDF renders at the same DPI; mean/max diff, % differing pixels (max channel diff > threshold, default 32), Gaussian SSIM on luminance, inferno heatmap.
- `frontend/src`:
  - `lib/store.tsx`: hash routing `#/<view>?doc=<id>`.
  - `lib/api.ts`, `lib/types.ts`: these mirror `schemas.py`, so keep them in sync.
  - `lib/geom.ts`: PyMuPDF space → PDF space → pdf.js viewport.
  - `views/*`: the 6 steps (the last is `WordView.tsx`, Word Export).
  - `components/ui/*`: hand-written shadcn components (no shadcn CLI). Tailwind v4 via `@tailwindcss/vite`, pdf.js v6 (`render({canvas, viewport})`, worker via `?url`).

## Invariants (don't break)

- Reconstruction engines receive **only the extraction directory**, never `original.pdf`. Tests enforce this: `test_reconstruction_never_reads_original` and `test_raw_engine_never_reads_original`.
- No fabricated metrics or mock extraction. Every property is `{value, source: extracted|calculated|inferred}`.
- Report limitations accurately (`Limitation` objects). Don't silently drop content.
- Geometry in `extraction.json` is in PyMuPDF unrotated, y-down space. `page.to_pdf_matrix` maps it to PDF space.

## Decisions / user preferences

- The user explicitly wants regeneration **from the raw extraction**, because converting to JSON loses data. Raw is the default engine; the JSON engine is kept as an option. `RAW_EXTRACTION.md` must not mention JSON (user request).
- Word export (decided 2026-12-15): approach 4 hybrid, meaning flowing paragraphs, real tables and lists, with floating objects anchored to their paragraph (never to the page). Text rewraps naturally (no forced line breaks). Equations (OMML) come later. The OOXML is hand-written with lxml (not python-docx). It is measured by rendering with Microsoft Word.
- This conflicts with the spec line "do not silently reuse original page content". The user was told and accepted it; the UI and report label which engine was used.
- Don't commit unless asked. Work so far is committed on the `raw-extraction` branch (`main` is the base branch).

## Gotchas learned

- MuPDF truncates font names to 31 characters including the subset prefix, so texttrace font → xref uses a prefix-match fallback.
- PyMuPDF `page.cropbox` is y-flipped. Use the pikepdf boxes (`PageInfo.pdf_boxes`) for real PDF coordinates.
- `get_image_info` also reports images found inside ExtGState `/SMask` groups (xref 0). These are tagged `role: soft-mask-content` and not painted by the JSON engine. Use the inline-image path only when the content actually contains `BI/ID/EI`.
- ReportLab `setPageRotation(90)` with A4 stores a landscape MediaBox; page 2 of the test doc draws in 842×595.
- pikepdf returns scalars (`/Rotate`) as plain Python ints, so `raw_store._unparse` handles int/float/Decimal/bool.
- `TaskStop` on an `npm run dev` task can orphan the vite `node.exe` on :5173. Check with `Get-NetTCPConnection -LocalPort 5173,8000` and stop only PIDs you started.
- Don't name scripts `start.bat` (it collides with cmd's `start`).
- The first raw-engine run on fresh files can take about 12 s (cold disk / AV); warm runs take under 1 s.

## Local regression corpus (outside the repo; read-only, don't copy in)

- `../output/fw9/original.pdf`: CFF fonts, 23 form fields.
- `../output/inspection_report/original.pdf`: base-14 fonts.
- `../html-template-studio/pdf2html-ai/projects/_samples/inspection-*.pdf`: Type0 TrueType.
- `../jobs/143802b24c9d415c8cb86825a2c6c3cf/original.pdf`: Chrome, 16 pages, Type3 fonts, shadings, soft masks.
- `../output/scanned_report/original.pdf`: must be rejected as scanned.

## Word export gotchas

- A texttrace span is one font state, not one line: it can wrap to the next line or jump a column gutter. `layout.split_glyphs` splits it by glyph origin.
- PDF TrueType subsets usually have no Unicode cmap (only (1,0)). Word picks glyphs by Unicode, so the cmap is rebuilt from the extracted `glyphs` [unicode, gid].
- Word with `lineRule=exact` puts the baseline at line top + pitch − descent (font winDescent). Measured to within 0.25 pt.
- WordprocessingML child order is schema-enforced; `tests/test_docx.py` checks pPr, rPr and sectPr order.
- `New-Object -ComObject Word.Application` starts a separate hidden Word; it does not touch documents the user has open.
- Where Word wraps depends on run widths, so character spacing is fitted to each fragment's total PDF extent, using the metrics of the font Word will actually use (Arial when there is no plan). `w:spacing` is in whole twips, so the rounding error is carried across runs of about 12 characters.
- Type3 text often has no `resources` link (font_resolution `unresolved`); `FontSet.font_id` maps the name `Type3 (N 0 R)` to `font:N`.
- Measuring: PDF page i is compared with the first Word page of section i (`measure.align_pages`), so an overflowing section does not shift the later pages.

## Possible next steps

- Raw engine: optionally carry over annotations/form fields (widget appearance streams) and outlines.
- JSON engine (if ever needed): rebuild Type3 fonts from CharProcs, then shadings and soft masks. Both need a pikepdf content-stream interpreter for CTM and placement.
- Extraction: Type3 text gets `font_resolution: unresolved` and empty `resources`. The docx layer works around it (`FontSet.font_id`); fixing it in the extractor would help the Inspector and the JSON engine too.
- Frontend bundle is about 830 KB; code-split pdf.js if it matters.
