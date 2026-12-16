"""OOXML namespaces, element builders and unit conversions.

WordprocessingML is order-sensitive: the children of pPr, rPr, sectPr and
settings must follow the schema sequence (ECMA-376 Part 1) or Word reports the
file as corrupt. Writers in this package append children in schema order.
"""

from __future__ import annotations

from lxml import etree

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PR = "http://schemas.openxmlformats.org/package/2006/relationships"
CT = "http://schemas.openxmlformats.org/package/2006/content-types"
CP = "http://schemas.openxmlformats.org/package/2006/metadata/core-properties"
DC = "http://purl.org/dc/elements/1.1/"
DCTERMS = "http://purl.org/dc/terms/"
XSI = "http://www.w3.org/2001/XMLSchema-instance"
EP = "http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"
XML = "http://www.w3.org/XML/1998/namespace"

WP = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
A = "http://schemas.openxmlformats.org/drawingml/2006/main"
PIC = "http://schemas.openxmlformats.org/drawingml/2006/picture"
WPS = "http://schemas.microsoft.com/office/word/2010/wordprocessingShape"

NSMAP_W = {"w": W, "r": R, "wp": WP, "a": A, "pic": PIC, "wps": WPS}

REL_OFFICE_DOCUMENT = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument"
REL_CORE = "http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties"
REL_APP = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties"
REL_STYLES = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles"
REL_SETTINGS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/settings"
REL_IMAGE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image"
REL_FONT_TABLE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/fontTable"
REL_FONT = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/font"
REL_HEADER = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/header"
REL_FOOTER = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/footer"
REL_NUMBERING = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/numbering"

CT_MAIN = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
CT_STYLES = "application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"
CT_SETTINGS = "application/vnd.openxmlformats-officedocument.wordprocessingml.settings+xml"
CT_FONT_TABLE = "application/vnd.openxmlformats-officedocument.wordprocessingml.fontTable+xml"
CT_CORE = "application/vnd.openxmlformats-package.core-properties+xml"
CT_APP = "application/vnd.openxmlformats-officedocument.extended-properties+xml"
CT_RELS = "application/vnd.openxmlformats-package.relationships+xml"
CT_ODTTF = "application/vnd.openxmlformats-officedocument.obfuscatedFont"
CT_HEADER = "application/vnd.openxmlformats-officedocument.wordprocessingml.header+xml"
CT_FOOTER = "application/vnd.openxmlformats-officedocument.wordprocessingml.footer+xml"
CT_NUMBERING = "application/vnd.openxmlformats-officedocument.wordprocessingml.numbering+xml"


def w(tag: str) -> str:
    return f"{{{W}}}{tag}"


def r(tag: str) -> str:
    return f"{{{R}}}{tag}"


def sub(parent: etree._Element, tag: str, **attrs: object) -> etree._Element:
    """Append <w:tag w:attr=...>. Attribute names are taken as w: attributes,
    except names with an explicit '{ns}' prefix."""
    el = etree.SubElement(parent, w(tag))
    for k, v in attrs.items():
        if v is None:
            continue
        el.set(k if k.startswith("{") else w(k), _attr(v))
    return el


def _attr(v: object) -> str:
    if isinstance(v, bool):
        return "1" if v else "0"
    return str(v)


def to_bytes(root: etree._Element) -> bytes:
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


# ---------------------------------------------------------------- units


def twips(points: float) -> int:
    """Twentieths of a point (dxa): page size, margins, indents, spacing."""
    return int(round(points * 20))


def half_points(points: float) -> int:
    """Font size unit (w:sz)."""
    return max(2, int(round(points * 2)))


def emu(points: float) -> int:
    """DrawingML unit: 12700 EMU per point."""
    return int(round(points * 12700))
