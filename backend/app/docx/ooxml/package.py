"""The .docx container: an OPC zip with content types and relationships."""

from __future__ import annotations

import datetime as dt
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from lxml import etree

from .ns import (
    CP,
    CT,
    CT_APP,
    CT_CORE,
    CT_RELS,
    DC,
    DCTERMS,
    EP,
    PR,
    REL_APP,
    REL_CORE,
    REL_OFFICE_DOCUMENT,
    XSI,
    to_bytes,
)


@dataclass
class Rels:
    """One .rels part. Ids are allocated in order: rId1, rId2, ..."""

    items: list[tuple[str, str, str]] = field(default_factory=list)  # (id, type, target)

    def add(self, rel_type: str, target: str) -> str:
        rid = f"rId{len(self.items) + 1}"
        self.items.append((rid, rel_type, target))
        return rid

    def to_xml(self) -> bytes:
        root = etree.Element(f"{{{PR}}}Relationships", nsmap={None: PR})
        for rid, typ, target in self.items:
            etree.SubElement(root, f"{{{PR}}}Relationship", Id=rid, Type=typ, Target=target)
        return to_bytes(root)


class Package:
    """Collects parts, then writes [Content_Types].xml, package rels and the zip."""

    def __init__(self) -> None:
        self.parts: dict[str, bytes] = {}
        self.overrides: dict[str, str] = {}  # part name -> content type
        self.defaults: dict[str, str] = {"rels": CT_RELS, "xml": "application/xml"}
        self.rels = Rels()

    def add_part(self, name: str, data: bytes, content_type: str | None = None) -> None:
        self.parts[name] = data
        if content_type:
            self.overrides["/" + name] = content_type

    def add_default(self, ext: str, content_type: str) -> None:
        self.defaults[ext] = content_type

    def add_core_properties(self, title: str, creator: str = "PDF Extraction & Reconstruction Workbench") -> None:
        root = etree.Element(f"{{{CP}}}coreProperties", nsmap={"cp": CP, "dc": DC, "dcterms": DCTERMS, "xsi": XSI})
        etree.SubElement(root, f"{{{DC}}}title").text = title
        etree.SubElement(root, f"{{{DC}}}creator").text = creator
        now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        for tag in ("created", "modified"):
            el = etree.SubElement(root, f"{{{DCTERMS}}}{tag}")
            el.set(f"{{{XSI}}}type", "dcterms:W3CDTF")
            el.text = now
        self.add_part("docProps/core.xml", to_bytes(root), CT_CORE)
        self.rels.add(REL_CORE, "docProps/core.xml")
        app = etree.Element(f"{{{EP}}}Properties", nsmap={None: EP})
        etree.SubElement(app, f"{{{EP}}}Application").text = creator
        self.add_part("docProps/app.xml", to_bytes(app), CT_APP)
        self.rels.add(REL_APP, "docProps/app.xml")

    def set_main_document(self, name: str) -> None:
        self.rels.add(REL_OFFICE_DOCUMENT, name)

    def _content_types(self) -> bytes:
        root = etree.Element(f"{{{CT}}}Types", nsmap={None: CT})
        for ext, ct in sorted(self.defaults.items()):
            etree.SubElement(root, f"{{{CT}}}Default", Extension=ext, ContentType=ct)
        for name, ct in sorted(self.overrides.items()):
            etree.SubElement(root, f"{{{CT}}}Override", PartName=name, ContentType=ct)
        return to_bytes(root)

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("[Content_Types].xml", self._content_types())
            z.writestr("_rels/.rels", self.rels.to_xml())
            for name, data in self.parts.items():
                # obfuscated fonts are already incompressible
                z.writestr(name, data, compress_type=zipfile.ZIP_STORED if name.endswith(".odttf") else zipfile.ZIP_DEFLATED)
        tmp.replace(path)
