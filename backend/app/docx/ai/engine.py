"""AI conversion engine: per page, a local vision model finds the layout regions;
code turns them into a page description and builds the .docx with the same
writers and measured Word rules as the rule engine.

Stored per document in ``ai/`` (user work, kept on re-extract like mapping.json):
  page-<n>.json  the model's answer for page n: raw text, regions (page points),
                 the input key it was made for, model, timings; plus the
                 user's corrected regions when the page was reviewed
  page-<n>.png   the image the model was given

The description is derived again from the regions at every build (cheap), so
it follows the current extraction and conversion code; the model runs only
when the page image, prompt or model changed (or the user asks again).
"""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from ..tables import page_edges
from . import ollama
from .description import check, outline
from .planner import AIPlanner
from .prepare import IMAGE_DPI, PROMPT_VERSION, SYSTEM, USER, PageInput, Prepared, prepare
from .regions import LABELS, Region, parse_regions, to_description

DEFAULT_MODEL = "qwen3-vl:30b-a3b-instruct"
AI_DIR = "ai"


def ai_dir(doc_dir: Path) -> Path:
    return doc_dir / AI_DIR


def record_path(doc_dir: Path, n: int) -> Path:
    return ai_dir(doc_dir) / f"page-{n}.json"


def load_record(doc_dir: Path, n: int) -> dict | None:
    p = record_path(doc_dir, n)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def save_record(doc_dir: Path, n: int, rec: dict) -> None:
    p = record_path(doc_dir, n)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(rec, indent=1), encoding="utf-8")
    tmp.replace(p)


def coord_scale(model: str, family: str = "") -> str:
    """Qwen2.5-VL answers in pixels of the image; Qwen3-VL (and most others) in 0..1000."""
    f = (family or model).lower().replace(".", "")
    return "pixels" if "qwen25" in f else "norm1000"


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def analyze_page(doc_dir: Path, pin: PageInput, model: str, family: str = "", on_progress=None, cancel: threading.Event | None = None) -> dict:
    """Ask the model for the page's regions and store them (keeps the user's
    corrected regions only when they were made for the same page input)."""
    if pin.image is None:
        raise RuntimeError(f"Page {pin.number}: no page image (the raw engine could not regenerate the page).")
    import pymupdf

    pix = pymupdf.Pixmap(pin.image)
    r = ollama.chat(model, SYSTEM, USER, [pin.image], None, num_ctx=8192, num_predict=3000, on_progress=on_progress, cancel=cancel)
    scale = coord_scale(model, family)
    regions = parse_regions(r.content, pin.width, pin.height, scale, pix.width, pix.height)
    if scale == "norm1000" and regions and max(v for x in regions for v in x.box) > 1.05 * max(pin.width, pin.height):
        regions = parse_regions(r.content, pin.width, pin.height, "pixels", pix.width, pix.height)
    ai_dir(doc_dir).mkdir(parents=True, exist_ok=True)
    (ai_dir(doc_dir) / f"page-{pin.number}.png").write_bytes(pin.image)
    rec = {
        "number": pin.number,
        "key": pin.key(model),
        "prompt_version": PROMPT_VERSION,
        "model": model,
        "scale": scale,
        "answer": r.content,
        "regions": [x.dump() for x in regions],
        "user_regions": None,
        "created_at": _now(),
        "stats": {
            "prompt_tokens": r.prompt_tokens,
            "output_tokens": r.output_tokens,
            "load_seconds": round(r.load_seconds, 1),
            "read_seconds": round(r.prompt_seconds, 1),
            "write_seconds": round(r.output_seconds, 1),
            "total_seconds": round(r.total_seconds, 1),
            "stopped": r.done_reason,
            "drawn_in": pin.drawn_in,
        },
    }
    save_record(doc_dir, pin.number, rec)
    return rec


def regions_of(rec: dict | None) -> tuple[list[Region], str]:
    """The regions a build uses: the user's corrections, else the model's."""
    if not rec:
        return [], "none"
    src = "user" if rec.get("user_regions") is not None else "model"
    raw = rec["user_regions"] if src == "user" else rec.get("regions") or []
    out = []
    for x in raw:
        lab = x.get("label") if x.get("label") in LABELS else "text"
        b = [float(v) for v in x.get("box", [])][:4]
        if len(b) == 4 and b[2] > b[0] and b[3] > b[1]:
            out.append(Region(lab, b, x.get("source") or src))
    return out, src


def page_edges_of(P: Prepared, n: int):
    page = P.data["pages"][n - 1]
    pi = n - 1
    paths = P.collected[pi][1]
    clips = {e["id"]: e for e in P.data["elements"] if e["type"] == "clip" and e["page"] == n}
    x0, y0, x1, y1 = page["cropbox"]
    return page_edges(paths, clips, x1 - x0, y1 - y0)[0]


def derive(P: Prepared, n: int, rec: dict | None) -> tuple[dict | None, list[dict], str]:
    """The page's description from its regions, checked; (None, [], 'none') without regions."""
    regions, src = regions_of(rec)
    if not regions:
        return None, [], src
    pin = P.pages[n - 1]
    desc, warns = to_description(regions, pin.units, page_edges_of(P, n))
    desc, more = check(desc, pin.by_id)
    return desc, warns + [w.dump() for w in more], src


def page_status(rec: dict | None) -> str:
    """none (built by the rules: no record or no regions), done (the model's
    regions) or reviewed (the user's)."""
    regions, src = regions_of(rec)
    if not regions:
        return "none"
    return "reviewed" if src == "user" else "done"


def review(doc_dir: Path, P: Prepared, n: int) -> dict:
    """What the review UI shows for page n."""
    rec = load_record(doc_dir, n)
    pin = P.pages[n - 1]
    desc, warns, src = derive(P, n, rec)
    regions, _ = regions_of(rec)
    return {
        "number": n,
        "width": pin.width,
        "height": pin.height,
        "units": [{"id": u.id, "box": u.box(), "text": u.text, "size": round(u.size, 2), "bold": u.bold} for u in pin.units],
        "running_pieces": pin.running,
        "regions": [r.dump() for r in regions],
        "model_regions": (rec or {}).get("regions") or [],
        "regions_source": src,
        "outline": outline(desc, pin.by_id) if desc else [],
        "warnings": warns,
        "model": (rec or {}).get("model"),
        "created_at": (rec or {}).get("created_at"),
        "stats": (rec or {}).get("stats") or {},
        "answer": (rec or {}).get("answer"),
        "status": page_status(rec),
    }


def set_user_regions(doc_dir: Path, n: int, regions: list[dict] | None) -> None:
    """The user's corrected regions (None: back to the model's)."""
    rec = load_record(doc_dir, n) or {"number": n, "key": None, "model": None, "regions": [], "answer": None, "created_at": _now(), "stats": {}}
    if regions is None:
        rec["user_regions"] = None
    else:
        clean = []
        for x in regions:
            b = [float(v) for v in (x.get("box") or [])][:4]
            if len(b) == 4 and b[2] - b[0] > 0.5 and b[3] - b[1] > 0.5:
                clean.append({"label": x.get("label") if x.get("label") in LABELS else "text", "box": [round(v, 1) for v in b], "source": x.get("source") or "user"})
        rec["user_regions"] = clean
        rec["reviewed_at"] = _now()
    save_record(doc_dir, n, rec)


def planner_for(doc_dir: Path, extraction_dir: Path) -> tuple[AIPlanner, dict]:
    """The planner for a build: every page with regions (the model's or the
    user's) is laid out from its description; the others by the rules."""
    P = prepare(extraction_dir, images=False)
    descriptions, units = {}, {}
    info = {"pages": [], "reviewed": [], "warnings": 0, "models": set()}
    for pin in P.pages:
        rec = load_record(doc_dir, pin.number)
        desc, warns, src = derive(P, pin.number, rec)
        if desc is None:
            continue
        descriptions[pin.number] = desc
        units[pin.number] = pin.by_id
        info["pages"].append(pin.number)
        if src == "user":
            info["reviewed"].append(pin.number)
        if rec.get("model"):
            info["models"].add(rec["model"])
        info["warnings"] += len(warns)
    info["models"] = sorted(info["models"])
    return AIPlanner(descriptions, units), info


def page_keys(P: Prepared, model: str) -> dict[int, str]:
    return {p.number: p.key(model) for p in P.pages if p.image is not None}


def timing_hint() -> dict:
    """Seconds per page measured on this kind of machine (CPU): for the first ETA."""
    return {"read": 55.0, "write": 90.0, "load": 25.0}


def now_seconds() -> float:
    return time.time()


__all__ = ["DEFAULT_MODEL", "IMAGE_DPI", "analyze_page", "derive", "load_record", "planner_for", "review", "set_user_regions", "page_status"]
