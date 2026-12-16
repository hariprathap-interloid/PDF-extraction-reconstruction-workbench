# CLAUDE.md

PDF Extraction & Reconstruction Workbench: upload a digital PDF, extract it, regenerate a new PDF from the extraction, and compare the two visually. The original spec is `instraction.md` (sic). It also exports an editable Word document (.docx) built from the extraction. User-facing docs are in `README.md`, `RAW_EXTRACTION.md`, `DOCX_EXPORT.md` and `AI_CONVERSION.md`; the Word export plan and milestones are in `DOCX_EXPORT_PLAN.md`.

## Run / test (Windows; Bash tool = Git Bash, PowerShell also available)

- Both servers: `.\run.bat` (calls `run.ps1`: creates the venv / installs npm packages if missing, uvicorn :8000 with `--reload`, vite :5173 with `/api` proxied). Ctrl+C stops both.
- Backend only: `cd backend && .venv/Scripts/python -m uvicorn app.main:app --port 8000`
- Frontend only: `cd frontend && npm run dev`. Type-check with `npx tsc -b`; build with `npm run build`.
- Tests: `cd backend && .venv/Scripts/python -m pytest -q tests` (38 tests, ~120 s; `test_ai.py` needs no Ollama: recorded/synthetic model answers). The `test_word_*` tests and `test_docx_api` drive real Microsoft Word and skip when Word is not installed.
- Headless pipeline: `backend/.venv/Scripts/python backend/scripts/pipeline.py <pdf> <work_dir> [--engine=raw|json|docx]` prints SSIM per page. `docx` also renders the .docx with Word to `word.pdf` and prints text placement. Use `tmp_out/` as the work dir and delete it afterwards (it is gitignored).
- Milestone snapshots (Word export): `backend/.venv/Scripts/python backend/scripts/snapshot.py <label> [--code=<backend dir>]` writes `snapshots/<label>/` (gitignored): per corpus document the .docx, Word's render, the engine report and metrics. `--compare <A> <B>` writes `snapshots/compare_<A>_vs_<B>.md`. To snapshot an older commit: `git worktree add --detach <dir> <commit>`, pass `--code=<dir>/backend`, then `git worktree remove`. Take one at the end of every milestone; the user compares milestones with them.
- Test document: `backend/scripts/make_test_pdf.py` writes `backend/samples/test_document.pdf` (needs `C:/Windows/Fonts`).
- Python 3.14 venv at `backend/.venv`; pinned deps in `backend/requirements.txt`.

## Architecture

- `backend/app/main.py`: FastAPI routes. The spec's 8 endpoints plus helpers; `POST /reconstruct?engine=raw|json` (**raw is the default**).
- `backend/app/storage.py`: `backend/data/<32-hex id>/` holds `original.pdf`, `meta.json`, `extraction/`, `reconstructed.pdf`, `reconstruction.json` and `comparison/`, plus the Word export files, `mapping.json` (template mapping: user input, kept on re-extract) and the fill files (`filled.docx`, `fill_report.json`, `filled_render.pdf`; `word_edits/` holds copies opened in Word).
- `extraction/engine.py` orchestrates:
  - `raw_store.py`: lossless raw store in `extraction/raw/store/` (manifest, decoded page content, every reachable object written with pikepdf `unparse`, streams still encoded).
  - `page.py`: text (`get_texttrace`), paths/clips/groups (`get_drawings(extended=True)`), images and shadings (`get_image_info` + `get_bboxlog`). Paint order = `seqno`, which equals the bboxlog index.
  - `fonts.py`, `images.py`: assets. `resources.py`: readable raw dumps, inline-image count, soft-mask image list.
  - Also writes `extraction.json` (Pydantic `ExtractionResult`); the Inspector UI needs it.
- `reconstruction/raw_engine.py` (**default**): writes a new PDF byte by byte from the raw store (stored objects keep their numbers; new catalog, page tree, pages, content streams, xref), then normalises with qpdf. SSIM 1.0 on the whole local corpus. `assemble_raw()` returns the bytes before qpdf, where objects keep the original numbers (qpdf renumbers them).
- `reconstruction/engine.py` + `fonts.py`: the JSON engine. Rebuilds operators from elements and re-embeds fonts by glyph id. Known gaps: shadings, patterns, soft masks, Type3 fonts.
- `docx/` (Word export, see `DOCX_EXPORT_PLAN.md`):
  - `engine.py` reads only the extraction dir;
  - `fonts.py` rebuilds a Unicode cmap from the extracted glyphs, embeds TrueType as obfuscated .odttf, and substitutes other fonts with system metrics;
  - `fontconv.py` converts simple CFF programs and Type3 fonts (filled-path CharProcs, read from the raw store via `assemble_raw`) to TrueType; Type3 subsets of one face (descriptor family/weight/angle) merge into one font;
  - `layout.py` goes from spans to per-line fragments, lines, then paragraphs;
  - `regions.py` finds columns and side-by-side blocks (written as borderless layout tables);
  - `tables.py` detects tables from rules and fills (before regions; a table is one solid box there);
  - `floats.py` turns other paths into shapes and images into pictures, anchors them to body paragraphs, and moves the fill of a shaded cell under an object into a shape;
  - `running.py` finds running headers/footers (text repeated at the same baseline on most pages) and page-number fields; `layout._running_section` decides per page whether a band can leave the body;
  - `fallback.py` compares the raw-engine page (text removed) with a render of the written shapes/pictures/table paths and writes only the missing pixels as transparent pictures (shadings, unresolved images, soft-masked fills);
  - `model.py` holds the blocks;
  - `ooxml/` holds the lxml writers;
  - `render.py` drives Word COM through PowerShell (measurement only);
  - `measure.py` computes text placement;
  - `mapping.py`: template mapping (which text elements are API fields). Mapped runs carry `Run.tag` (set on spans before runs merge) and are written as content controls (`w:sdt`, tag = field key; whole paragraphs get a block-level control unless they anchor objects); a `table_row` field wraps its sample row in an `sdt` (row tag = key, cell tags = `key.column`). `api_json` builds the API contract (fields, tags, example payload from the PDF text, JSON Schema, fill notes). Routes: `GET/PUT /mapping`, `GET /mapping/api-json`; `POST /docx` applies the saved mapping. Without a mapping the output is unchanged.
  - `binding.py`: data paths (`a.b[0].c`, patterns `{path|format}`), value formats (objects and arrays are never values), and `suggest`. Text fields: whole-span matches of every formatted value. Rows: visual lines by baseline; item/line pairs assigned best-first; then short values matched in the line. Other sample rows (`_table_rows`) by column alignment and style (plus unevenly set rows right next to the table), stopping at headers, "Avg"/total rows and wide gaps. `find_table_rows` runs the same detection for a table field clicked by hand (`POST /mapping/table-rows`, the "Find other rows" button). `value_kind` (empty/date/number/text) flags a column bound to the wrong data.
  - `fill.py`: fills a tagged template with data:
    - copies a row control per item, empties cells outside the mapped columns, and removes `<key>:pdf-row` rows;
    - keeps the PDF text when a value is missing, leaves unchanged values as built, and keeps capitals;
    - reports characters the embedded subsets lack (from the fontTable's de-obfuscated fonts);
    - notes: PDF value vs data value of another kind ("'rows.column_1': the PDF shows '2025' but the data gives 'Gross'"), a table that grew (and whether its other rows were marked; floating charts/shapes after it do not move), object/array paths, emptied cells.
- `backend/app/mock_sources.py`: mock GET APIs, `backend/mocks/<id>.json` (+ optional `<id>.schema.json`), or the folder `WORKBENCH_MOCK_DIR` names. Routes: `GET /api/mock/sources`, `GET /api/mock/data?source=`, `GET /api/pdf/{id}/mapping/suggest?source=`, `POST /docx/fill` (mock source or JSON body), `GET /docx/fill/report`, `POST /docx/fill/render`, `GET /docx/fill/rendered`, `GET /docx/fill/download`, `POST /docx/fill/open` (Windows: opens a copy in Word).
- `comparison/engine.py`: PyMuPDF renders at the same DPI; mean/max diff, % differing pixels (max channel diff > threshold, default 32), Gaussian SSIM on luminance, inferno heatmap.
- `frontend/src`:
  - `lib/store.tsx`: hash routing `#/<view>?doc=<id>`.
  - `lib/api.ts`, `lib/types.ts`: these mirror `schemas.py`, so keep them in sync.
  - `lib/geom.ts`: PyMuPDF space → PDF space → pdf.js viewport.
  - `views/*`: the 7 steps (`WordView.tsx` Word Export, `MappingView.tsx` Template Mapping: click text to build fields, bind them to mock data paths, Suggest, build the tagged template, API JSON, Preview: fill with mock data and show Word's render). The Inspector links to both ("Map to API field" on a text element goes through `store.pendingMap`).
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
- Don't commit unless asked. Current branch: `word-mapping` (`main` is the base branch). The AI conversion engine (2026-12-16) is uncommitted.
- Mock data: `backend/mocks/commercial_evaluation*.json` was copied from `../pdf-mapping-wizard/backend/mocks` (don't write to that project). The user's uploaded document `dba8bb7b…` (Commercial Evaluation Report) matches it; don't change the user's documents in `backend/data`, test on copies in the scratchpad or temporary uploads you delete.
- Decided 2026-12-16: the rule-based Word conversion keeps needing new rules per document (tables drawn as merged spans, charts that don't move when a table grows, rows missed). Hence the **AI conversion engine** (section below), built 2026-12-16 with **local models** (user's choice: Ollama, nothing sent online; no API key). It must stay user-friendly.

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
- `../output/inspection_report/original.pdf`: ReportLab, base-14 fonts, header bars, photos with soft masks, checkboxes, rotated text (snapshot `insp`).
- `../html-template-studio/pdf2html-ai/projects/20261210-184309-5cd8/original.pdf`: Skia, header bar, logo, rounded callout, tables (snapshot `skia`).
- `../html-template-studio/pdf2html-ai/projects/_samples/inspection-*.pdf`: Type0 TrueType.
- `../jobs/143802b24c9d415c8cb86825a2c6c3cf/original.pdf`: Chrome, 16 pages, Type3 fonts, shadings, soft masks.
- `../output/scanned_report/original.pdf`: must be rejected as scanned.

## Word export gotchas

- A texttrace span is one font state, not one line: it can wrap to the next line or jump a column gutter. `layout.split_glyphs` splits it by glyph origin.
- PDF TrueType subsets usually have no Unicode cmap (only (1,0)). Word picks glyphs by Unicode, so the cmap is rebuilt from the extracted `glyphs` [unicode, gid].
- Word with `lineRule=exact` puts the baseline at line top + 0.8 × line height, for any font (measured: Arial and Times at 6/10/28 pt, lines of 1.0/1.15/2.0 em, within 0.1 pt). Line height and space before are whole twips, so the layout advances with the rounded values or the error adds up down the page.
- Embedded fonts Word ignores silently (it substitutes): OS/2 `ulCodePageRange` all 0; family name over 31 characters (LOGFONT face name); a bold face with `usWeightClass` < 600 is used as regular and bolded synthetically. An Office cloud font with the same family (Noto Sans in `%LOCALAPPDATA%\Microsoft\FontCache\4\CloudFonts`) shadows the embedded one, so converted fonts are named `<family> (PDF)` (`fonts.converted_family`, kept within 31 characters).
- In Word's PDF export, embedded fonts appear as `___WRD_EMBED_SUB_NN`; that is how to check a face was really used.
- Small spans (≤ 0.85 × the line's size, baseline within 0.5 em, not overlapping) are superscripts/subscripts: they join their line with `w:position`.
- A justified paragraph's runs carry natural spaces (Word justifies), so its wrap edge is capped at the box edge + `SLACK`; the PDF's stretched lines would otherwise leave room for the next word.
- WordprocessingML child order is schema-enforced; `tests/test_docx.py` checks pPr, rPr and sectPr order.
- `New-Object -ComObject Word.Application` starts a separate hidden Word; it does not touch documents the user has open.
- Where Word wraps depends on run widths, so character spacing is fitted to each fragment's total PDF extent, using the metrics of the font Word will actually use (Arial when there is no plan). `w:spacing` is in whole twips, so the rounding error is carried across runs of about 12 characters.
- Word tables (measured):
  - a row's top border is drawn on top of `trHeight`, so it is written as height minus that border;
  - cell content starts inside the top and left borders;
  - the last row's bottom border adds to the table height;
  - the empty paragraph that must end a cell after a nested table takes no height.
  - a border is drawn inside the cell, below the row edge, while a PDF rule is centred on its line, so row edges are placed half a border width above the rule;
  - exact line heights down to 0.1 pt are honoured (spacer paragraphs);
  - COM `Rows.Item(n)` fails on tables with vertically merged cells; `Selection.InsertRowsBelow` works.
- `docx_to_pdf(..., edit=...)` runs PowerShell on the opened document before export; tests use it to edit like a user would.
- Chrome draws borders as fills: 3 pt edge strips partly painted over by the cell fills, and 0.7 pt gaps between white cell fills over a grey card. Shadows are fills of about 10% opacity. `tables.py` handles all three.
- Type3 text often has no `resources` link (font_resolution `unresolved`); `FontSet.font_id` maps the name `Type3 (N 0 R)` to `font:N`.
- Floating objects (measured): `positionV relativeFrom="paragraph"` counts from the paragraph's top including its space before (`Paragraph.y` records it); a rotated shape is positioned by its unrotated frame; 270-degree text moves to the far end of a frame wider than the text (so text boxes are exactly text-wide); cell shading paints over `behindDoc` objects; `wps:wsp` without `mc:AlternateContent` is accepted.
- Word's PDF export draws rotated text boxes as an image, with the text on top: count pictures by size, not by number.
- Chrome shadows: a faint fill painted right after a `soft-mask-content` image with the same bbox. `floats.soft_masked` detects it; it is not written as a shape (its visible part lands in a fallback picture).
- Don't trust shading boxes (±2^31) or Chrome's clip `scope_seqno` (inferred; several chains share a seqno) to locate content: that produced whole-page pictures. The pixel comparison in `fallback.py` does not depend on them.
- The comparison renders a `/Rotate` page as displayed, while the Word section is unrotated, so SSIM on such pages drops as more graphics are written (test document page 2).
- Word draws the whole header/footer layer, text included, below the body's behind-text objects (measured). A band therefore stays in the body when a body object covers its text.
- A list paragraph must write its whole `w:ind` (`left` even when 0, and `hanging`/`firstLine`); an attribute left out comes from the list level. With no hanging indent, the number's tab goes to the next tab stop, so a stop is written at the PDF's text start.
- List markers are split from their span in `build_spans` (layout-neutral). Numbered items need a neighbour in sequence in the same column (initials like "R. Okafor" look like markers). PyMuPDF's built-in `helv` writes "•" as U+00B7.
- Header/footer parts are shared between pages when they match with field results blanked, paint order ranked, and numbers in tags within 0.05 pt (`engine._same_part`): the same header shape lands a few EMU apart on each page, so exact or grid-rounded keys don't match. A section without a header gets an empty part, or it would inherit the previous one.
- Measuring: PDF page i is compared with the first Word page of section i (`measure.align_pages`), so an overflowing section does not shift the later pages.

## AI conversion engine (`backend/app/docx/ai/`, UI `views/AIView.tsx`)

- Split of work (measured, don't revert): the local vision model only finds **layout regions** (Qwen grounding JSON `{"bbox_2d":[...],"label":...}`, labels title/heading/text/list/table/chart/figure/card/tile/header/footer, Qwen3-VL coords 0..1000, Qwen2.5-VL pixels). Code does everything else. Asking the model to assign text-piece ids failed on both models (8B: one block per id; 30B: id ranges that mix columns, no tables) and cost 4k prompt tokens.
- Pipeline: `prepare.py` (text pieces t1.. = `build_lines` cut at tabs, running header/footer excluded; page image = raw-engine render with text, form-field values that do not render drawn in, in their own colour; text within 60 levels of its background is left alone) → `ollama.py` (stdlib HTTP, streaming, cancel, `think: false`) → `regions.py` (pieces to the smallest box by centre; heading boxes keep only same-style pieces; a bold/larger first line of a table box is its title; table rows/columns = rules and fill sides crossing no piece, else line gaps/gutters; side-by-side blocks → columns, consecutive bands whose columns overlap one-to-one merge) → `description.py` (check/repair, outline) → `planner.py` (`AIPlanner`: `build_model(planner=...)` hook; tables via `layout_table`, columns as layout tables, figures as a paragraph of the figure's height with its labels as text boxes; floats anchored to the innermost column cell, nearest text breaks ties).
- `engine.py`: `ai/page-N.json` per page (model answer, regions in page points, cache key = prompt version + model + image hash, optional `user_regions`), `ai/page-N.png`. Descriptions are derived again at every build. `jobs.py`: one background job at a time, per-page phase/tokens/ETA, cancel.
- Routes: `GET /api/ai/models`, `GET /api/pdf/{id}/ai`, `POST .../ai/analyze` {model,pages,force}, `POST .../ai/cancel`, `GET/PUT/DELETE .../ai/pages/{n}[/regions]`, `GET .../ai/pages/{n}/image.png`, `POST .../docx?engine=rules|ai` (default: last build's engine; fill/preview rebuild with it). `DocxReport.engine/ai_pages/ai_reviewed_pages/ai_models`.
- Measured on this machine (CPU, Intel Arc not used by Ollama): qwen3-vl:30b-a3b-instruct ~2.5–3 min/page (image ~1.2k prompt tokens ~50 s, ~650–750 output tokens). Page 3 of the commercial report against a hand-written ideal (scratch `score.py`), answers from the app's own settings: piece type 0.977–0.988, block F1 0.986–0.992, cell F1 0.974–1.0 (one run needed a region resized in the review UI: "None" fell outside the Ownership table). With 18 filled rows the chart moves to the next page with its table, in its column (checked on the model's regions). Only page 3 has been through the model so far. Default model qwen3-vl:30b-a3b-instruct; don't keep two models loaded (RAM 31 GB).
- Word measured: inside a table cell an anchored object's offset is from the cell's left edge + its left border (`positionH` margin and column alike) and from the anchor paragraph's top.
- Container-aware anchoring (`planner._anchor_nested`) is what makes the chart move; the rule engine still anchors only to top-level paragraphs and could use it too.

## Possible next steps

- Raw engine: optionally carry over annotations/form fields (widget appearance streams) and outlines.
- JSON engine (if ever needed): rebuild Type3 fonts from CharProcs, then shadings and soft masks. Both need a pikepdf content-stream interpreter for CTM and placement.
- Extraction: shading elements have no bounded area (bbox ±2^31) and clip `scope_seqno` is unreliable on Chrome output; resolving the real clip per paint op would let shadings become native gradients (`a:gradFill`).
- Extraction: Type3 text gets `font_resolution: unresolved` and empty `resources`. The docx layer works around it (`FontSet.font_id`); fixing it in the extractor would help the Inspector and the JSON engine too.
- Frontend bundle is about 830 KB; code-split pdf.js if it matters.
