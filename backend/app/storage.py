"""On-disk layout for one uploaded document.

data/<doc_id>/
    original.pdf              uploaded file (reference only: never read by reconstruction)
    meta.json                 DocumentInfo
    extraction/               everything the reconstruction engine is allowed to read
        extraction.json
        assets/fonts/*        extracted font programs
        assets/images/*       extracted images (+ soft masks)
        raw/*                 decompressed content streams & resource dumps (reference)
    reconstructed.pdf
    reconstruction.json       ReconstructionReport
    comparison/               renders, heatmaps, comparison.json
    reconstructed.docx        Word export (built from extraction/ only)
    docx_report.json          DocxReport
    docx_render.pdf           the .docx laid out and exported by Microsoft Word (measurement only)
    docx_comparison/          comparison of docx_render.pdf against the original
    mapping.json              template mapping (user input: which text is API data; kept on re-extract)
"""

from __future__ import annotations

import json
import os
import re
import uuid
from pathlib import Path
from typing import Any

DATA_DIR = Path(os.environ.get("WORKBENCH_DATA_DIR", Path(__file__).resolve().parent.parent / "data"))

_ID_RE = re.compile(r"^[a-f0-9]{32}$")


class DocumentNotFound(Exception):
    pass


def new_document_id() -> str:
    return uuid.uuid4().hex


def doc_dir(doc_id: str) -> Path:
    if not _ID_RE.match(doc_id):
        raise DocumentNotFound(doc_id)
    d = DATA_DIR / doc_id
    if not d.is_dir():
        raise DocumentNotFound(doc_id)
    return d


def create_doc_dir(doc_id: str) -> Path:
    d = DATA_DIR / doc_id
    d.mkdir(parents=True, exist_ok=False)
    return d


def original_path(doc_id: str) -> Path:
    return doc_dir(doc_id) / "original.pdf"


def extraction_dir(doc_id: str) -> Path:
    return doc_dir(doc_id) / "extraction"


def reconstructed_path(doc_id: str) -> Path:
    return doc_dir(doc_id) / "reconstructed.pdf"


def comparison_dir(doc_id: str) -> Path:
    return doc_dir(doc_id) / "comparison"


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def list_documents() -> list[str]:
    if not DATA_DIR.is_dir():
        return []
    items = [p for p in DATA_DIR.iterdir() if p.is_dir() and _ID_RE.match(p.name) and (p / "meta.json").exists()]
    items.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return [p.name for p in items]
