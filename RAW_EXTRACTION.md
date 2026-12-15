# Raw Extraction & Regeneration

The workbench regenerates a PDF from a raw extraction of the original document. Extraction pulls out every PDF object each page needs, exactly as the PDF stores it, without interpreting or converting anything. That raw store is the only input to the regeneration engine, which writes a brand-new PDF file from it. Nothing passes through an intermediate model, so no drawing or font data is lost in conversion. On every document tested, the regenerated PDF renders pixel-identical to the original.

## How it works

- **Extraction (`backend/app/extraction/raw_store.py`)**
  - Opens the uploaded PDF with pikepdf and walks every page.
  - Saves each page's attributes (MediaBox, CropBox, Bleed/Trim/ArtBox, Rotate, UserUnit, transparency Group), resolving inherited values.
  - Saves each page's content stream, decoded, with all parts joined into one file.
  - Collects every indirect object reachable from the page resources and saves it unchanged:
    - fonts: TrueType, CFF, Type1 and Type3, with their programs, encodings and widths;
    - images and their soft masks;
    - Form XObjects;
    - shadings and gradients;
    - tiling and shading patterns;
    - graphics states, including soft masks, blend modes and transparency;
    - colour spaces (ICC, Separation, DeviceN, Indexed);
    - optional-content layers.
  - Writes each object in exact PDF syntax (pikepdf `unparse`) and keeps references as `N G R`, so the links between objects stay intact.
  - Keeps stream data in its original encoding (Flate, DCT, etc.), so nothing is re-compressed or altered.
  - Never follows links back into the page tree or document structure (`/Parent`, `/Annots`, structure tree), so only page content is captured.

- **Raw store layout (`extraction/raw/store/`)**
  - `manifest`: index of pages (attributes, /Resources, content file) and of stored objects.
  - `content/page-N.bin`: decoded page content streams.
  - `objects/N_G.obj`: the object dictionary or array in PDF syntax.
  - `objects/N_G.bin`: the raw stream data for stream objects.

- **Regeneration (`backend/app/reconstruction/raw_engine.py`)**
  - Receives only the extraction folder. The original PDF is never passed in or opened.
  - Writes a new PDF file byte by byte:
    - the header;
    - every stored object under its original number, so existing references remain valid;
    - new content streams built from the stored page content;
    - new page objects carrying the stored attributes and resources;
    - a new page tree and catalog (with optional-content properties when present);
    - a new cross-reference table and trailer.
  - Re-reads the file with qpdf (pikepdf) to validate and normalise it, then saves it compressed with object streams. Any qpdf warnings are reported as limitations.
  - Records every file it read, so the report shows exactly which raw-store inputs produced the PDF.

## Guarantees

- **Independence.** The test `test_raw_engine_never_reads_original` copies only the raw store, deletes the original and blocks every attempt to open a PDF file. Regeneration still succeeds, with correct page count, rotation and text.
- **Fidelity.** Fonts (including Type3), gradients, patterns, soft-mask shadows, blend modes and colour spaces come through exactly as extracted.
- **Measured, not claimed.** The Comparison step renders both PDFs with the same renderer at the same DPI and reports SSIM, the percentage of differing pixels, mean and max pixel difference, and page-size differences.

## Measured results (110 DPI, pixel-difference threshold 32)

| Document | Characteristics | SSIM |
|---|---|---|
| Generated test document (2 pp) | embedded TrueType, base-14 font, clip, PNG with alpha, JPEG, rotated page | 1.0000 |
| IRS form W-9 (6 pp) | CFF font subsets, clips, form fields | 1.0000 every page |
| Inspection report (3 pp) | base-14 fonts, images | 1.0000 |
| Chrome-printed report (16 pp) | Type3 fonts, gradients, soft-mask drop shadows | 1.0000 every page, 0% differing pixels |

## Not carried over (reported in the UI as limitations)

- Annotations and interactive form fields. The page appearance is unaffected when fields are empty.
- The tagged-PDF structure tree used for accessibility.
- Bookmarks/outlines and XMP document metadata.

## Running it

- **UI:** run `run.bat`, upload a PDF, run **Extraction**, then **Generate PDF** in *Regenerated Preview* (Raw is the default engine), then **Run comparison**.
- **API:** `POST /api/pdf/{id}/extract`, then `POST /api/pdf/{id}/reconstruct` (raw by default), then `POST /api/pdf/{id}/compare`.
- **Command line:** `backend/.venv/Scripts/python backend/scripts/pipeline.py input.pdf work_dir` extracts, regenerates and prints SSIM per page.
