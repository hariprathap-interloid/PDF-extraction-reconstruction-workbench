"""Raw reconstruction engine: extraction/raw/store/ -> new PDF.

Reads ONLY the raw store written by ``extraction.raw_store``. It assembles a new
PDF file byte by byte: the stored objects (same numbers, so their references
stay valid), a new catalog, a new page tree, new page objects whose attributes
and /Resources come from the manifest, and new content streams built from the
stored page content. pikepdf (qpdf) then re-reads and normalises the file.

No interpretation happens, so nothing is lost in conversion: Type3 fonts,
shadings, patterns, soft masks, blend modes and colour spaces are rebuilt
exactly as extracted. Not carried over: annotations / form fields, the
structure tree (tagging), document outline and metadata.
"""

from __future__ import annotations

import io
import json
import time
import zlib
from dataclasses import dataclass
from pathlib import Path

import pikepdf

from ..schemas import Limitation, ReconstructionReport
from .engine import AssetReader


def _store_reader(extraction_dir: Path) -> AssetReader:
    r = AssetReader(extraction_dir)
    return r


@dataclass
class RawAssembly:
    """The PDF assembled from the raw store, before qpdf normalises (and renumbers) it:
    stored objects keep their original numbers here."""

    data: bytes
    used: list[str]
    limitations: list[Limitation]
    page_count: int
    objects: int
    streams: int


def assemble_raw(extraction_dir: Path) -> RawAssembly:
    reader = _store_reader(extraction_dir)
    used: list[str] = []

    def read(rel: str) -> bytes:
        p = reader.path(f"raw/store/{rel}")
        if f"raw/store/{rel}" not in used:
            used.append(f"raw/store/{rel}")
        return p.read_bytes()

    manifest = json.loads(read("manifest.json"))
    limitations: list[Limitation] = []

    chunks: list[bytes] = []
    offsets: dict[int, tuple[int, int]] = {}  # num -> (offset, gen)
    pos = 0

    def emit(b: bytes) -> None:
        nonlocal pos
        chunks.append(b)
        pos += len(b)

    def emit_obj(num: int, gen: int, body: bytes, stream: bytes | None = None) -> None:
        offsets[num] = (pos, gen)
        emit(f"{num} {gen} obj\n".encode())
        if stream is None:
            emit(body)
        else:
            body = body.rstrip()
            assert body.endswith(b">>")
            emit(body[:-2] + f" /Length {len(stream)} >>".encode())
            emit(b"\nstream\n")
            emit(stream)
            emit(b"\nendstream")
        emit(b"\nendobj\n")

    version = manifest.get("pdf_version") or "1.7"
    emit(f"%PDF-{version}\n%\xe2\xe3\xcf\xd3\n".encode("latin-1"))

    # 1. stored objects, original numbers
    max_num = 0
    n_streams = 0
    for o in manifest["objects"]:
        num, gen = o["num"], o["gen"]
        body = read(f"objects/{num}_{gen}.obj")
        if o["stream"]:
            emit_obj(num, gen, body, read(f"objects/{num}_{gen}.bin"))
            n_streams += 1
        else:
            emit_obj(num, gen, body)
        max_num = max(max_num, num)

    # 2. new page tree, pages and content streams
    nxt = max_num + 1
    catalog_num, pages_num = nxt, nxt + 1
    nxt += 2
    page_nums: list[int] = []
    for page in manifest["pages"]:
        content = read(page["content"])
        c_num, p_num = nxt, nxt + 1
        nxt += 2
        emit_obj(c_num, 0, b"<< /Filter /FlateDecode >>", zlib.compress(content, 6))
        attrs = " ".join(f"{k} {v}" for k, v in page["attributes"].items())
        body = f"<< /Type /Page /Parent {pages_num} 0 R {attrs} /Resources {page['resources']} /Contents {c_num} 0 R >>"
        emit_obj(p_num, 0, body.encode("latin-1"))
        page_nums.append(p_num)
        if page.get("annotations_dropped"):
            limitations.append(
                Limitation(
                    scope=f"page:{page['number']}",
                    category="annotation",
                    message=f"{page['annotations_dropped']} annotation(s) / form field(s) not carried over (out of scope).",
                )
            )
    kids = " ".join(f"{n} 0 R" for n in page_nums)
    emit_obj(pages_num, 0, f"<< /Type /Pages /Kids [ {kids} ] /Count {len(page_nums)} >>".encode())
    extra = ""
    if "/OCProperties" in manifest.get("document", {}):
        extra = f" /OCProperties {manifest['document']['/OCProperties']}"
    emit_obj(catalog_num, 0, f"<< /Type /Catalog /Pages {pages_num} 0 R{extra} >>".encode("latin-1"))

    # 3. xref + trailer
    size = nxt
    xref_pos = pos
    lines = [f"xref\n0 {size}\n", "0000000000 65535 f \n"]
    for n in range(1, size):
        if n in offsets:
            off, gen = offsets[n]
            lines.append(f"{off:010d} {gen:05d} n \n")
        else:
            lines.append("0000000000 00000 f \n")
    emit("".join(lines).encode())
    emit(f"trailer\n<< /Size {size} /Root {catalog_num} 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode())
    return RawAssembly(b"".join(chunks), used, limitations, len(page_nums), len(manifest["objects"]), n_streams)


def reconstruct_raw(extraction_dir: Path, out_path: Path, document_id: str = "") -> ReconstructionReport:
    t0 = time.perf_counter()
    asm = assemble_raw(extraction_dir)
    raw_pdf, used, limitations = asm.data, asm.used, asm.limitations

    # 4. validate + normalise with qpdf
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with pikepdf.open(io.BytesIO(raw_pdf)) as pdf:
        for w in pdf.get_warnings():
            limitations.append(Limitation(scope="document", category="pdf-structure", message=f"qpdf: {w}"))
        pdf.docinfo[pikepdf.Name.Producer] = "PDF Extraction & Reconstruction Workbench (raw engine)"
        pdf.save(out_path, compress_streams=True, object_stream_mode=pikepdf.ObjectStreamMode.generate)

    limitations.append(
        Limitation(
            scope="document",
            category="scope",
            message="Raw engine: annotations/form fields, tagged-PDF structure, outlines and XMP metadata are not carried over.",
        )
    )
    return ReconstructionReport(
        document_id=document_id,
        engine="raw",
        page_count=asm.page_count,
        output_file=out_path.name,
        size_bytes=out_path.stat().st_size,
        duration_ms=round((time.perf_counter() - t0) * 1000, 1),
        font_strategies={"all fonts": "raw font objects re-used as extracted (incl. Type3)"},
        elements_written={"pages": asm.page_count, "objects": asm.objects, "streams": asm.streams},
        elements_skipped={},
        limitations=limitations,
        inputs_used=used,
    )
