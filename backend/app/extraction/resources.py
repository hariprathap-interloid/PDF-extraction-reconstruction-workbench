"""Raw PDF layer via pikepdf: content streams, resource dictionaries,
graphics states and colour spaces. This is reference/inspection data; the
reconstruction engine does not replay it."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any

import pikepdf

MAX_RAW_BYTES = 2_000_000


def _short(obj: Any, depth: int = 0) -> Any:
    """JSON-friendly summary of a pikepdf object."""
    if depth > 4:
        return "…"
    if isinstance(obj, pikepdf.Stream):
        d = {str(k): _short(v, depth + 1) for k, v in obj.stream_dict.items() if k not in ("/Length",)}
        d["__stream__"] = True
        if obj.objgen != (0, 0):
            d["__ref__"] = f"{obj.objgen[0]} {obj.objgen[1]} R"
        return d
    if isinstance(obj, pikepdf.Dictionary):
        d = {str(k): _short(v, depth + 1) for k, v in obj.items()}
        if obj.objgen != (0, 0):
            d["__ref__"] = f"{obj.objgen[0]} {obj.objgen[1]} R"
        return d
    if isinstance(obj, pikepdf.Array):
        items = list(obj)
        out = [_short(v, depth + 1) for v in items[:24]]
        if len(items) > 24:
            out.append(f"… {len(items) - 24} more")
        return out
    if isinstance(obj, pikepdf.Name):
        return str(obj)
    if isinstance(obj, pikepdf.String):
        s = str(obj)
        return s if len(s) < 120 else s[:120] + "…"
    if isinstance(obj, (bool, int, float)):
        return obj
    try:
        return float(obj)
    except Exception:
        return str(obj)


def _colorspace_summary(cs: Any) -> dict[str, Any]:
    if isinstance(cs, pikepdf.Name):
        return {"family": str(cs)}
    if isinstance(cs, pikepdf.Array) and len(cs):
        fam = str(cs[0])
        out: dict[str, Any] = {"family": fam}
        if fam == "/ICCBased":
            out["components"] = int(cs[1].get("/N", 0))
        elif fam == "/Separation":
            out["colorant"] = str(cs[1])
            out["alternate"] = str(cs[2]) if not isinstance(cs[2], pikepdf.Array) else str(cs[2][0])
        elif fam == "/DeviceN":
            out["colorants"] = [str(x) for x in cs[1]]
        elif fam == "/Indexed":
            out["base"] = str(cs[1]) if not isinstance(cs[1], pikepdf.Array) else str(cs[1][0])
            out["hival"] = int(cs[2])
        return out
    return {"family": str(cs)}


def _count_inline_images(page: Any, res: Any) -> int:
    """Inline images (BI/ID/EI) in the page content and in its Form XObjects."""
    n = 0
    try:
        n += sum(1 for _, op in pikepdf.parse_content_stream(page) if str(op) == "INLINE IMAGE")
    except Exception:
        pass
    seen: set = set()

    def walk(resources: Any, depth: int) -> None:
        nonlocal n
        if resources is None or depth > 6:
            return
        xobjs = resources.get("/XObject")
        if xobjs is None:
            return
        for _, xo in xobjs.items():
            if str(xo.get("/Subtype")) != "/Form" or xo.objgen in seen:
                continue
            seen.add(xo.objgen)
            try:
                n += sum(1 for _, op in pikepdf.parse_content_stream(xo) if str(op) == "INLINE IMAGE")
            except Exception:
                pass
            walk(xo.get("/Resources"), depth + 1)

    walk(res, 0)
    return n


def _smask_images(res: Any) -> list[dict[str, Any]]:
    """Image XObjects painted inside ExtGState soft-mask groups (/SMask /G forms).

    MuPDF reports these through get_image_info() while it builds the mask, but
    they are mask content, not page content."""
    out: list[dict[str, Any]] = []
    if res is None or res.get("/ExtGState") is None:
        return out
    for gname, gs in res["/ExtGState"].items():
        sm = gs.get("/SMask")
        if not isinstance(sm, pikepdf.Dictionary):
            continue
        g = sm.get("/G")
        if g is None:
            continue
        xobjs = (g.get("/Resources") or pikepdf.Dictionary()).get("/XObject")
        for xname, xo in (xobjs.items() if xobjs is not None else []):
            if str(xo.get("/Subtype")) == "/Image":
                out.append(
                    {
                        "gs": str(gname),
                        "mask_type": str(sm.get("/S")),
                        "xref": xo.objgen[0],
                        "width": int(xo.get("/Width", 0)),
                        "height": int(xo.get("/Height", 0)),
                        "group_bbox": [float(v) for v in g.get("/BBox", [])],
                    }
                )
    return out


def extract_raw(pdf_path: Path, raw_dir: Path) -> dict[str, Any]:
    raw_dir.mkdir(parents=True, exist_ok=True)
    result: dict[str, Any] = {"pages": [], "graphics_states": [], "color_spaces": []}
    with pikepdf.open(pdf_path) as pdf:
        result["pdf_version"] = pdf.pdf_version
        for i, page in enumerate(pdf.pages, start=1):
            info: dict[str, Any] = {"page": i}
            # content stream(s), decoded
            try:
                data = page.obj.Contents.read_bytes() if isinstance(page.obj.get("/Contents"), pikepdf.Stream) else b"\n".join(
                    s.read_bytes() for s in page.obj.get("/Contents", [])
                )
            except Exception as exc:
                data = f"% could not decode content stream: {exc}".encode()
            info["content_bytes"] = len(data)
            name = f"page-{i}.content.txt"
            (raw_dir / name).write_bytes(data[:MAX_RAW_BYTES])
            info["content_file"] = f"raw/{name}"
            try:
                ops = Counter(str(op) for _, op in pikepdf.parse_content_stream(page))
                info["operator_histogram"] = dict(ops.most_common())
            except Exception as exc:
                info["operator_histogram"] = {"error": str(exc)}
            res = page.obj.get("/Resources")
            info["inline_images"] = _count_inline_images(page, res)
            info["smask_images"] = _smask_images(res)
            res_dump = _short(res) if res is not None else {}
            rname = f"page-{i}.resources.json"
            import json

            (raw_dir / rname).write_text(json.dumps(res_dump, indent=1, default=str), encoding="utf-8")
            info["resources_file"] = f"raw/{rname}"
            refs: dict[str, list[str]] = {}
            if res is not None:
                for cat in ("/Font", "/XObject", "/ExtGState", "/ColorSpace", "/Pattern", "/Shading", "/Properties"):
                    sub = res.get(cat)
                    if sub is None:
                        continue
                    refs[cat.lstrip("/")] = []
                    for k, v in sub.items():
                        ref = f"{v.objgen[0]} {v.objgen[1]} R" if getattr(v, "objgen", (0, 0)) != (0, 0) else "direct"
                        refs[cat.lstrip("/")].append(f"{k} -> {ref}")
                        if cat == "/ExtGState":
                            gs = {str(a): _short(b) for a, b in v.items()}
                            result["graphics_states"].append({"page": i, "name": str(k), "ref": ref, "entries": gs})
                        elif cat == "/ColorSpace":
                            result["color_spaces"].append({"page": i, "name": str(k), "ref": ref, **_colorspace_summary(v)})
                        elif cat == "/XObject":
                            st = str(v.get("/Subtype"))
                            if st == "/Form":
                                try:
                                    fname = f"page-{i}.xobject-{str(k).lstrip('/')}.content.txt"
                                    (raw_dir / fname).write_bytes(v.read_bytes()[:MAX_RAW_BYTES])
                                except Exception:
                                    pass
            info["resource_refs"] = refs
            info["boxes"] = {}
            for k in ("mediabox", "cropbox", "bleedbox", "trimbox", "artbox"):
                try:
                    info["boxes"][k] = [float(x) for x in getattr(page, k)]
                except Exception:
                    pass
            result["pages"].append(info)
    return result
