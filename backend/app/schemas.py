"""Pydantic schemas for the extraction model and API payloads.

Every extracted value is wrapped in a ``Prop`` that records *how* it was
obtained:

* ``extracted``  – read directly from the PDF (operators, dictionaries, font
  programs) by PyMuPDF / pikepdf / FontTools.
* ``calculated`` – derived arithmetically from extracted values (e.g. a
  transformed bounding box, spacing derived from glyph origins).
* ``inferred``   – a heuristic guess (e.g. "bold" from a font-name flag,
  clip scope assigned from paint order, a page background).
"""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

Source = Literal["extracted", "calculated", "inferred"]
ElementType = Literal["text", "path", "image", "clip", "group", "shading", "unsupported"]
Status = Literal["ok", "partial", "unsupported"]

BBox = tuple[float, float, float, float]


class Prop(BaseModel):
    value: Any
    source: Source
    note: Optional[str] = None


class ExtractionInfo(BaseModel):
    method: str
    status: Status = "ok"
    notes: list[str] = Field(default_factory=list)


class Element(BaseModel):
    id: str
    type: ElementType
    page: int  # 1-based
    seqno: Optional[int] = None  # paint order on the page (MuPDF device sequence)
    bbox: BBox  # unrotated page space, origin top-left, y down (PyMuPDF space)
    clip_ids: list[str] = Field(default_factory=list)  # active clips, outermost first
    properties: dict[str, Prop] = Field(default_factory=dict)
    resources: list[str] = Field(default_factory=list)  # resource ids, e.g. "font:15"
    extraction: ExtractionInfo


class PageInfo(BaseModel):
    number: int  # 1-based
    width: float
    height: float
    rotation: int
    mediabox: BBox
    cropbox: BBox
    boxes: dict[str, Optional[BBox]] = Field(default_factory=dict)
    # boxes exactly as stored in the PDF (PDF user space, y up), inheritance resolved by pikepdf
    pdf_boxes: dict[str, BBox] = Field(default_factory=dict)
    # PyMuPDF space -> PDF user space (inverse of page.transformation_matrix)
    to_pdf_matrix: tuple[float, float, float, float, float, float]
    rotation_matrix: tuple[float, float, float, float, float, float]
    background: Prop
    element_counts: dict[str, int] = Field(default_factory=dict)
    image_only: bool = False
    raw_content_file: Optional[str] = None
    raw_resources_file: Optional[str] = None


class FontResource(BaseModel):
    id: str  # "font:<xref>"
    xref: int
    name: str  # BaseFont
    base_name: str  # BaseFont without subset prefix
    subtype: str  # Type1/TrueType/Type0/Type3...
    encoding: str
    embedded: bool
    file_ext: Optional[str] = None  # ttf / cff / otf / pfa / n/a
    asset: Optional[str] = None  # relative path under assets/
    subset: bool = False
    properties: dict[str, Prop] = Field(default_factory=dict)
    reusable: bool = False
    strategy: str = "substitute"  # how reconstruction will use it
    notes: list[str] = Field(default_factory=list)


class ImageResource(BaseModel):
    id: str  # "image:<xref>" or "image:inline-<n>"
    xref: int
    width: int
    height: int
    colorspace: str
    bpc: int
    ext: str
    asset: str
    mask_asset: Optional[str] = None
    properties: dict[str, Prop] = Field(default_factory=dict)


class Limitation(BaseModel):
    scope: str  # "document" | "page:3" | "element:p1-t12"
    category: str
    message: str


class ExtractionResult(BaseModel):
    document_id: str
    schema_version: str = "1.0"
    source_file: str
    page_count: int
    metadata: dict[str, Any] = Field(default_factory=dict)
    pages: list[PageInfo]
    elements: list[Element]
    fonts: list[FontResource]
    images: list[ImageResource]
    graphics_states: list[dict[str, Any]] = Field(default_factory=list)
    color_spaces: list[dict[str, Any]] = Field(default_factory=list)
    limitations: list[Limitation] = Field(default_factory=list)
    stats: dict[str, Any] = Field(default_factory=dict)


# ---------------------------------------------------------------- API models


class PageSummary(BaseModel):
    number: int
    width: float
    height: float
    rotation: int
    has_text: bool
    image_only: bool


class DocumentInfo(BaseModel):
    document_id: str
    file_name: str
    size_bytes: int
    page_count: int
    pdf_version: Optional[str] = None
    encrypted: bool = False
    pages: list[PageSummary]
    supported: bool
    warnings: list[str] = Field(default_factory=list)
    status: dict[str, bool] = Field(default_factory=dict)


class ExtractionSummary(BaseModel):
    document_id: str
    page_count: int
    element_counts: dict[str, int]
    font_count: int
    image_count: int
    limitations: list[Limitation]
    duration_ms: float


class ReconstructionReport(BaseModel):
    document_id: str
    engine: Literal["raw", "json"] = "json"
    page_count: int
    output_file: str
    size_bytes: int
    duration_ms: float
    font_strategies: dict[str, str]
    elements_written: dict[str, int]
    elements_skipped: dict[str, int]
    limitations: list[Limitation]
    inputs_used: list[str]


class DocxFont(BaseModel):
    font_id: str  # "font:<xref>"
    pdf_name: str
    family: str  # w:rFonts value used in the .docx
    bold: bool
    italic: bool
    strategy: Literal["embedded", "substitute"]
    embedded_file: Optional[str] = None  # word/fonts/*.odttf
    subset: bool = False
    cmap_entries: int = 0  # unicode -> glyph entries in the embedded font
    notes: list[str] = Field(default_factory=list)


class DocxReport(BaseModel):
    document_id: str
    output_file: str
    size_bytes: int
    duration_ms: float
    page_count: int  # PDF pages = Word sections
    counts: dict[str, int]  # paragraphs, runs, tabs, merged lines, ...
    skipped: dict[str, int]  # extracted elements not written yet (by kind)
    fonts: list[DocxFont]
    limitations: list[Limitation]
    inputs_used: list[str]
    template_controls: dict[str, int] = Field(default_factory=dict)  # tag -> content controls written (mapping applied)
    mapping_updated_at: Optional[str] = None  # the mapping this build used (None: no mapping)
    engine: Literal["rules", "ai"] = "rules"  # who decided the page structure
    ai_pages: list[int] = Field(default_factory=list)  # pages laid out from AI layout regions (engine ai)
    ai_reviewed_pages: list[int] = Field(default_factory=list)  # ... of which the user corrected the regions
    ai_models: list[str] = Field(default_factory=list)  # local models that found the regions


FIELD_KEY = r"^[a-z][a-z0-9_]{0,63}$"
ValueFormat = Literal["text", "number", "number1", "number2", "currency", "currency2", "percent", "percent1", "percent2", "date", "date_short", "date_us"]


class MappingColumn(BaseModel):
    """One column of a repeating table row: the elements of the sample row's cell."""

    key: str = Field(pattern=FIELD_KEY)
    label: str = ""
    element_ids: list[str] = Field(default_factory=list)
    path: str = ""  # in one array item of the API data (e.g. "rent_month")
    format: ValueFormat = "text"


class MappingField(BaseModel):
    """An API field the template exposes. text: the elements' text becomes one
    content control (tag = key). table_row: the table row holding the columns'
    elements is the repeating row (row tag = key, cell tags = key.column)."""

    key: str = Field(pattern=FIELD_KEY)
    label: str = ""
    type: Literal["text", "table_row"] = "text"
    element_ids: list[str] = Field(default_factory=list)
    columns: list[MappingColumn] = Field(default_factory=list)
    # binding to the API data: text: a path or a "{path|format} ..." pattern; table_row: an array of objects
    path: str = ""
    format: ValueFormat = "text"
    drop_element_ids: list[str] = Field(default_factory=list)  # table_row: text of the PDF's other sample rows (removed when filling)


class Mapping(BaseModel):
    """User input (data/<id>/mapping.json): which extracted text is API data."""

    document_id: str = ""
    source: Optional[str] = None  # mock API source the paths were picked from (backend/mocks/<id>.json)
    fields: list[MappingField] = Field(default_factory=list)
    updated_at: Optional[str] = None


class TemplateField(BaseModel):
    """One field of the API JSON: where it is and what the PDF had there."""

    key: str
    label: str
    type: Literal["text", "table_row"]
    tag: str  # content control tag in the .docx (table_row: the row's tag)
    path: str = ""  # where the value comes from in the API data ("" = not bound)
    format: str = "text"
    pages: list[int]
    bbox: Optional[BBox] = None  # union of the elements' boxes on the first page (PyMuPDF space)
    element_ids: list[str]
    example: Any  # text field: the PDF's text; table_row: one row object
    columns: list[dict[str, Any]] = Field(default_factory=list)  # table_row: key, label, tag, example
    missing_element_ids: list[str] = Field(default_factory=list)  # in the mapping but not in this extraction
    controls: Optional[int] = None  # content controls written for it in the last .docx build (None: not built since)


class FillField(BaseModel):
    tag: str
    path: str
    status: Literal["filled", "missing", "rows"]  # missing: path absent or null (the PDF's text is kept)
    value: Optional[str] = None  # text fields: the text written
    rows: Optional[int] = None  # table rows: rows written
    uncovered: str = ""  # characters the run's embedded font (a PDF subset) does not have


class FillReport(BaseModel):
    document_id: str
    source: Optional[str]  # mock source, or None when the data came in the request
    output_file: str
    duration_ms: float
    fields: list[FillField]
    controls_filled: int
    rows_written: int
    rows_removed: int  # the PDF's own sample rows, replaced by the data's rows
    notes: list[str] = Field(default_factory=list)


class TemplateApi(BaseModel):
    """GET /mapping/api-json: the contract between the template and the API."""

    document_id: str
    source_file: str
    template_file: str  # the .docx download (built with this mapping)
    template_current: bool  # the .docx was built after the mapping was last saved
    fields: list[TemplateField]
    example_payload: dict[str, Any]
    json_schema: dict[str, Any]
    fill_notes: list[str]


class PageComparison(BaseModel):
    page: int
    original_size_pt: tuple[float, float]
    regenerated_size_pt: tuple[float, float]
    dimension_diff_pt: tuple[float, float]
    rotation_original: int
    rotation_regenerated: int
    render_px: tuple[int, int]
    regenerated_render_px: tuple[int, int]
    dimensions_match: bool
    mean_abs_diff: float  # 0..255, averaged over all channels
    mean_abs_diff_pct: float  # mean_abs_diff / 255 * 100
    max_abs_diff: int
    differing_pixels: int
    differing_pixels_pct: float
    ssim: float
    images: dict[str, str]  # kind -> url path


class ComparisonResult(BaseModel):
    document_id: str
    dpi: int
    threshold: int  # per-pixel max-channel difference counted as "differing"
    ssim_method: str
    pages: list[PageComparison]
    page_count_original: int
    page_count_regenerated: int
    summary: dict[str, float]
    notes: list[str] = Field(default_factory=list)
