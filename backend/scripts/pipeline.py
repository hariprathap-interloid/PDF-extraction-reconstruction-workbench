"""Run upload -> extract -> reconstruct -> compare on a PDF without the API.

Usage: python scripts/pipeline.py input.pdf [work_dir]
"""
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.comparison.engine import compare_documents  # noqa: E402
from app.extraction.engine import extract_document  # noqa: E402
from app.reconstruction.engine import reconstruct  # noqa: E402
from app.services.upload import inspect_pdf  # noqa: E402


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
    rep = reconstruct(w / "extraction", w / "reconstructed.pdf")
    print(f"reconstruct: written={rep.elements_written} skipped={rep.elements_skipped} {rep.duration_ms}ms")
    for l in rep.limitations[:15]:
        print("   lim:", l.scope, l.message[:140])
    cmp = compare_documents(orig, w / "reconstructed.pdf", w / "comparison", "0" * 32)
    for p in cmp.pages:
        print(f"   page {p.page}: ssim={p.ssim:.4f} diff_px={p.differing_pixels_pct:.3f}% mad={p.mean_abs_diff:.3f} dims_match={p.dimensions_match}")
    print("   notes:", cmp.notes)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "../tmp_out/run")
