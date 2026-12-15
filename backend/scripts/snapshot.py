"""Milestone snapshots of the Word export, so a milestone can be compared with the last one.

Usage (from the repo root, with the backend venv's python):

  python backend/scripts/snapshot.py <label> [--code=<backend dir>] [--docs=name=pdf,...]
      Build the .docx for every corpus PDF with the code in <backend dir> (default: this
      checkout's backend), render it with Microsoft Word, measure it, and write
      snapshots/<label>/. Pass the backend of a git worktree to snapshot an older commit.

  python backend/scripts/snapshot.py --compare <label A> <label B>
      Print a before/after table and write snapshots/compare_<A>_vs_<B>.md.

snapshots/<label>/ holds:
  snapshot.json           label, date, code commit (+dirty flag), per-document metrics
  <doc>/reconstructed.docx  open this in Word
  <doc>/word.pdf          Word's own render (all pages, overflow included)
  <doc>/word.aligned.pdf  first Word page of each section = PDF page i (what is measured)
  <doc>/docx_report.json  the engine's report (fonts, counts, limitations)
  <doc>/comparison/       per-page original / regenerated / heatmap PNGs
The extraction is built in a temporary directory and not kept.
"""

from __future__ import annotations

import datetime as dt
import json
import shutil
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve()
BACKEND = HERE.parent.parent
REPO = BACKEND.parent
OUT = REPO / "snapshots"

# local regression corpus (see CLAUDE.md); missing files are skipped with a note
CORPUS = {
    "test": BACKEND / "samples" / "test_document.pdf",
    "w9": REPO.parent / "output" / "fw9" / "original.pdf",
    "chrome": REPO.parent / "jobs" / "143802b24c9d415c8cb86825a2c6c3cf" / "original.pdf",
    # M3 samples: header bars, logos, rounded callouts, checkboxes, photos with soft masks, rotated text
    "skia": REPO.parent / "html-template-studio" / "pdf2html-ai" / "projects" / "20261210-184309-5cd8" / "original.pdf",
    "insp": REPO.parent / "output" / "inspection_report" / "original.pdf",
}


def _git(code: Path, *args: str) -> str:
    try:
        return subprocess.run(["git", "-C", str(code), *args], capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return ""


def take(label: str, code: Path, docs: dict[str, Path]) -> None:
    sys.path.insert(0, str(code))  # import `app` from the requested checkout
    from app.comparison.engine import compare_documents
    from app.docx.engine import build_docx
    from app.docx.measure import align_pages, text_placement
    from app.docx.render import docx_to_pdf, word_available
    from app.extraction.engine import extract_document

    import app as app_pkg

    print(f"code: {Path(app_pkg.__file__).parent}")
    if not word_available():
        sys.exit("Microsoft Word is not installed: a snapshot needs Word to render the .docx.")
    out = OUT / label
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    commit = _git(code, "rev-parse", "--short", "HEAD")
    dirty = bool(_git(code, "status", "--porcelain", "--", "app"))
    snap = {
        "label": label,
        "created": dt.datetime.now().isoformat(timespec="seconds"),
        "code_dir": str(code),
        "commit": commit + (" + uncommitted changes" if dirty else ""),
        "documents": {},
    }
    for name, pdf in docs.items():
        if not pdf.exists():
            print(f"[{name}] skipped: {pdf} not found")
            snap["documents"][name] = {"skipped": f"{pdf} not found"}
            continue
        print(f"[{name}] {pdf.name}")
        d = out / name
        d.mkdir()
        with tempfile.TemporaryDirectory() as tmp:
            ex = Path(tmp) / "extraction"
            extract_document(pdf, ex, "0" * 32)
            rep = build_docx(ex, d / "reconstructed.docx", title=name)
            (d / "docx_report.json").write_text(rep.model_dump_json(indent=2), encoding="utf-8")
            starts = docx_to_pdf(d / "reconstructed.docx", d / "word.pdf")
            overflow, notes = align_pages(d / "word.pdf", starts, d / "word.aligned.pdf")
            data = json.loads((ex / "extraction.json").read_text(encoding="utf-8"))
            placed = text_placement(data, d / "word.aligned.pdf")
        cmp = compare_documents(pdf, d / "word.aligned.pdf", d / "comparison", "0" * 32)
        ssim = [p.ssim for p in cmp.pages]
        m = {
            "pdf": str(pdf),
            "pdf_pages": cmp.page_count_original,
            **overflow,
            **placed,
            "ssim_mean": round(statistics.fmean(ssim), 4) if ssim else None,
            "ssim_min": round(min(ssim), 4) if ssim else None,
            "pages": [
                {"page": p.page, "ssim": round(p.ssim, 4), "differing_pixels_pct": round(p.differing_pixels_pct, 3)} for p in cmp.pages
            ],
            "counts": rep.counts,
            "limitations": [l.message for l in rep.limitations],
            "notes": notes,
            "docx_bytes": rep.size_bytes,
        }
        (d / "metrics.json").write_text(json.dumps(m, indent=2), encoding="utf-8")
        snap["documents"][name] = m
        print(
            f"   within 1 pt {m.get('text_within_1pt_pct')}%  found {m.get('text_spans_found')}/{m.get('text_spans_checked')}"
            f"  overflow {m.get('sections_overflowing')}  SSIM mean {m['ssim_mean']} min {m['ssim_min']}"
        )
    (out / "snapshot.json").write_text(json.dumps(snap, indent=2), encoding="utf-8")
    print(f"written: {out}")


def _fmt(v, nd=2) -> str:
    return "-" if v is None else (f"{v:.{nd}f}" if isinstance(v, float) else str(v))


def _delta(a, b, nd=2) -> str:
    if a is None or b is None:
        return ""
    d = b - a
    return "0" if abs(d) < 10 ** -nd / 2 else f"{d:+.{nd}f}"


def compare(a: str, b: str) -> None:
    A = json.loads((OUT / a / "snapshot.json").read_text(encoding="utf-8"))
    B = json.loads((OUT / b / "snapshot.json").read_text(encoding="utf-8"))
    rows = [
        ("Text within 1 pt (%)", "text_within_1pt_pct", 2),
        ("Text spans found", "text_spans_found", 0),
        ("Text spans checked", "text_spans_checked", 0),
        ("Text offset median x (pt)", "text_dx_median_pt", 3),
        ("Text offset max y (pt)", "text_dy_max_pt", 3),
        ("Word pages", "word_pages", 0),
        ("Sections overflowing", "sections_overflowing", 0),
        ("SSIM mean", "ssim_mean", 4),
        ("SSIM min", "ssim_min", 4),
    ]
    lines = [
        f"# Word export: {a} vs {b}",
        "",
        f"- **{a}**: {A['commit'] or A['code_dir']} ({A['created']})",
        f"- **{b}**: {B['commit'] or B['code_dir']} ({B['created']})",
        "",
        "SSIM covers everything on the page: substituted fonts and content the export leaves out (see each report's limitations) lower it. A /Rotate page is compared as displayed against an unrotated Word section.",
    ]
    for doc in sorted(set(A["documents"]) | set(B["documents"])):
        da, db = A["documents"].get(doc, {}), B["documents"].get(doc, {})
        lines += ["", f"## {doc}", "", f"| Metric | {a} | {b} | change |", "|---|---|---|---|"]
        if "skipped" in da or "skipped" in db or not da or not db:
            lines.append(f"| (skipped) | {da.get('skipped', '')} | {db.get('skipped', '')} | |")
            continue
        for title, key, nd in rows:
            va, vb = da.get(key), db.get(key)
            if isinstance(va, int) and isinstance(vb, int):
                nd = 0
            lines.append(f"| {title} | {_fmt(va, nd)} | {_fmt(vb, nd)} | {_delta(va, vb, nd)} |")
        pa = {p["page"]: p["ssim"] for p in da.get("pages", [])}
        pb = {p["page"]: p["ssim"] for p in db.get("pages", [])}
        lines += ["", f"| Page | SSIM {a} | SSIM {b} | change |", "|---|---|---|---|"]
        for p in sorted(set(pa) | set(pb)):
            lines.append(f"| {p} | {_fmt(pa.get(p), 4)} | {_fmt(pb.get(p), 4)} | {_delta(pa.get(p), pb.get(p), 4)} |")
        lines += ["", f"Files: `snapshots/{a}/{doc}/reconstructed.docx` and `snapshots/{b}/{doc}/reconstructed.docx`."]
    text = "\n".join(lines) + "\n"
    path = OUT / f"compare_{a}_vs_{b}.md"
    path.write_text(text, encoding="utf-8")
    print(text)
    print(f"written: {path}")


def main(argv: list[str]) -> None:
    if argv and argv[0] == "--compare":
        if len(argv) != 3:
            sys.exit("usage: snapshot.py --compare <label A> <label B>")
        compare(argv[1], argv[2])
        return
    labels = [a for a in argv if not a.startswith("--")]
    if len(labels) != 1:
        sys.exit(__doc__)
    code = BACKEND
    docs = dict(CORPUS)
    for a in argv:
        if a.startswith("--code="):
            code = Path(a.split("=", 1)[1]).resolve()
        elif a.startswith("--docs="):
            docs = {k: Path(v).resolve() for k, v in (x.split("=", 1) for x in a.split("=", 1)[1].split(","))}
    take(labels[0], code, docs)


if __name__ == "__main__":
    main(sys.argv[1:])
