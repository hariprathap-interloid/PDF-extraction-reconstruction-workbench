"""Visual comparison of original vs regenerated PDF.

Both documents are rasterised by PyMuPDF at the same DPI (display/rotated
orientation, no anti-aliasing differences between the two since the same
renderer is used). Metrics are computed with NumPy/OpenCV:

* mean absolute difference over all RGB channels (0..255)
* differing pixels: max channel difference > threshold
* SSIM: Wang et al. 2004, Gaussian window 11x11 sigma 1.5, on luminance (BT.601)
"""

from __future__ import annotations

import time
from pathlib import Path

import cv2
import numpy as np
import pymupdf

from ..schemas import ComparisonResult, PageComparison

SSIM_METHOD = "Gaussian-window SSIM (11x11, sigma=1.5, K1=0.01, K2=0.03) on BT.601 luminance, OpenCV"


def render(page: pymupdf.Page, dpi: int) -> np.ndarray:
    pix = page.get_pixmap(dpi=dpi, alpha=False, colorspace=pymupdf.csRGB)
    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
    return arr.copy()


def ssim(a: np.ndarray, b: np.ndarray) -> float:
    a = a.astype(np.float64)
    b = b.astype(np.float64)
    C1, C2 = (0.01 * 255) ** 2, (0.03 * 255) ** 2
    g = lambda x: cv2.GaussianBlur(x, (11, 11), 1.5)  # noqa: E731
    mu_a, mu_b = g(a), g(b)
    mu_a2, mu_b2, mu_ab = mu_a * mu_a, mu_b * mu_b, mu_a * mu_b
    s_a = g(a * a) - mu_a2
    s_b = g(b * b) - mu_b2
    s_ab = g(a * b) - mu_ab
    m = ((2 * mu_ab + C1) * (2 * s_ab + C2)) / ((mu_a2 + mu_b2 + C1) * (s_a + s_b + C2))
    return float(m.mean())


def luminance(img: np.ndarray) -> np.ndarray:
    return cv2.cvtColor(img, cv2.COLOR_RGB2GRAY)


def compare_documents(
    original: Path,
    regenerated: Path,
    out_dir: Path,
    document_id: str,
    dpi: int = 110,
    threshold: int = 32,
    image_route: str = "comparison",
) -> ComparisonResult:
    """image_route: URL segment under /api/pdf/{id}/ that serves this comparison's PNGs."""
    t0 = time.perf_counter()
    out_dir.mkdir(parents=True, exist_ok=True)
    for f in out_dir.glob("*.png"):
        f.unlink()
    a_doc = pymupdf.open(original)
    b_doc = pymupdf.open(regenerated)
    notes: list[str] = []
    pages: list[PageComparison] = []
    count_a, count_b = a_doc.page_count, b_doc.page_count
    try:
        n = min(a_doc.page_count, b_doc.page_count)
        if a_doc.page_count != b_doc.page_count:
            notes.append(f"Page count differs: original {a_doc.page_count}, regenerated {b_doc.page_count}.")
        for i in range(n):
            pa, pb = a_doc[i], b_doc[i]
            ia, ib = render(pa, dpi), render(pb, dpi)
            match = ia.shape == ib.shape
            ib_cmp = ib
            if not match:
                # Never silently hide this: report it, then compare on the original's raster size.
                ib_cmp = cv2.resize(ib, (ia.shape[1], ia.shape[0]), interpolation=cv2.INTER_AREA)
                notes.append(f"Page {i + 1}: raster sizes differ {ia.shape[1]}x{ia.shape[0]} vs {ib.shape[1]}x{ib.shape[0]}; regenerated page resized for metrics.")
            diff = cv2.absdiff(ia, ib_cmp)
            dmax = diff.max(axis=2)
            differing = int((dmax > threshold).sum())
            total = dmax.size
            s = ssim(luminance(ia), luminance(ib_cmp))
            # heatmap: amplified difference, colour-mapped, blended over faded original
            amp = np.clip(dmax.astype(np.float32) * 3.0, 0, 255).astype(np.uint8)
            heat = cv2.applyColorMap(amp, cv2.COLORMAP_INFERNO)  # BGR
            gray = cv2.cvtColor(luminance(ia), cv2.COLOR_GRAY2BGR)
            faded = cv2.addWeighted(gray, 0.25, np.full_like(gray, 255), 0.75, 0)
            mask = (dmax > 4)[..., None]
            heat_img = np.where(mask, heat, faded)
            prefix = f"page-{i + 1}"
            cv2.imwrite(str(out_dir / f"{prefix}-original.png"), cv2.cvtColor(ia, cv2.COLOR_RGB2BGR))
            cv2.imwrite(str(out_dir / f"{prefix}-regenerated.png"), cv2.cvtColor(ib_cmp, cv2.COLOR_RGB2BGR))
            cv2.imwrite(str(out_dir / f"{prefix}-heatmap.png"), heat_img)
            ra, rb = pa.rect, pb.rect
            mad = float(diff.mean())
            pages.append(
                PageComparison(
                    page=i + 1,
                    original_size_pt=(round(ra.width, 3), round(ra.height, 3)),
                    regenerated_size_pt=(round(rb.width, 3), round(rb.height, 3)),
                    dimension_diff_pt=(round(rb.width - ra.width, 3), round(rb.height - ra.height, 3)),
                    rotation_original=pa.rotation,
                    rotation_regenerated=pb.rotation,
                    render_px=(ia.shape[1], ia.shape[0]),
                    regenerated_render_px=(ib.shape[1], ib.shape[0]),
                    dimensions_match=match and pa.rotation == pb.rotation,
                    mean_abs_diff=round(mad, 4),
                    mean_abs_diff_pct=round(mad / 255 * 100, 4),
                    max_abs_diff=int(diff.max()),
                    differing_pixels=differing,
                    differing_pixels_pct=round(differing / total * 100, 4),
                    ssim=round(s, 5),
                    images={
                        k: f"/api/pdf/{document_id}/{image_route}/pages/{i + 1}/{k}.png"
                        for k in ("original", "regenerated", "heatmap")
                    },
                )
            )
    finally:
        a_doc.close()
        b_doc.close()
    summary = {}
    if pages:
        summary = {
            "mean_ssim": round(float(np.mean([p.ssim for p in pages])), 5),
            "min_ssim": round(float(min(p.ssim for p in pages)), 5),
            "mean_differing_pixels_pct": round(float(np.mean([p.differing_pixels_pct for p in pages])), 4),
            "max_differing_pixels_pct": round(float(max(p.differing_pixels_pct for p in pages)), 4),
            "mean_abs_diff": round(float(np.mean([p.mean_abs_diff for p in pages])), 4),
            "duration_ms": round((time.perf_counter() - t0) * 1000, 1),
        }
    return ComparisonResult(
        document_id=document_id,
        dpi=dpi,
        threshold=threshold,
        ssim_method=SSIM_METHOD,
        pages=pages,
        page_count_original=count_a,
        page_count_regenerated=count_b,
        summary=summary,
        notes=notes,
    )
