"""Run upload -> extract -> reconstruct -> compare on a PDF without the API.

Usage: python scripts/pipeline.py input.pdf [work_dir] [--engine=raw|json|docx]

engine=docx builds reconstructed.docx, renders it with Microsoft Word to
word.pdf and compares that render with the original (plus text placement).
"""
import json
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.comparison.engine import compare_documents  # noqa: E402
from app.extraction.engine import extract_document  # noqa: E402
from app.reconstruction.engine import reconstruct  # noqa: E402
from app.reconstruction.raw_engine import reconstruct_raw  # noqa: E402
from app.services.upload import inspect_pdf  # noqa: E402


ENGINE = "raw"


def main(src: str, work: str) -> None:
    w = Path(work)
    if w.exists():
        shutil.rmtree(w)
    w.mkdir(parents=True)
    orig = w / "original.pdf"
    shutil.copy(src, orig)
    info = inspect_pdf(orig, "0" * 32, Path(src).name)
    print(f"{info.file_name}: {info.page_count} pages, supported={info.supported} {info.warnings}")
    if not info.supported:
        return
    t = time.perf_counter()
    ex = extract_document(orig, w / "extraction", "0" * 32)
    print(f"extract: {ex.stats['element_counts']} fonts={len(ex.fonts)} images={len(ex.images)} {time.perf_counter()-t:.2f}s")
    for f in ex.fonts:
        print(f"   font {f.xref} {f.name} {f.subtype}/{f.file_ext} -> {f.strategy} {f.notes}")
    if ENGINE == "docx":
        regenerated = run_docx(w)
    else:
        rep = (reconstruct if ENGINE == "json" else reconstruct_raw)(w / "extraction", w / "reconstructed.pdf")
        print(f"reconstruct: written={rep.elements_written} skipped={rep.elements_skipped} {rep.duration_ms}ms")
        for l in rep.limitations[:15]:
            print("   lim:", l.scope, l.message[:140])
        regenerated = w / "reconstructed.pdf"
    cmp = compare_documents(orig, regenerated, w / "comparison", "0" * 32)
    for p in cmp.pages:
        print(f"   page {p.page}: ssim={p.ssim:.4f} diff_px={p.differing_pixels_pct:.3f}% mad={p.mean_abs_diff:.3f} dims_match={p.dimensions_match}")
    print("   notes:", cmp.notes)


def run_docx(w: Path) -> Path:
    from app.docx.engine import build_docx
    from app.docx.measure import align_pages, text_placement
    from app.docx.render import docx_to_pdf

    rep = build_docx(w / "extraction", w / "reconstructed.docx")
    print(f"docx: {rep.counts} skipped={rep.skipped} {rep.duration_ms}ms")
    for f in rep.fonts:
        print(f"   font {f.font_id} {f.pdf_name} -> {f.family} b={f.bold} i={f.italic} {f.strategy} cmap={f.cmap_entries} {f.notes}")
    for l in rep.limitations[:15]:
        print("   lim:", l.scope, l.message[:140])
    t = time.perf_counter()
    starts = docx_to_pdf(w / "reconstructed.docx", w / "word.pdf")
    print(f"word render: {time.perf_counter()-t:.1f}s")
    overflow, notes = align_pages(w / "word.pdf", starts, w / "word.aligned.pdf")
    print("   pages:", overflow, *notes, sep="\n      ")
    data = json.loads((w / "extraction" / "extraction.json").read_text(encoding="utf-8"))
    print("   text placement:", text_placement(data, w / "word.aligned.pdf"))
    return w / "word.aligned.pdf"


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--engine=")]
    for a in sys.argv[1:]:
        if a.startswith("--engine="):
            ENGINE = a.split("=", 1)[1]
    main(args[0], args[1] if len(args) > 1 else "../tmp_out/run")
