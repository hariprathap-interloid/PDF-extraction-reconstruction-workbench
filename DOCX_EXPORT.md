# Word Export (.docx)

The workbench can build an editable Word document from the extraction of a PDF. The result is a normal flowing document: paragraphs rewrap when you edit them, and content moves down when something above it grows. It is laid out so that Word places the text where the PDF had it. The original PDF is never read; only the extraction directory is used.

Status: **milestone M1** (text as flowing paragraphs, embedded TrueType fonts). See `DOCX_EXPORT_PLAN.md` for the full plan.

## How it works

- **Input** (`backend/app/docx/engine.py`): `extraction/extraction.json` and the font files in `extraction/assets/`, read through the same asset reader as the PDF engines. Every file read is listed in the report.
- **Fonts** (`backend/app/docx/fonts.py`)
  - Extracted TrueType programs are repaired and embedded:
    - the Unicode cmap is rebuilt from the extracted glyph data (unicode → glyph id); PDF subsets usually have none;
    - names and style bits are normalised (family, Regular/Bold/Italic);
    - the program is stored obfuscated in `word/fonts/*.odttf` and registered in `fontTable.xml`.
  - Other fonts are substituted (Helvetica → Arial, Times → Times New Roman, otherwise by serif/monospace flags):
    - CFF/Type1 programs (TrueType conversion is planned, M5);
    - Type3 fonts;
    - fonts not embedded in the PDF.
  - Run widths are fitted to the PDF with the substitute's own metrics.
  - Type3 fonts that the extractor could not link to a text span (name `Type3 (N 0 R)`) are matched to their font by object number.
- **Layout** (`backend/app/docx/layout.py`), all inferred from geometry:
  - Text spans are split into per-line fragments by glyph origin, because one span can continue across lines or columns.
  - **Columns and side-by-side blocks** (`backend/app/docx/regions.py`). The page is cut into horizontal strips of text, and vertical gutters (x-gaps at least the font size wide) are found in each strip. Consecutive strips that share a gutter form a band of regions. Each region is segmented again (up to 3 levels), so a column can hold its own side-by-side cards. A band is written as a borderless one-row layout table, one cell per region, and full-width text stays as plain paragraphs. In the editable file each column's text is in reading order and rewraps inside its own cell.
  - Fragments on the same baseline form a line. A gap wider than the font size becomes a tab stop; a smaller gap becomes a space whose width is fitted to the gap.
  - Lines join into one paragraph only if the PDF broke them because of width, i.e. the next line's first word would not have fitted. Word then rewraps the paragraph at the same right edge, so the line breaks come out the same.
  - Vertical position: exact line pitch (baseline to baseline) plus space before.
  - Horizontal position: section margins, indents and tab stops.
  - Character and word spacing are carried by `w:spacing` on runs. Character spacing is fitted so the run's total width in Word equals the PDF's. That width decides where Word wraps. Because `w:spacing` is in whole twips, the rounding error is carried from one ~12-character run to the next instead of adding up along the line.
  - Each PDF page becomes one Word section with the same page size.
- **Package** (`backend/app/docx/ooxml/`): `document.xml`, `styles.xml`, `settings.xml`, `fontTable.xml`, relationships and content types, written with lxml + zipfile in WordprocessingML schema order.

## Measuring it

The **Measure** step (`POST /api/pdf/{id}/docx/compare`) has Microsoft Word open the .docx and export it to PDF (COM through PowerShell). The comparison engine then measures that render against the original:

- **SSIM, % differing pixels and a heatmap**, per page. This includes graphics the Word export does not write yet. PDF page *i* is compared with the first Word page of section *i*; Word reports where each section starts.
- **Overflow**: Word pages in total, and how many sections ran onto extra pages.
- **Text placement**: for every extracted horizontal text span, how far Word placed its first glyph from where the PDF had it.

## Measured results (M1 + column detection)

Each PDF page is compared with the first Word page of its section. A section that runs onto extra Word pages is reported as overflow, so a single overflow does not misalign every later page.

| Document | Text within 1 pt | Sections overflowing | Mean SSIM (min) |
|---|---|---|---|
| Generated test document (2 pp) | 100% (35/35; max offset 0.13 pt x, 0.24 pt y) | 0 of 2 | 0.868 (0.817) |
| IRS W-9 (6 pp, CFF fonts substituted) | 92% (510/510 spans found) | 0 of 6 | 0.775 (0.714) |
| Chrome report (16 pp, Type3 fonts substituted) | 88% (1681/1703 spans found) | 0 of 16 | 0.854 (0.771) |

How the numbers moved:
- Column detection: W-9 from 12% (5 of 6 sections overflowing) to 92% (none), and Chrome from 70% (2 of 16 overflowing) to 68% (none).
- Matching unlinked Type3 fonts to their font, so runs are fitted with the metrics Word actually uses: Chrome from 68% to 88%.

- **Text.** On the test document Word places every span where the PDF has it. A synthetic two-column page (`test_docx_columns_become_layout_table`, `test_word_renders_columns_in_place`) checks that each column becomes its own cell, in reading order, and stays on one page.
- **W-9.** Its two-column pages are now one layout table per band. The remaining offsets are probably mostly from substituted fonts: a line that comes out slightly wider or narrower in Word can move one word to the other line. Each of these cases has not been checked.
- **Chrome report.** Type3 fonts are substituted (Arial, or Courier New where the font is declared fixed-pitch). The 22 spans not found are all 5.3 pt fine print on page 16: Word renders them, but 56 to 153 pt from where the PDF has them.
- **SSIM.** It is low everywhere because tables, shapes, images and fills are not written yet. On the test document the title and table header are white text whose dark background is not drawn yet (reported as a limitation).
- **Embedding verified.** With unique family names that are not installed anywhere, Word renders the text with the embedded fonts (`___WRD_EMBED_SUB_*`), with 100% of text within 1 pt (`test_word_uses_embedded_fonts`).

## Not written yet (reported as limitations)

- Vector graphics, table borders and fills, images, gradients (M2/M3).
- Rotated text (M3). Pages with `/Rotate` are laid out unrotated, because Word pages cannot be rotated.
- Text whose lines still overlap after column detection is placed below each other and counted (`overlapping-paragraphs`).
- CFF and Type3 fonts are substituted (M5).
- Embedded fonts are the PDF's subsets: newly typed characters the PDF did not use fall back to another font unless the full font is installed.

## Running it

- **UI:** run `run.bat`, upload and extract a PDF, open **Word Export**, then **Generate Word document**, then **Measure** and download the `.docx`.
- **API:**
  - `POST /api/pdf/{id}/docx` builds it;
  - `GET /api/pdf/{id}/docx/download` downloads it;
  - `POST /api/pdf/{id}/docx/compare` measures it (needs Word);
  - `GET /api/pdf/{id}/docx/report`, `GET /api/pdf/{id}/docx/comparison` and `GET /api/pdf/{id}/docx/rendered` return the report, the comparison and Word's PDF.
- **Command line:** `backend/.venv/Scripts/python backend/scripts/pipeline.py input.pdf work_dir --engine=docx` extracts, builds the .docx, renders it with Word, and prints text placement and SSIM per page.
