"""Block model between layout analysis and the OOXML writers.

Layout analysis (``layout.py``) turns extracted elements into these blocks;
writers in ``ooxml/`` turn blocks into WordprocessingML. All lengths are PDF
points; writers convert to twips / half-points / EMU.

M1 has sections, paragraphs and runs; tables carry layout regions (columns)
and, from M2, ruled tables with borders, shading and merged cells. Later
milestones add Picture, AnchoredShape and (for equations) Equation blocks.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Union


@dataclass
class Run:
    text: str  # may contain "\t" (written as w:tab)
    family: str
    bold: bool
    italic: bool
    size: float  # points (written as half-points)
    color: str | None = None  # "RRGGBB"
    char_spacing: float = 0.0  # points added after each character (w:spacing)
    baseline_shift: float = 0.0  # points, positive raises (w:position)
    source_ids: list[str] = field(default_factory=list)  # extracted element ids

    def same_format(self, o: "Run") -> bool:
        return (
            self.family == o.family
            and self.bold == o.bold
            and self.italic == o.italic
            and abs(self.size - o.size) < 1e-6
            and self.color == o.color
            and abs(self.char_spacing - o.char_spacing) < 0.025
            and abs(self.baseline_shift - o.baseline_shift) < 1e-6
        )


@dataclass
class TabStop:
    pos: float  # points from the section's left margin
    align: Literal["left", "right", "center", "decimal"] = "left"


@dataclass
class Shape:
    """A vector path as a DrawingML shape (wps:wsp, custom geometry), floating
    behind the text and anchored to a paragraph. Coordinates: PDF page points."""

    x: float
    y: float
    w: float
    h: float
    path: list[tuple]  # ("M", x, y) | ("L", x, y) | ("C", x1, y1, x2, y2, x3, y3) | ("Z",), page points
    fill: str | None = None  # RRGGBB
    fill_alpha: float = 1.0
    stroke: str | None = None
    stroke_alpha: float = 1.0
    stroke_width: float = 0.0
    dash: Literal["solid", "dash", "dot"] = "solid"
    seq: int = 0  # paint order
    source_ids: list[str] = field(default_factory=list)


@dataclass
class Picture:
    """An image floating behind the text, anchored to a paragraph."""

    x: float
    y: float
    w: float
    h: float
    data: bytes
    ext: str  # png | jpeg
    crop: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)  # left, top, right, bottom (fractions cut off)
    flip_h: bool = False
    flip_v: bool = False
    seq: int = 0
    source_ids: list[str] = field(default_factory=list)
    rel_id: str = ""  # set when the media part is added to the package
    name: str = ""


@dataclass
class TextBox:
    """Rotated text: a borderless text box, rotated, anchored to a paragraph."""

    x: float  # the unrotated frame: rotated by `rotation` about its centre it covers the text
    y: float
    w: float
    h: float
    rotation: float  # degrees clockwise
    paragraphs: list["Paragraph"] = field(default_factory=list)
    seq: int = 0
    source_ids: list[str] = field(default_factory=list)


Floating = Union[Shape, Picture, TextBox]


@dataclass
class Anchored:
    """A floating object and its offset from the anchor paragraph's top / the left margin."""

    obj: "Floating"
    dx: float
    dy: float
    behind: bool = True


@dataclass
class Paragraph:
    runs: list[Run]
    align: Literal["left", "center", "right", "both"] = "left"
    left: float = 0.0  # indent from left margin
    right: float = 0.0  # indent from right margin
    first_line: float = 0.0  # >0 first-line indent, <0 hanging
    line: float = 12.0  # exact line pitch (points)
    before: float = 0.0  # space before (points)
    tabs: list[TabStop] = field(default_factory=list)
    line_count: int = 1  # PDF lines merged into this paragraph
    source_ids: list[str] = field(default_factory=list)
    y: float | None = None  # where Word puts the paragraph's top (space before included), page points
    floats: list[Anchored] = field(default_factory=list)  # objects anchored here


@dataclass
class Border:
    width: float  # points (written in eighths of a point)
    color: str  # "RRGGBB"
    style: Literal["single", "dashed", "dotted"] = "single"


@dataclass
class Cell:
    width: float  # total width of the grid columns it spans
    blocks: list["Block"] = field(default_factory=list)
    span: int = 1  # grid columns (w:gridSpan)
    vmerge: Literal["restart", "continue"] | None = None  # vertically merged with the cell above/below
    borders: dict[str, Border | None] = field(default_factory=dict)  # top/left/bottom/right; None = no border
    shading: str | None = None  # "RRGGBB" fill


@dataclass
class Table:
    """A borderless layout table (side-by-side regions: columns, cards) or,
    from M2, a real table. Cells grow with their content, so the page reflows."""

    widths: list[float]  # grid columns (points)
    rows: list[list[Cell]]
    indent: float = 0.0  # from the containing area's left edge
    kind: str = "layout"  # layout (borderless regions) | grid (a real table)
    row_heights: list[float | None] = field(default_factory=list)  # minimum heights (trHeight atLeast)
    header_rows: int = 0  # leading rows repeated on a new page (tblHeader)
    source_ids: list[str] = field(default_factory=list)


Block = Union[Paragraph, Table]


@dataclass
class Section:
    """One PDF page."""

    page: int
    width: float
    height: float
    margin_top: float
    margin_bottom: float
    margin_left: float
    margin_right: float
    blocks: list[Block] = field(default_factory=list)

    @property
    def landscape(self) -> bool:
        return self.width > self.height


def iter_paragraphs(blocks: list[Block]):
    for b in blocks:
        if isinstance(b, Table):
            for row in b.rows:
                for cell in row:
                    yield from iter_paragraphs(cell.blocks)
        else:
            yield b


@dataclass
class DocModel:
    sections: list[Section]
    default_family: str = "Arial"
    default_size: float = 10.0
