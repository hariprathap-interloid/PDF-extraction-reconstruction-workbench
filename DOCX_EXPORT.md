# Word Export (.docx)

The workbench can build an editable Word document from the extraction of a PDF. The result is a normal flowing document: paragraphs rewrap when you edit them, and content moves down when something above it grows. It is laid out so that Word places the text where the PDF had it. The original PDF is never read; only the extraction directory is used.

Status: **milestone M5**: text as flowing paragraphs with embedded TrueType fonts (M1), columns, tables (M2), images, shapes and rotated text (M3), headers, footers and lists (M4), and CFF and Type3 fonts converted to TrueType (M5). See `DOCX_EXPORT_PLAN.md` for the full plan.

## How it works

- **Input** (`backend/app/docx/engine.py`): `extraction/extraction.json` and the fonts and images in `extraction/assets/`, read through the same asset reader as the PDF engines; for fallback pictures and Type3 glyph procedures also `extraction/raw/store/`. Every input is listed in the report.
- **Fonts** (`backend/app/docx/fonts.py`)
  - Extracted TrueType programs are repaired and embedded:
    - the Unicode cmap is rebuilt from the extracted glyph data (unicode → glyph id); PDF subsets usually have none;
    - names and style bits are normalised (family, Regular/Bold/Italic);
    - the program is stored obfuscated in `word/fonts/*.odttf` and registered in `fontTable.xml`.
  - **CFF programs are converted to TrueType** (`backend/app/docx/fontconv.py`, M5): each charstring is drawn into a TrueType glyph (cubic curves approximated by quadratics within 1 font unit), in the program's glyph order, with the advances the PDF drew. Then the program is repaired and embedded like a TrueType one.
  - **Type3 fonts are converted to TrueType** when their glyph procedures only fill paths (`m l c v y re h`, then `f`/`F`/`f*`, after `d0`/`d1`): each procedure is taken through the font matrix into an outline. The procedures are read from `raw/store/`. Type3 subsets of the same face (same descriptor family, weight, italic angle and pitch) are merged into one font as long as their glyphs agree; a subset whose glyphs differ gets a face of its own ("Noto Mono (PDF) 2").
  - A converted font is named `<family> (PDF)`. Under its own name a font installed on the reader's machine, or an Office cloud font (Word has Noto Sans), would be used instead, with other widths. The name is kept within 31 characters, the longest family name Word can select.
  - Converted fonts are marked editable (OS/2 `fsType` 8): CFF and Type3 programs carry no licence bits, and the PDF embedded them.
  - Fonts whose family is installed (Type3 Arial in the Chrome report) use the installed font.
  - Other fonts are substituted (Helvetica → Arial, Times → Times New Roman, otherwise by serif/monospace flags): CID-keyed CFF and Type1 programs (no sample to verify against), Type3 procedures that do more than fill paths (strokes, transforms, images), and fonts not embedded in the PDF. The report says why for each.
  - Run widths are fitted to the PDF with the metrics of the font Word will use.
  - Type3 fonts that the extractor could not link to a text span (name `Type3 (N 0 R)`) are matched to their font by object number.
- **Layout** (`backend/app/docx/layout.py`), all inferred from geometry:
  - Text spans are split into per-line fragments by glyph origin, because one span can continue across lines or columns.
  - **Columns and side-by-side blocks** (`backend/app/docx/regions.py`). The page is cut into horizontal strips of text, and vertical gutters (x-gaps at least the font size wide) are found in each strip. Consecutive strips that share a gutter form a band of regions. Each region is segmented again (up to 3 levels), so a column can hold its own side-by-side cards. A band is written as a borderless one-row layout table, one cell per region, and full-width text stays as plain paragraphs. In the editable file each column's text is in reading order and rewraps inside its own cell.
  - **Tables** (`backend/app/docx/tables.py`), detected before columns, from the vector paths:
    - Rules: stroked horizontal/vertical lines, the sides of stroked rectangles, and filled rectangles thinner than 2.5 pt (rules drawn as fills).
    - Cell fills: larger filled rectangles at 50% opacity or more. Fainter ones are shadows; page-sized ones are backgrounds. A translucent colour is blended with white.
    - Rules drawn as a thin gap between two fills, through which another colour shows, become rules of that colour. A thin empty strip along a table side (a card's edge or accent bar) becomes that side's border, at its visible width.
    - Rules and fills that touch, lie on one line, or are stacked row separators of the same extent form a grid. Rows come from the horizontal positions. Columns come from the vertical rules, or from the x-gaps of the text when only row rules are drawn.
    - A missing rule between two grid units merges them: `w:gridSpan` across, `w:vMerge` down. A gap row without any vertical rule keeps the column boundaries of the rows around it, so a cell can merge down through it.
    - A grid counts as a table only with at least 2 columns and text in at least 2 cells, or as one column of at least 2 text rows with a drawn rule between them. Underlines, accent bars, checkboxes and empty digit boxes stay shapes.
    - Written as a `w:tbl`:
      - fixed column widths;
      - rows `trHeight hRule="atLeast"`, so they grow with their content;
      - per-cell `tcBorders` (width, colour, dashes) and `shd`.
      - Number columns whose one-line cells share a right edge are right-aligned, so a longer value grows to the left.
    - Cell text is laid out like any other area. Word draws a row's top border on top of the row height and starts cell content inside the top and left borders, so heights and indents are compensated (measured).
  - Fragments on the same baseline form a line. A gap wider than the font size becomes a tab stop; a smaller gap becomes a space whose width is fitted to the gap.
  - Lines join into one paragraph only if the PDF broke them because of width, i.e. the next line's first word would not have fitted. Word then rewraps the paragraph at the same right edge, so the line breaks come out the same.
  - Smaller text next to a line, with its baseline within half an em (footnote marks, superscripts, subscripts), joins that line and is raised or lowered (`w:position`).
  - Vertical position: exact line pitch (baseline to baseline) plus space before. Word puts the baseline of an exact-height line at 0.8 of its height for any font (measured). Line height and space before are whole twips, so the layout continues from the rounded values.
  - Horizontal position: section margins, indents and tab stops.
  - Character and word spacing are carried by `w:spacing` on runs. Character spacing is fitted so the run's total width in Word equals the PDF's. That width decides where Word wraps. Because `w:spacing` is in whole twips, the rounding error is carried from one ~12-character run to the next instead of adding up along the line.
  - Each PDF page becomes one Word section with the same page size.
- **Floating objects** (`backend/app/docx/floats.py`, `ooxml/drawing.py`). Everything that is not text or a table floats behind the text (`behindDoc`, no wrapping), in the PDF's paint order (`relativeHeight`). Each object is anchored to the body paragraph whose top is the last one at or above the object (`positionV relativeFrom="paragraph"`, `positionH relativeFrom="margin"`), never to the page. So it moves when the text above it grows, and an object above the first paragraph (a header bar) hangs from it with a negative offset.
  - **Shapes.** Vector paths not used by a table become `wps:wsp` shapes with custom geometry (lines, curves, rectangles; subpaths are split where a segment does not start at the previous end). Fill and stroke keep their colour, opacity, width and dashes. A rectangle is cut to its clip. A white fill covering at least half the page is the page background and is skipped.
  - **Pictures.** Images become `pic:pic` pictures. A soft mask is merged into the PNG's alpha channel. A rectangular clip becomes a crop (`a:srcRect`) and mirroring becomes `flipH`/`flipV`. An image used on several pages is stored once.
  - **Rotated text** becomes a borderless text box. The glyph origins are taken into the text's own frame, laid out like normal text there (same run-width fitting), and the frame is rotated back. Word positions a rotated shape by its unrotated frame. The frame is exactly as wide as the text: with a wider frame Word moves 270-degree text to the far end (measured).
  - **Fallback pictures** (`backend/app/docx/fallback.py`). Some content has no native Word form here: shadings (gradients), images MuPDF could not tie to a resource, fills painted through a soft mask (Chrome's shadows), rotated images and partly clipped curves. The extraction does not always say where these paint: a shading's box is unbounded, and clip scopes are inferred and wrong for some Chrome elements. So the missing area is found by comparison, on pages that have such elements:
    - A: the page regenerated by the raw engine from `raw/store/` (never the original), with all text removed, because the text is written as Word text.
    - B: a render of what the export writes natively (its shapes and pictures, and the paths its tables are built from), from the same geometry.
    - Pixels where A differs from B by more than 12/255 and A is not white, minus hairlines thinner than about 2.4 pt (anti-aliased edges, sub-point placement differences), are cut into areas. Each area becomes a transparent picture holding only those pixels of A, placed above the shapes and behind the text. A picture therefore never repeats or covers a written object, so editing leaves no stale copies behind.
    - Reported as limitations: the elements per reason, and the number of pictures. They are not editable, and they move with their paragraph but do not grow with a table around them.
    - A first version pictured each leftover's own area. On Chrome that made whole-page pictures: unbounded shadings, merged with everything they overlapped, duplicated every shape and table below them. It was replaced before the m3 snapshot.
  - **Objects on shaded cells.** Word paints table cell shading over objects behind the text. So when an object (a pill, a checkbox) sits inside a shaded cell, that cell's fill is written as a rectangle shape just below the object instead of `w:shd`. The cell keeps its text and borders.
  - Shadows that Chrome paints as a faint fill through a soft mask (the mask image has the same box) are not written as shapes. Their visible part comes out in the fallback pictures, except the outer edge, which is fainter than the threshold.
- **Headers and footers** (`backend/app/docx/running.py`). Text that repeats at the same place on most pages becomes the section's Word header or footer, so it repeats on the pages Word adds when a section overflows.
  - Found from text alone: the same text (digits ignored) and size on the same baseline (within 1 pt; footers measured from the page bottom) on at least half the pages (and at least 2), in the top or bottom 12% of the page. On each page, everything on those lines belongs to the band, so per-page text next to the page number (a chapter name) goes with it.
  - A band moves to the header/footer only where it is clear of the body: a gap of at least 4 pt to the body text and tables, no body object or fallback picture over its text (Word draws the whole header/footer layer below the body's objects, measured), and a header that ends above the body's top margin. Otherwise it stays in the body, and the report says why.
  - Shapes and pictures inside the band's zone (up to halfway to the body) go into the header/footer with it.
  - Page numbers become fields: digits that change from page to page and equal the page number become `PAGE` (with the PDF's zero padding, `PAGE \# "00"`); a constant equal to the page count, in a span with a page number, becomes `NUMPAGES`. Word updates them, so a page Word adds is numbered too.
  - Pages whose header or footer differs only in the page number share one part, so editing it once changes every page that uses it. Positions may differ by up to 0.05 pt, because the same shape lands a few EMU apart on different pages. Chrome: 14 of its 15 headers share one part; its footers differ per chapter. A page without a header gets an empty one (a Word section would otherwise inherit the previous section's).
- **Lists.** A line that starts with a marker (a bullet character, `1.`, `a)`, `(iv)`, ...) followed by text becomes a Word list item (`numbering.xml`). Word draws the marker, so inserting an item renumbers the rest.
  - The marker is split from its text without moving anything. The paragraph's indents place the marker where the PDF has it. The text starts at the hanging indent; when the item's lines wrap back under the marker, it starts at a tab stop instead.
  - A numbered item continues the most recent list of the same look whose last number is one less, so a list that goes on after a page break stays one list; otherwise a new list starts at the item's own number.
  - Initials and inline notes look like markers too ("R. Okafor", "(a) Year-to-date"). So a numbered or lettered item needs a neighbour in the same column with the previous or next number, and dashes, middle dots and unmapped glyphs need a second item of the same look. Anything else stays literal text.
- **Package** (`backend/app/docx/ooxml/`): `document.xml`, header and footer parts, `numbering.xml`, `styles.xml`, `settings.xml`, `fontTable.xml`, relationships and content types, written with lxml + zipfile in WordprocessingML schema order.

## Template mapping (API fields)

The **Template Mapping** step turns the export into a template that a backend fills with API data. The workbench produces the tagged `.docx` and the API JSON; filling is done by your backend.

- **Mapping.** Click the text on the page that comes from the API (or use *Map to API field* on a text element in the Inspector). A *text* field is one or more text elements; a *table row* field takes one cell of a sample row per column. Saved as `data/<id>/mapping.json` (user input, kept when the document is re-extracted; ids that no longer exist are reported).
- **Template.** *Build tagged template* rebuilds the `.docx` with the mapping: mapped text becomes content controls (`w:sdt`, rich text) tagged with the field key, keeping the PDF's text, so the template looks like the PDF. A table row field wraps its row in a control tagged with the field key; its cells are tagged `<field>.<column>`. Without a mapping the export is unchanged.
- **API JSON** (`GET /api/pdf/{id}/mapping/api-json`, also a download): every field with its tag, pages and box, the PDF's text as the example value, an example payload, a JSON Schema, and notes on how to fill the controls (keep the first run's formatting without its fitted `w:spacing`; copy the tagged row per array item).
- **Checked in Word** (`test_word_template_controls_fill_and_reflow`): Word finds each control by tag, the template places every span where the PDF has it, and a long value put into a control rewraps and moves the text below down.
- **Limits.** Selection is by whole extracted text spans: a label and a value drawn as one span cannot be split. Images are not fields yet. Cards, fallback pictures and fixed line heights do not grow with longer values yet (see the adaptive-objects plan).

### Mock API data, filling and the Word preview

The mapping step can also fill the template itself, from sample API responses, and show the result as Word lays it out.

- **Mock sources.** Each `backend/mocks/<id>.json` is the sample response of one GET API, with an optional `<id>.schema.json` (its `title` and `description` are shown). Set `WORKBENCH_MOCK_DIR` to use another folder. Included: `commercial_evaluation` (copied from the mapping wizard project) and `test_document` (for `samples/test_document.pdf`). Pick one with *Mock API data*. It is saved in the mapping as `source`.
- **Bindings.** A text field has a `path` into the data (`property.address.street`, `rent_roll[0].unit`) or a pattern (`{address.city}, {address.state}`), and a `format`:
  - text;
  - number, number1, number2 (1,310);
  - currency, currency2 ($1,310);
  - percent, percent1, percent2 (a share: 0.12 is 12%);
  - date (June 4, 2026), date_short (06/04/2026), date_us (6/4/2026).

  A table row field binds to an array of objects, and each column has a path inside one item. *Other sample rows in the PDF* lists the text of the PDF's other rows: they are tagged `<field>:pdf-row` and removed when the field is filled with an array. Path inputs offer the data's paths, and show the value they resolve to.
- **Suggest.** Every value of the data, written in every format, is matched against whole text spans of the page.
  - *Text fields:* a match becomes a suggested field. Values under 3 characters and bare 1–3 digit numbers are not matched on their own.
  - *Table rows:* an array becomes a suggested row when at least 2 distinctive values of one item lie on one visual line (spans whose baselines are within 1.5 pt). Zero values are not used here (0, 0%, $0 match too much by chance).
    - Item/line pairs are assigned best match first: each item gets its own line and each cell one column, so items with equal values don't take each other's rows.
    - The best-matched row becomes the sample. The item's other values, short ones included, are then matched in that line.
  - *Other sample rows:* the PDF's other rows of that table are found geometrically. Lines above and below the sample, within its width and in its text style, whose text lines up with (or a single span covers) at least 2 of its columns. The walk stops at:
    - a gap wider than 2.5 row pitches;
    - a line in another style (a header);
    - a first column of another kind (an "Avg" row under numbers);
    - a line holding a distinctive value the data gives outside the array (a total).
  - Each table suggestion says when the data has a different number of items than the PDF has rows. Suggestions skip elements already mapped. Review them before adding: a coincidental match is possible, and other sample rows show with dashed outlines on the page.
- **Fill** (`POST /api/pdf/{id}/docx/fill?source=`; or POST the API's own response as the JSON body). It rebuilds the template when the mapping changed since it was built, then writes `filled.docx`.
  - *Text controls:* each gets its value. A value equal to the template's text is left as built. Text the PDF sets in capitals gets the value in capitals.
  - *Table rows:* the row is copied once per item, each copy in its own row control. Cells outside the mapped columns are left empty in the written rows, so the PDF's sample values are not repeated as data, and the report says so. The PDF's other sample rows are removed.
  - *Missing values:* a path that is missing or null keeps the PDF's text and is reported as missing. A path to an object or array is reported too; it is never written as JSON.
  - The filled document keeps its content controls, so it is still a template.
  - The fill report (`fill_report.json`) lists each tag's path, status and value, rows written and removed, and the characters the PDF's embedded font subsets do not have (Word draws those in a fallback font).
- **Preview.** *Fill with mock data & preview* fills, then renders the filled document with Microsoft Word (`POST .../docx/fill/render`, `filled_render.pdf`). The Word pages replace the page view while the Preview tab is open.
- **Edit.** *Filled .docx* downloads it. *Open in Word* (Windows, local workbench only) copies it to `data/<id>/word_edits/` and opens the copy in Word, so filling again does not touch your edits.
- **Limits.**
  - Values longer than the PDF's push the following text down. Cards, boxes, fallback pictures and fixed line heights keep their size, so text can run past them. More rows than the PDF had can add pages.
  - Columns of a table row that are not bound stay empty in the written rows.
  - A summary row in the data rows' style, without a value the data gives elsewhere (e.g. "Concluded Cap Rate 7.00%"), can be taken for a data row. Check the dashed rows.
  - Measured on the commercial evaluation report: the mock fills 7 tables (48 rows; 41 PDF sample texts removed). The Word render has 17 pages for the PDF's 16 (the pro forma has one more line than the PDF).
  - Images (`photos`) and arrays of plain values are not bindable yet.

## Measuring it

The **Measure** step (`POST /api/pdf/{id}/docx/compare`) has Microsoft Word open the .docx and export it to PDF (COM through PowerShell). The comparison engine then measures that render against the original:

- **SSIM, % differing pixels and a heatmap**, per page. This includes graphics the Word export does not write yet. PDF page *i* is compared with the first Word page of section *i*; Word reports where each section starts.
- **Overflow**: Word pages in total, and how many sections ran onto extra pages.
- **Text placement**: for every extracted horizontal text span, how far Word placed its first glyph from where the PDF had it.

## Measured results (M5: converted fonts)

Each PDF page is compared with the first Word page of its section. A section that runs onto extra Word pages is reported as overflow, so a single overflow does not misalign every later page.

| Document | Text within 1 pt | Sections overflowing | Mean SSIM (min) |
|---|---|---|---|
| Generated test document (2 pp) | 100% (35/35) | 0 of 2 | 0.928 (0.884) |
| IRS W-9 (6 pp, CFF fonts converted) | 98.4% (510/510 spans found) | 0 of 6 | 0.939 (0.901) |
| Chrome report (16 pp, Type3 fonts converted) | 95.9% (1684/1703 spans found) | 0 of 16 | 0.959 (0.835) |
| Skia "Equipment Inspection Report" (1 p: header bar, logo, rounded callout, tables) | 100% (48/48) | 0 of 1 | 0.984 |
| ReportLab "Site Inspection Report" (3 pp: header bars, logo and photos with soft masks, checkboxes, rotated text) | 100% (86/86) | 0 of 3 | 0.987 (0.984) |

How the numbers moved (milestone snapshots, `backend/scripts/snapshot.py`):

| Document | M1 | Column detection | M2 tables | M3 floating objects | M4 headers, footers, lists | M5 fonts |
|---|---|---|---|---|---|---|
| W-9 text within 1 pt | 12% (5 of 6 sections overflowing) | 92% (none) | 94% | 94.1% | 94.5% | 98.4% |
| Chrome text within 1 pt | 70% (2 of 16 overflowing) | 88% (none) | 95% | 94.5% | 94.7% | 95.9% |
| Test document SSIM | 0.873 | 0.868 | 0.886 | 0.922 | 0.922 | 0.928 |
| W-9 SSIM | 0.458 | 0.775 | 0.803 | 0.812 | 0.822 | 0.939 |
| Chrome SSIM | 0.828 | 0.854 | 0.883 | 0.923 | 0.923 | 0.959 |
| Skia report SSIM | | | 0.906 | 0.975 | 0.975 | 0.984 |
| ReportLab report SSIM | | | 0.895 | 0.985 | 0.985 | 0.987 |

- **M5:**
  - W-9: its 6 CFF fonts (Helvetica Neue LT Std in 4 styles, Helvetica Neue Black Condensed, ITC Franklin Gothic) are converted and embedded; every visible glyph in Word's render comes from them. SSIM went up on every page (0.751-0.916 → 0.901-0.962).
  - Chrome: 37 Type3 fonts become 5 converted faces (Noto Sans regular, bold and italic; Noto Mono in two faces: in 3 of its 12 subsets every outline is about 1.5% of an em thicker, probably Chrome's synthetic bold of a face whose descriptor still says weight 400) plus installed Arial for the 4 Arial subsets. Every page went up (mean 0.923 → 0.959).
  - The other documents went up too, from the line-height fixes found while measuring (0.8 baseline rule, whole-twip advance, superscripts on their line, justified wrap edge).
  - Four reasons Word silently ignored a converted font were found and fixed: OS/2 code page ranges of 0, a family name over 31 characters, a bold face with a regular weight class (Word bolded the regular face instead), and a same-named Office cloud font.
- **M4:**
  - Chrome: header and footer on 15 of 16 pages (the cover has none), with `PAGE 02 / 16` as `PAGE \# "00"` and `NUMPAGES` fields. ReportLab report: the "Page N of 3" footer on all pages. Its repeated subtitle stays in the body, because it sits right under each page's title. W-9: the "Form W-9 (Rev. 3-2024)" header with the page number on pages 2 to 6.
  - W-9: 36 bulleted and 39 numbered items in 7 lists. Page 2 SSIM 0.757 → 0.795, from list text that now starts where the PDF has it.
  - Nothing else moved: the remaining SSIM changes are sub-pixel (a one-pixel shift of a footer page number, anti-aliased edges).
  - The test document's footer stays in the body on its rotated page 2: a body object lies over it there.

- **M3:**
  - Every page of every document went up from M2, except page 2 of the test document (0.919 → 0.884). That page is stored landscape with `/Rotate 90`. The comparison renders the original as displayed (rotated), while Word lays the section out unrotated (a reported limitation). M2 had only text there; the graphics M3 adds are placed correctly in unrotated space, so they differ more from the rotated render. The picture's orientation was checked corner by corner.
  - Chrome: 461 shapes; 18 cell fills moved behind the pills and placeholders on them; 186 unresolved images, 121 shadings and 143 soft-masked fills are not native, and what they add is in 130 fallback pictures (about 15% of the page area on average).
  - Typing a long borrower name into Chrome's page-1 client table in Word: the field wraps, the cards below move, and no stale borders or fills stay behind.
  - Rotated text lands within 0.13 pt (ReportLab report, W-9 side text).


- Column detection alone took Chrome from 70% to 68%. Matching its unlinked Type3 fonts to the right font (so runs are fitted with the metrics Word uses) took it to 88%.
- **M2 found 1 table on the test document, 7 on the W-9 and 55 on the Chrome report.**
- No page's SSIM went down from column detection to M2. A first M2 version lost 0.027 on Chrome page 2. Its rules were drawn 1.4 pt low: row positions were averaged between a rule and the fill edges next to it, and Word draws a top border below the row edge where the PDF centres the rule on its line. Rows now snap to the drawn rule and are shifted up by half the border width (page 2: 0.906).

- **Text.** On the test document Word places every span where the PDF has it. A synthetic two-column page (`test_docx_columns_become_layout_table`, `test_word_renders_columns_in_place`) checks that each column becomes its own cell, in reading order, and stays on one page.
- **W-9.** Its two-column pages are now one layout table per band. 8 of its 510 spans are more than 1 pt off: the two lines under "Form W-9" in its header cell (3.7 pt low; the header cell's large font is a known gap), line 3b on page 1 (1.8 pt right), and 4 single spans on pages 4 to 6 (2.5 to 4 pt). The last 4 have not been examined individually.
- **Chrome report.** Type3 fonts are converted (M5). The 19 spans not found are all 5.3 pt fine print on page 16: Word renders them, but the nearest match of each is 50 to 150 pt from where the PDF has it. Every other Chrome span more than 1 pt off is on page 16 too.
- **Tables.** Several things are checked by tests:
  - The test document's table (header fill, striped rows, borders, right-aligned numbers) comes out with every span within 0.24 pt.
  - A synthetic ruled table is written with the right grid, a merged cell, borders and header fill, and Word draws its rules at the PDF's positions (`test_docx_ruled_table_becomes_word_table`, `test_word_renders_ruled_table_in_place`).
  - Adding a row to it in Word the way a user does (cursor in a row, *Insert Rows Below*) moves the text below down by one row, and the new row is ruled like the others (`test_word_table_row_added_reflows_page`).
  - Checked on the real tables too: inserting a row in the W-9 form table moves the content below down 24 pt, and so does typing a long text into its *Business name* field (24.7 pt). Adding a row to Chrome's NOI table moves it 28.5 pt.
  - Word's scripting interface refuses `Rows.Item(n)` on tables with vertically merged cells, like the W-9 form. This is an API restriction; the editing commands work.
- **W-9.** The form grid is a Word table with merged cells (fields, the Part I/II bars, the SSN boxes). Known gaps:
  - The EIN digit boxes are only partly framed.
  - Checkboxes, the rotated side text and the "Form W-9" header cell (large font, about 4 pt low inside its cell) are not right yet.
- **Headers, footers and lists** (tests on a synthetic 3-page document):
  - Word places every span, header and footer text included, where the PDF has it, and numbers the pages "Page N of 3" (`test_word_renders_running_text_and_lists_in_place`).
  - Pressing Enter after a numbered item and typing a new one renumbers the items after it, including those continued on the next page (`test_word_list_item_inserted_renumbers`).
  - Typing enough text to push a section onto a new page repeats the header and footer there, with the page numbers updated (`test_word_overflow_repeats_header_and_footer`).
- **Floating objects** (tests on a synthetic page with a header bar, rounded card, soft-masked photo, rotated note and a pill in a shaded cell):
  - In Word's render, the bar, card, pill and photo are within 1 to 1.5 pt of the PDF, and the rotated note within 1 pt (`test_word_renders_floating_objects_in_place`).
  - Typing more words into the paragraph above the card moves the card, the photo and the text below down by the same amount (`test_word_objects_move_with_their_paragraph`).
  - Word's PDF export draws a rotated text box as an image, with the text on top. In the document it is normal editable text.
- **Remaining SSIM differences** are mostly fallback-picture edges, the left-out shadows, and the W-9's form details (checkboxes, EIN boxes).
- **Converted fonts** (tests on a synthetic page with a CFF font, a Type3 font and a Type3 font whose procedures nest a transform): both convertible fonts are embedded with the PDF's advances and outlines, the third is substituted with the reason in the report and its text kept (`test_docx_converts_cff_and_type3_fonts`); Word draws the converted text with the embedded faces, all within 1 pt (`test_word_renders_converted_fonts_in_place`).
- **Embedding verified.** With unique family names that are not installed anywhere, Word renders the text with the embedded fonts (`___WRD_EMBED_SUB_*`), with 100% of text within 1 pt (`test_word_uses_embedded_fonts`).

## Limitations (reported in the export report)

- Shadings, unresolved images, soft-masked fills, rotated images and partly clipped curves are not written as Word objects (counted per reason). What they add to the page is in fallback pictures, which are not editable and do not grow with a table around them. The faintest differences (under 12/255, such as the outer edge of soft shadows) are left out.
- Pages with `/Rotate` are laid out unrotated, because Word pages cannot be rotated.
- Running header/footer text that is not clear of the body stays in the body, per page and with the reason. It does not repeat on pages Word adds.
- Lists are single-level: an indented sub-list becomes a separate list with its own indent. A line that starts with a marker-like token always starts a new paragraph, even when it is then kept as text.
- Text whose lines still overlap after column detection is placed below each other and counted (`overlapping-paragraphs`).
- CID-keyed CFF and Type1 programs are substituted (not verified on a sample). Type3 fonts whose procedures do more than fill paths are substituted.
- Embedded fonts are the PDF's subsets: newly typed characters the PDF did not use fall back to another font. A converted font has its own family name (`… (PDF)`), so an installed full font does not take over either: the layout stays exact, at the cost of that fallback.

## Running it

- **UI:** run `run.bat`, upload and extract a PDF, open **Word Export**, then **Generate Word document**, then **Measure** and download the `.docx`.
- **API:**
  - `POST /api/pdf/{id}/docx` builds it;
  - `GET /api/pdf/{id}/docx/download` downloads it;
  - `POST /api/pdf/{id}/docx/compare` measures it (needs Word);
  - `GET /api/pdf/{id}/docx/report`, `GET /api/pdf/{id}/docx/comparison` and `GET /api/pdf/{id}/docx/rendered` return the report, the comparison and Word's PDF.
- **Command line:** `backend/.venv/Scripts/python backend/scripts/pipeline.py input.pdf work_dir --engine=docx` extracts, builds the .docx, renders it with Word, and prints text placement and SSIM per page.
