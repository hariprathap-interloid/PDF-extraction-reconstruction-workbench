# DOCX Export Plan

Goal: build an editable Word document (.docx) from the extraction alone (the original PDF is never read) that looks as close to the PDF as possible and behaves like a normal Word document. If you add a table row or edit a paragraph, the page reflows.

## Status

- **M1 done.** Code is in `backend/app/docx/`, tests in `backend/tests/test_docx.py`, the UI step is *Word Export*, and user docs are in `DOCX_EXPORT.md`.
  - Test document: 100% of text spans within 1 pt in Word's render (max 0.08 pt x, 0.24 pt y); no overflow.
  - Chrome report (Type3 fonts substituted): 70% of text within 1 pt; 2 of 16 sections overflow; mean SSIM 0.83.
  - W-9: 12% of text within 1 pt; 5 of 6 sections overflow. Its two-column pages interleave line by line, so column/region detection (M4) is needed early.
- **Column/region detection done (moved forward from M4, before M2).** `regions.py` segments each page recursively into bands of side-by-side regions; each band is a borderless one-row layout table. Run widths are now fitted to the PDF's total extent, and rounding is carried between runs. Type3 fonts the extractor left unlinked are matched by object number.
  - Test document: 100% within 1 pt; mean SSIM 0.868.
  - W-9: 92% within 1 pt; 0 of 6 sections overflow; mean SSIM 0.775.
  - Chrome report: 88% within 1 pt; 0 of 16 sections overflow; mean SSIM 0.854.
  - Column detection alone: W-9 12% → 92%, Chrome 70% → 68% (overflow gone). Type3 font linking then took Chrome from 68% to 88%.
  - Open: page 16 fine print on the Chrome report (22 spans placed 56 to 153 pt off). The remaining W-9 offsets are probably from substituted fonts; not checked case by case.
  - Font embedding verified in Word with family names that are not installed (`test_word_uses_embedded_fonts`).
- **M2 done (tables).** `tables.py` detects tables from rules and fills before region segmentation and writes them as Word tables with borders, shading, merged cells and `atLeast` row heights. A table takes part in column detection as one solid box.
  - Test document: 100% within 1 pt; mean SSIM 0.886.
  - W-9: 94% within 1 pt; 7 tables; mean SSIM 0.803.
  - Chrome report: 95% within 1 pt; 55 tables; mean SSIM 0.883.
  - **Adding a row in Word reflows the page:**
    - tested on a synthetic table;
    - checked by hand on the W-9 form table (inserting a row, or typing into a field, moves the page down 24 pt) and on Chrome's NOI table.
  - **Beyond the plan:**
    - columns from the text when only row rules are drawn;
    - rules drawn as gaps between fills, or as thin edge strips;
    - translucent fills (shadows) excluded;
    - right-aligned number columns.
  - **Open:**
    - the W-9 EIN boxes are only partly framed;
    - checkboxes and pills are shapes (M3);
    - Chrome page 16 fine print.
- **M3 done (floating objects).** `floats.py` turns paths not used by tables into custom-geometry shapes and images into pictures (soft masks as PNG alpha, rect clips as crops). Rotated text becomes rotated text boxes. `fallback.py` finds what the written objects miss by comparing the raw-store page (text removed) with a render of the written content, and writes only those pixels as transparent pictures. Every object floats behind the text, anchored to the nearest body paragraph above it.
  - New samples: the Skia "Equipment Inspection Report" (SSIM 0.906 → 0.975) and the ReportLab "Site Inspection Report" (0.895 → 0.985), both 100% text within 1 pt.
  - Test document 0.886 → 0.922; W-9 0.803 → 0.812; Chrome 0.883 → 0.923. Every page improved except the test document's `/Rotate 90` page (see `DOCX_EXPORT.md`: a measurement artifact).
  - **Measured in Word:**
    - `positionV relativeFrom="paragraph"` counts from the paragraph's top including its space before;
    - `positionH relativeFrom="margin"` adds the offset to the left margin;
    - a rotated shape is positioned by its unrotated frame;
    - 270-degree text sits at the far end of a frame wider than the text;
    - cell shading paints over behind-text objects (such cells' fills become shapes);
    - Word's PDF export draws rotated text boxes as images.
  - **Typing above an object moves it with the text** (`test_word_objects_move_with_their_paragraph`).
  - **Changes from the plan:**
    - gradients are fallback pictures, not `a:gradFill`, because the extraction has no geometry or colour stops for shadings (`paint_kind` only);
    - fallback areas come from a pixel comparison, not from the extraction's boxes and clips: shadings have unbounded boxes, and Chrome's inferred clip scopes are wrong for some elements. A first version that pictured each leftover's area produced whole-page pictures duplicating every shape; it was replaced;
    - pictures are anchored, never inline.
  - **Open:**
    - fallback pictures and shapes do not grow with a table that grows around them;
    - objects inside table cells are anchored to body paragraphs, not to their cell;
    - the W-9 EIN boxes are still only partly framed.
- **M4 done (headers, footers, lists).** `running.py` finds text repeated at the same baseline (digits masked, within 1 pt; footers measured from the page bottom) on at least half the pages, in the top or bottom 12%. Each page's band (everything on those lines) becomes that section's header/footer part, with the objects inside its zone; pages whose parts differ only in the page number (and positions within 0.05 pt) share one part (Chrome: 14 of 15 headers), and pages without one reference an empty part (a section would inherit the previous one). Page numbers become `PAGE` (zero-padded `PAGE \# "00"`) and `NUMPAGES` fields. List items (a marker before text; numbered items need a neighbour in sequence in the same column) become `numbering.xml` lists.
  - Chrome: header and footer on 15 of 16 pages; insp: footer on all pages (its header stays in the body: no gap to the subtitle); W-9: header on pages 2-6 and 75 list items in 7 lists.
  - W-9 text within 1 pt 94.12% → 94.51%, SSIM 0.812 → 0.822 (page 2 +0.037). Every other document is unchanged (sub-pixel differences only).
  - **Measured in Word:**
    - the whole header/footer layer, text included, is drawn below the body's behind-text objects, so a band stays in the body when a body object or fallback picture covers its text;
    - a list paragraph must state its whole indent (`left` and `hanging`/`firstLine`), or the missing attribute comes from the list level;
    - with no hanging indent, the number's tab goes to the next tab stop, so a stop is written where the PDF's text starts (lists whose lines wrap back under the marker).
  - **Editing:** inserting an item renumbers the list, including its continuation on the next page (`test_word_list_item_inserted_renumbers`); a section that overflows repeats its header and footer with the updated page number (`test_word_overflow_repeats_header_and_footer`).
  - **Open:**
    - a line that starts with a marker-like token ("J. Smith …") always starts a new paragraph, even when it is then kept as text;
    - lists are single-level (nested lists become separate lists with their own indents).
- **M5 done (font conversion).** `fontconv.py` converts simple CFF programs (charstrings → quadratic TrueType glyphs, PDF advances) and Type3 fonts (filled-path CharProcs through the font matrix, read from the raw store) to TrueType; `fonts.py` repairs and embeds them as `<family> (PDF)`. Type3 subsets of one face are merged.
  - W-9: 94.51% → 98.43% within 1 pt, SSIM 0.822 → 0.939 (every page up). Chrome: 94.72% → 95.89%, found 1681 → 1684, SSIM 0.923 → 0.959 (every page up). Test 0.928, Skia 0.984, ReportLab 0.987 (all up, all 100% within 1 pt).
  - **Measured in Word:**
    - an embedded font is ignored (substituted) when its OS/2 code page ranges are 0 or its family name is over 31 characters;
    - a bold face with a weight class under 600 is used as regular and bolded synthetically;
    - an Office cloud font with the same family (Noto Sans) takes precedence over the embedded one, hence the "(PDF)" suffix;
    - the baseline of an exact-height line is at 0.8 of the line height for any font (the earlier "height − winDescent" rule only held for Arial at its natural line height), and heights are whole twips.
  - **Also fixed while measuring:** superscripts and footnote marks join their line (`w:position`); justified paragraphs get a wrap edge from the box edge, because Word measures them with natural spaces.
  - **Tests:** a synthetic page with a CFF font, a Type3 font and an unconvertible Type3 font (`test_docx_converts_cff_and_type3_fonts`, `test_word_renders_converted_fonts_in_place`, `test_converted_family_names_fit_windows_face_names`).
  - **Open:**
    - CID-keyed CFF and Type1 programs are still substituted (no sample to verify against);
    - Type3 procedures that stroke, transform or paint images are substituted;
    - converted fonts are subsets: typed characters the PDF did not use fall back to another font (the "(PDF)" name keeps an installed full font from taking over, which keeps the layout exact);
    - Chrome page 16 fine print (19 spans not found, all 5.3 pt);
    - W-9: 8 spans more than 1 pt off (header cell, line 3b, 4 single spans).
- **Changes from the plan below:**
  - styles, settings and fontTable are written by one module, `ooxml/parts.py`;
  - the API uses its own routes (`/docx`, `/docx/compare`, ...) rather than `reconstruct?engine=docx`, because the output is a .docx and its comparison is a Word render;
  - Word is driven through PowerShell COM, so no pywin32 dependency;
  - `measure.py` adds a text-placement metric and per-section page alignment (Word reports each section's start page), so overflow does not misalign later pages.

## Decisions

- **Approach 4, hybrid.** Text, tables, lists, headers and footers flow as normal Word content. Objects that genuinely float (logos, decorative shapes, rotated text) are anchored to their paragraph (`relativeFrom="paragraph"`), never to the page, so they move when the content above grows.
- **Text rewraps naturally.** We don't force a line break at each PDF line ending; Word rewraps paragraphs.
- **Pages stay aligned.** Each PDF page becomes a Word section with the same page size and margins and ends with a page break.
- **Hand-written OOXML.** The package is built with `lxml` + `zipfile` (WordprocessingML + DrawingML). python-docx is not used to generate it.
- **Equations later.** There is no equation (OMML) support yet. The block model has room for an `Equation` block, and `ooxml/math.py` will be added when needed.
- **Measured, not claimed.** Word (scripted on Windows) converts the .docx to PDF, and the existing comparison engine reports SSIM, % differing pixels and a heatmap.

## Inputs (same rule as the other engines)

- Only the extraction folder: `extraction.json`, `assets/` (fonts, images) and `raw/store/`.
- The Word engine never opens `original.pdf`. The test `test_docx_engine_never_reads_original` enforces this.
- Every layout decision is labelled `inferred`. Every fallback or substitution is recorded as a `Limitation`.

## Findings that shaped the plan

| Document | Text spans | Fonts | Graphics |
|---|---|---|---|
| Generated test doc | whole lines, no U+FFFD | TrueType, all tables present (cmap, OS/2, name, post) | rectangles, lines, ellipses |
| IRS W-9 | words and lines | CFF (Type1C): convert to TrueType before embedding | 132 lines and 30 rectangles, so table detection matters |
| Chrome report | words | all Type3, generic names (`Font4`) | 1,339 rectangles, 121 shadings, 329 images, soft masks |

Microsoft Word is installed and scriptable through COM, so it is the measurement renderer.

## Architecture

```
extraction folder only
        │
        ▼
1. Layout analysis   → block model (decisions tagged "inferred")
        │                Section · Paragraph · Run · Table · Row · Cell · Picture · AnchoredShape · (Equation)
        ▼
2. OOXML writer      → lxml + zipfile, one writer per block type
        ▼
3. Package           → reconstructed.docx + docx report (limitations, decisions)
        ▼
4. Measure           → Word → PDF → existing comparison engine
```

```
backend/app/docx/
  model.py        block model (dataclasses)
  layout.py       reading order, lines, paragraphs, columns
  tables.py       table detection from ruling lines, rectangles and fills
  floats.py       shapes, pictures, anchoring, cell fills under objects (M3)
  fallback.py     pictures of areas Word cannot draw, from the raw-store PDF (M3)
  running.py      running headers/footers and page-number fields (M4)
  fonts.py        font repair, conversion and embedding (.odttf)
  engine.py       orchestration and report
  ooxml/
    package.py    zip, [Content_Types].xml, relationships
    document.py   body: sections, paragraphs, runs, tables
    styles.py     styles.xml, docDefaults
    fonttable.py  fontTable.xml with embedded fonts
    settings.py   settings.xml
    drawing.py    DrawingML pictures, shapes and text boxes (wp:anchor)
    math.py       OMML (later)
```

## Layout analysis

1. **Pages.** One section per PDF page, with page size from the page boxes and margins from the content extents.
2. **Reading order.** Find columns from x-gaps, then sort top to bottom within each column. Paint order (`seqno`) is not reading order.
3. **Lines.** Group spans that share a baseline (origin y and direction).
4. **Paragraphs.** Start a new paragraph on a large vertical gap, an indent or alignment change, or a font or size change.
   - Line spacing = the baseline-to-baseline distance (`lineRule="exact"`).
   - Space before = the measured gap.
   - Left indent = the x offset from the margin.
   - First-line indent comes from the first line's x.
   - Alignment comes from the line extents.
5. **Tables.** Find grids of horizontal and vertical rules, rectangles and cell fills. Turn each into a `w:tbl` with column widths from the rule x-positions, `trHeight hRule="atLeast"` (rows grow with their content), and cell shading and borders (width, colour, dash) from the paths.
6. **Lists.** A bullet or number glyph followed by a hanging indent becomes a `numbering.xml` list.
7. **Headers and footers.** Text repeated at the same position on most pages.
8. **Rotated or vertical text.** A text box anchored to its paragraph.

## Writing each element

| Content | Word output |
|---|---|
| text spans | `w:r` with font, size (half-points), colour, and `w:spacing` matched to the PDF widths |
| paragraphs | `w:spacing` (exact line, before, after), `w:ind`, `w:tabs`, `w:jc` |
| tables | `w:tbl` with fixed layout, `w:tblGrid`, borders, `w:shd`, cell margins |
| images | inline pictures, or pictures anchored to their paragraph; soft masks merged into PNG alpha |
| simple shapes (rectangles, lines, ellipses) | `wps:wsp` anchored to the paragraph, or paragraph borders and shading |
| linear and radial gradients | DrawingML `a:gradFill` where possible |
| clips, blend modes, soft-mask shadows, complex art | fallback: that region rendered as a picture from the PDF regenerated from the raw store (never the original), anchored to its paragraph, recorded as a `Limitation` |

## Fonts

1. **TrueType.** Strip the `ABCDEF+` subset prefix, rebuild the cmap from the extracted glyph data (unicode → gid) where it is missing, and embed.
2. **CFF/Type1.** Convert the outlines to TrueType with fontTools (`cu2qu`), add cmap, OS/2, name, post and hmtx, and embed.
3. **Type3.** Convert the CharProc outlines into TrueType glyphs (done for procedures that only fill paths; others are substituted with a `Limitation`).
4. **Embedding.** Obfuscated `.odttf` files in `word/fonts/`, `w:embedRegular` with a `w:fontKey` in `fontTable.xml`, and `w:embedTrueTypeFonts` in the settings.
5. **Bold and italic.** Don't set `w:b`/`w:i` when the embedded face is already bold or italic, or Word adds a fake bold on top.
6. **Known limit.** Embedded subset fonts only contain the characters the PDF used. A newly typed character falls back to another font unless the full font is installed. This is reported as a limitation.

## Milestones (each measured with SSIM before moving on)

Each milestone ends with a snapshot (`backend/scripts/snapshot.py <label>`) and a comparison with the previous one (`--compare`), so it can be checked against the last milestone. Snapshots taken: `m1` (commit 6425ae7), `columns`, `m2` (retaken with the Skia and ReportLab samples added; same code), `m3`, `m4`, `m5`.

| # | Scope | Done when |
|---|---|---|
| M1 | package writer, sections, paragraphs and runs, embedded TrueType fonts, `engine=docx` API, download button, Word-based measurement | the test doc opens in Word, text matches, SSIM measured |
| M2 (done) | table detection and Word tables | W-9 grid becomes editable tables; adding a row reflows the page |
| M3 (done) | images, anchored shapes, gradients, picture fallback | the Chrome report's visuals are present and every fallback is listed |
| M4 (done) | lists, headers and footers (multiple columns done early, see Status) | corpus documents are structured correctly |
| M5 (done) | CFF → TrueType and Type3 → TrueType font conversion | W-9 and Chrome render in their original fonts |
| Later | equations (OMML) | none yet |

## Units

| Unit | Per point | Used for |
|---|---|---|
| twips (dxa) | 20 | page size, margins, indents, spacing, table widths |
| half-points | 2 | font size (`w:sz`) |
| EMU | 12 700 | DrawingML offsets and extents |
| eighths of a point | 8 | border width |
