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
