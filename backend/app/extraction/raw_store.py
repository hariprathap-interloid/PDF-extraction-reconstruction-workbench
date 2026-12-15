"""Raw extraction store: a lossless copy of what each page needs, in PDF syntax.

Layout (under extraction/raw/store/):

    manifest.json            index only: per page the box/rotation values (as PDF
                             syntax strings), the content file and the Resources
                             entry; plus object list and document-level entries
    content/page-<n>.bin     page content stream, filter-decoded, all parts joined
    objects/<num>_<gen>.obj  every indirect object reachable from page resources,
                             written with pikepdf ``unparse`` (exact PDF syntax,
                             references kept as "N G R")
    objects/<num>_<gen>.bin  raw (still encoded) stream data of stream objects

Nothing is converted or interpreted: fonts (incl. Type3), images, shadings,
patterns, soft masks, colour spaces and graphics states are kept as the PDF
stores them. The raw reconstruction engine rebuilds the PDF from this store.
"""

from __future__ import annotations

import json
from collections import deque
from pathlib import Path
from typing import Any

import pikepdf

INHERITABLE = ("/Resources", "/MediaBox", "/CropBox", "/Rotate")
PAGE_KEYS = ("/MediaBox", "/CropBox", "/BleedBox", "/TrimBox", "/ArtBox", "/Rotate", "/UserUnit", "/Group")
# never follow these: they lead back into the page tree / document structure
SKIP_KEYS = {"/Parent", "/P", "/StructTreeRoot", "/Annots", "/B", "/Dest", "/Pg", "/Thumb"}


def _inherited(page: pikepdf.Dictionary, key: str) -> Any:
    node = page
    for _ in range(64):
        if node is None:
            return None
        if key in node:
            return node[key]
        node = node.get("/Parent")
    return None


def _unparse(obj: Any) -> str:
    if isinstance(obj, bool):
        return "true" if obj else "false"
    if isinstance(obj, (int, float)) or type(obj).__name__ == "Decimal":
        return str(obj)
    return obj.unparse().decode("latin-1")


def _collect(roots: list[Any], pdf: pikepdf.Pdf) -> dict[tuple[int, int], Any]:
    """All indirect objects reachable from roots (not crossing SKIP_KEYS / page objects)."""
    found: dict[tuple[int, int], Any] = {}
    queue: deque = deque(roots)
    while queue:
        o = queue.popleft()
        if isinstance(o, (pikepdf.Dictionary, pikepdf.Array, pikepdf.Stream)):
            if o.is_indirect:
                og = o.objgen
                if og in found:
                    continue
                if isinstance(o, pikepdf.Dictionary) and o.get("/Type") in (pikepdf.Name.Page, pikepdf.Name.Pages, pikepdf.Name.Catalog):
                    continue
                found[og] = o
            if isinstance(o, pikepdf.Stream):
                items = o.stream_dict.items()
            elif isinstance(o, pikepdf.Dictionary):
                items = o.items()
            else:
                items = enumerate(o)
            for k, v in items:
                if isinstance(k, str) and k in SKIP_KEYS:
                    continue
                if isinstance(v, (pikepdf.Dictionary, pikepdf.Array, pikepdf.Stream)):
                    queue.append(v)
    return found


def build_raw_store(pdf_path: Path, store_dir: Path) -> dict[str, Any]:
    (store_dir / "objects").mkdir(parents=True, exist_ok=True)
    (store_dir / "content").mkdir(parents=True, exist_ok=True)
    manifest: dict[str, Any] = {"format": "raw-store/1", "pages": [], "objects": [], "document": {}}
    with pikepdf.open(pdf_path) as pdf:
        manifest["pdf_version"] = pdf.pdf_version
        roots: list[Any] = []
        for i, page in enumerate(pdf.pages, start=1):
            po = page.obj
            entry: dict[str, Any] = {"number": i, "attributes": {}}
            for key in PAGE_KEYS:
                v = _inherited(po, key) if key in INHERITABLE else po.get(key)
                if v is not None:
                    entry["attributes"][key] = _unparse(v)
                    roots.append(v)
            res = _inherited(po, "/Resources")
            entry["resources"] = _unparse(res) if res is not None else "<< >>"
            if res is not None:
                roots.append(res)
            contents = po.get("/Contents")
            parts = [contents] if isinstance(contents, pikepdf.Stream) else list(contents or [])
            data = b"\n".join(p.read_bytes() for p in parts)
            name = f"content/page-{i}.bin"
            (store_dir / name).write_bytes(data)
            entry["content"] = name
            entry["content_bytes"] = len(data)
            entry["annotations_dropped"] = len(po.get("/Annots", []))
            manifest["pages"].append(entry)
        # document-level: optional content (layers) referenced by /OC marked content
        ocp = pdf.Root.get("/OCProperties")
        if ocp is not None:
            manifest["document"]["/OCProperties"] = _unparse(ocp)
            roots.append(ocp)
        objs = _collect(roots, pdf)
        for (num, gen), o in sorted(objs.items()):
            base = f"objects/{num}_{gen}"
            if isinstance(o, pikepdf.Stream):
                d = pikepdf.Dictionary({k: v for k, v in o.stream_dict.items() if k != "/Length"})
                (store_dir / f"{base}.obj").write_text(_unparse(d), encoding="latin-1")
                (store_dir / f"{base}.bin").write_bytes(o.read_raw_bytes())
                manifest["objects"].append({"num": num, "gen": gen, "stream": True})
            else:
                (store_dir / f"{base}.obj").write_text(o.unparse(resolved=True).decode("latin-1"), encoding="latin-1")
                manifest["objects"].append({"num": num, "gen": gen, "stream": False})
    (store_dir / "manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    return manifest
