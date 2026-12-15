"""Text placement check: where Word put each extracted span.

For every horizontal text span in the extraction, find its first characters in
the Word-rendered PDF (nearest occurrence of the same character sequence) and
measure the offset of the first glyph origin. Complements pixel metrics: SSIM
also counts graphics the DOCX engine does not write yet, while this isolates
the text layout.
"""

from __future__ import annotations

import re
import statistics

import pymupdf

def align_pages(render_pdf, section_starts: list[int], aligned_pdf) -> tuple[dict[str, float], list[str]]:
    """One Word section = one PDF page, but a section that overflows adds
    pages. Keep only the first Word page of each section, so page i of the
    aligned copy is compared with PDF page i; report the overflow separately."""
    doc = pymupdf.open(render_pdf)
    try:
        total = doc.page_count
        starts = [s for s in section_starts if 1 <= s <= total]
        ends = starts[1:] + [total + 1]
        extra = [e - s - 1 for s, e in zip(starts, ends)]
        doc.select([s - 1 for s in starts])
        doc.save(aligned_pdf)
    finally:
        doc.close()
    notes = [f"Section {i + 1} (PDF page {i + 1}) runs onto {n} extra Word page(s); only its first page is compared." for i, n in enumerate(extra) if n > 0]
    stats = {
        "word_pages": total,
        "sections_overflowing": sum(1 for n in extra if n > 0),
        "extra_word_pages": sum(extra),
    }
    return stats, notes


KEY_LEN = 6
MAX_DIST = 40.0  # points; farther matches count as "not found"


def text_placement(data: dict, rendered_pdf) -> dict[str, float]:
    doc = pymupdf.open(rendered_pdf)
    dxs: list[float] = []
    dys: list[float] = []
    total = 0
    try:
        for pno in range(1, min(doc.page_count, data["page_count"]) + 1):
            chars = []
            for blk in doc[pno - 1].get_text("rawdict")["blocks"]:
                for ln in blk.get("lines", []):
                    for sp in ln["spans"]:
                        chars += [(c["c"], c["origin"][0], c["origin"][1]) for c in sp["chars"] if c["c"].strip()]
            hay = "".join(c[0] for c in chars)
            for e in data["elements"]:
                if e["type"] != "text" or e["page"] != pno:
                    continue
                P = e["properties"]
                dx, dy = P["direction"]["value"]
                if abs(dx - 1) > 1e-3 or abs(dy) > 1e-3 or P["render_mode"]["value"] in ("invisible", "clip"):
                    continue
                g = [x for x in P["glyphs"]["value"] if x[0] > 32]
                if not g:
                    continue
                total += 1
                key = "".join(chr(x[0]) for x in g[:KEY_LEN])
                ox, oy = g[0][2], g[0][3]
                best = None
                for m in re.finditer(re.escape(key), hay):
                    c = chars[m.start()]
                    d = abs(c[1] - ox) + abs(c[2] - oy)
                    if best is None or d < best[0]:
                        best = (d, c[1] - ox, c[2] - oy)
                if best and best[0] <= MAX_DIST:
                    dxs.append(abs(best[1]))
                    dys.append(abs(best[2]))
    finally:
        doc.close()
    out: dict[str, float] = {"text_spans_checked": total, "text_spans_found": len(dxs)}
    if dxs:
        out.update(
            {
                "text_dx_median_pt": round(statistics.median(dxs), 3),
                "text_dx_max_pt": round(max(dxs), 3),
                "text_dy_median_pt": round(statistics.median(dys), 3),
                "text_dy_max_pt": round(max(dys), 3),
                "text_within_1pt_pct": round(sum(1 for a, b in zip(dxs, dys) if a <= 1 and b <= 1) / total * 100, 2),
            }
        )
    return out
