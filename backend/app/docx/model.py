"""Block model between layout analysis and the OOXML writers.

Layout analysis (``layout.py``) turns extracted elements into these blocks;
writers in ``ooxml/`` turn blocks into WordprocessingML. All lengths are PDF
points; writers convert to twips / half-points / EMU.

M1 has sections, paragraphs and runs. Later milestones add Table, Picture,
AnchoredShape and (for equations) Equation blocks alongside Paragraph.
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


@dataclass
class Cell:
    width: float
    blocks: list["Block"] = field(default_factory=list)


@dataclass
class Table:
    """A borderless layout table (side-by-side regions: columns, cards) or,
    from M2, a real table. Cells grow with their content, so the page reflows."""

    widths: list[float]  # grid columns (points)
    rows: list[list[Cell]]
    indent: float = 0.0  # from the containing area's left edge
    kind: str = "layout"  # layout | grid (M2)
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
