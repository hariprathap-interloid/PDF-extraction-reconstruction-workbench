
# Project: PDF Extraction & Reconstruction Workbench

## 1. Objective

Build a functional prototype application that extracts the visual and structural information from an uploaded digitally generated PDF and uses the extracted information to regenerate a new PDF that visually matches the original as closely as possible.

**Core requirement:** The regenerated PDF must be generated from extracted PDF data and resources, not by embedding the original PDF pages as background images or simply returning the original file.

The original PDF should only be used as a reference for visual comparison.

## 2. Technology Stack

### Frontend

- React
- TypeScript
- Vite
- Tailwind CSS
- shadcn/ui
- Lucide icons
- PDF.js for PDF preview

### Backend

- Python
- FastAPI
- PyMuPDF for PDF inspection, text, fonts, coordinates, images, drawings and rendering.
- pikepdf for low-level PDF objects, content streams and resource inspection.
- Pillow for image processing.
- OpenCV for visual comparison.
- FontTools for font inspection.
- ReportLab only when independent PDF drawing is required.

Use only the libraries needed for each operation. Avoid redundant extraction implementations.

## 3. Application Workflow

Implement the following workflow:

### Step 1: Upload PDF

- Allow uploading a digitally generated PDF.
- Validate the file format.
- Display file name, size, page count and page dimensions.
- Reject scanned/image-only PDFs for this prototype or clearly flag them as unsupported.

### Step 2: PDF Extraction

Extract the available information from every page.

**Text information**

- Text content.
- Font family and font size.
- Font weight and style where detectable.
- Text color.
- Character and word spacing where available.
- Text bounding boxes.
- Text transformation and positioning.

**Graphics and shapes**

- Lines.
- Rectangles.
- Rounded rectangle paths.
- Vector paths and Bézier curves.
- Fill colors.
- Stroke colors.
- Stroke widths.
- Transparency.
- Clipping paths.
- Drawing order.

**Images**

- Extract embedded images.
- Preserve image dimensions and placement.
- Preserve image transformations where possible.

**Page information**

- Page width and height.
- Page rotation.
- Page boundaries.
- Coordinate transformations.
- Background information.

**PDF resources**

- Font resources.
- Image resources.
- Color spaces.
- Graphics states.
- Resource references.
- Content streams.

Do not assume all design properties are explicitly stored. Distinguish between directly extracted properties, calculated properties and inferred properties.

### Step 3: Store Extracted Data

Create a structured JSON representation for every page.

Each element should contain:

- Unique ID.
- Element type.
- Original page number.
- Bounding box.
- Extracted properties.
- Resource references.
- Extraction method.
- Extraction status.

Preserve raw PDF information separately where necessary.

Store extracted images and other required resources as independent assets.

The JSON and assets must be sufficient for the reconstruction engine without accessing the original PDF.

### Step 4: Extraction Inspector UI

Create a developer-friendly inspection interface with three panels:

**Left panel: Element explorer**

- List extracted pages.
- List text elements.
- List shapes and paths.
- List images.
- Allow selecting individual elements.

**Center panel: PDF page visualization**

- Render the original PDF for inspection.
- Show extracted element boundaries as overlays.
- Highlight the selected element.

**Right panel: Property inspector**

- Display extracted properties.
- Show coordinates and dimensions.
- Show font and typography information.
- Show fill and stroke colors.
- Show line width and path information.
- Identify whether a property was extracted, calculated or inferred.

The purpose is to help developers understand exactly what the extraction engine detected.

### Step 5: PDF Reconstruction

Implement a reconstruction engine that uses the extracted JSON and associated resources.

Requirements:

- Generate a new PDF independently.
- Preserve page dimensions and rotation.
- Preserve text positions and typography.
- Preserve images and their transformations.
- Preserve vector paths and drawing order.
- Preserve colors, transparency, clipping and graphics states.
- Preserve embedded fonts and necessary resources when legally and technically possible.

Prioritize native PDF content and resource preservation for maximum visual fidelity.

Use pikepdf/PyMuPDF for PDF-level preservation and manipulation where appropriate.

Use ReportLab or another explicit drawing implementation only for elements that require independent reconstruction.

Do not use the original PDF as a page background, and do not silently reuse original page content in a way that bypasses the extraction and reconstruction pipeline.

### Step 6: Regenerated PDF Preview

Display the regenerated PDF in a PDF viewer.

Include:

- Page navigation.
- Zoom controls.
- Fit-to-page.
- Full-page preview.
- Download regenerated PDF.

The preview must load the independently generated PDF.

### Step 7: Visual Comparison

Provide three comparison modes:

1. Side-by-side: Original and regenerated PDF.
2. Overlay: Superimpose both pages with adjustable opacity.
3. Difference heatmap: Highlight visual differences.

Compare pages at identical rendering dimensions and resolution.

Calculate:

- Pixel difference.
- SSIM.
- Percentage of differing pixels.
- Page dimension differences.

Display results page by page.

Do not fabricate similarity scores or claim 100% accuracy without measurement.

## 4. UI Design Requirements

Build a clean, professional developer-oriented dashboard.

Use:

- Neutral background.
- Clear panel separation.
- Compact technical information.
- Consistent spacing.
- Responsive layout.
- Accessible controls.

Main navigation:

1. Upload
2. Extraction
3. Inspector
4. Regenerated Preview
5. Comparison

Keep the interface focused on the PDF reconstruction workflow.

## 5. Backend API Structure

Implement these endpoints:

- `POST /api/pdf/upload`
- `POST /api/pdf/{document_id}/extract`
- `GET /api/pdf/{document_id}/extraction`
- `GET /api/pdf/{document_id}/pages/{page_number}/elements`
- `POST /api/pdf/{document_id}/reconstruct`
- `GET /api/pdf/{document_id}/preview`
- `POST /api/pdf/{document_id}/compare`
- `GET /api/pdf/{document_id}/comparison`

Use Pydantic schemas for structured extraction data and API validation.

## 6. Prototype Acceptance Criteria

The prototype is successful when:

1. A user can upload a digitally generated PDF.
2. The application extracts its text, geometry, fonts, images and drawing information.
3. The extracted data is available as structured JSON.
4. Developers can inspect individual extracted elements visually.
5. The application generates a new PDF from extracted data and resources.
6. The original PDF is not used as a background image or hidden rendering fallback.
7. The regenerated PDF can be previewed independently.
8. The original and regenerated PDFs can be compared side by side and using overlays.
9. Actual visual similarity metrics are displayed.
10. Extraction and reconstruction limitations are clearly reported.

## 7. Out of Scope

Do not implement:

- PDF-to-Word conversion.
- PDF-to-HTML conversion.
- OCR or scanned PDF processing.
- AI-powered document interpretation.
- Editable template builder.
- Authentication or role management.
- Cloud storage or multi-user support.
- Production deployment infrastructure.

## 8. Development Instructions

Build the application incrementally.

First establish the complete upload → extraction → JSON → reconstruction → comparison pipeline.

Use a small digital PDF containing text, tables, different fonts, borders, colors, rounded corners and images as the initial test document.

Do not create mock extraction results or hardcoded similarity scores.

Prioritize extraction accuracy, resource preservation and independent PDF reconstruction over additional features.

Keep the architecture modular so extraction, reconstruction and comparison can be improved independently.
