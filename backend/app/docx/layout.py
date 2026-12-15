"""Layout analysis: extracted text spans -> flowing Word paragraphs.

Every structural decision here is inferred from geometry and is reported as
such: spans that share a baseline form a line; a large gap inside a line
becomes a tab stop; consecutive lines are merged into one paragraph only when
the line break was forced by the width, i.e. the next line's first word would
not have fitted on the previous line. Word then re-wraps the paragraph at the
same right boundary, so the line breaks reproduce while the text stays
editable (natural rewrap).

Vertical position is carried by exact line pitch + space before; horizontal
position by section margins, indents and tab stops. Nothing is positioned
absolutely.
"""

from __future__ import annotations

import re
import statistics
from collections import Counter
from dataclasses import dataclass, field

from ..schemas import Limitation
from .fonts import FontPlan, FontSet, _system_metrics
from .model import Block, Cell, DocModel, Paragraph, Run, Section, Table, TabStop
from .regions import FlowItem, segment

SLACK = 1.5  # points of extra width given to a single-line / centred paragraph (rounding headroom)
MIN_WRAP_MARGIN = 0.4  # a merged break must leave at least this much headroom on each side
BASELINE_TOL = 0.3  # spans whose baselines differ by < 0.3 x size share a line
TAB_GAP = 1.0  # gap > TAB_GAP x size (smaller of the two spans) becomes a tab
SPACE_GAP = 0.1  # gap > SPACE_GAP x size inserts a space
DEFAULT_DESCENT = 0.212  # em, when no metrics are known
DEFAULT_ASCENT = 0.905

_XML_BAD = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f￾￿\ud800-\udfff]")


def _near_white(hex6: str | None) -> bool:
    return bool(hex6) and all(int(hex6[i : i + 2], 16) >= 0xF0 for i in (0, 2, 4))


def clean_text(s: str) -> str:
    return _XML_BAD.sub("", s)


@dataclass
class Span:
    id: str
    text: str
    x0: float
    x1: float
    baseline: float
    size: float
    plan: FontPlan | None
    color: str | None
    cs: float  # per-character spacing in Word metrics (points)
    ws: float  # extra spacing on spaces, beyond cs (points)
    first_word: float  # width of the first word (PDF points)
    seq: int
    x1_trim: float = 0.0  # right edge without trailing spaces

    @property
    def family(self) -> str:
        return self.plan.family if self.plan else "Arial"

    @property
    def metrics(self):
        # no plan: Word renders the run in the default family (Arial)
        return self.plan.metrics if self.plan else _system_metrics("Arial", False, False)

    def word_adv(self, ch: str) -> float | None:
        m = self.metrics
        if m:
            a = m.advances.get(ord(ch))
            if a is not None:
                return a * _hp(self.size) / m.upm
        return None

    def descent(self) -> float:
        m = self.metrics
        return m.descent(self.size) if m else DEFAULT_DESCENT * self.size

    def ascent(self) -> float:
        m = self.metrics
        return m.ascent(self.size) if m else DEFAULT_ASCENT * self.size


def _hp(size: float) -> float:
    """Size as Word will render it (half-point steps)."""
    return max(1.0, round(size * 2) / 2)


@dataclass
class Piece:
    kind: str  # span | tab | space
    span: Span | None = None
    width: float = 0.0  # gap width for "space" pieces (points)
    ref: Span | None = None  # formatting reference for tab/space pieces
    tab_pos: float = 0.0  # absolute x of the tab stop


@dataclass
class Line:
    pieces: list[Piece]
    baseline: float
    x0: float
    x1: float
    x1_trim: float  # right edge without trailing spaces
    size: float  # dominant span size
    family: str
    has_tab: bool
    first_word: float
    ends_space: bool
    ascent: float
    descent: float
    ws: float  # dominant extra word spacing (justification evidence)

    @property
    def width(self) -> float:
        return self.x1 - self.x0

    @property
    def center(self) -> float:
        return (self.x0 + self.x1_trim) / 2

    @property
    def width_trim(self) -> float:
        return self.x1_trim - self.x0


@dataclass
class Para:
    lines: list[Line]
    mode: str = "left"  # left | center | right (until 2 lines, provisional)
    needs: list[float] = field(default_factory=list)  # right edge (or width, centred) needed to pull the next word up, per break

    def wrap_edge(self) -> float:
        """Right edge (centred: width) for Word: halfway between the longest line and the
        smallest edge at which a next word would have fitted, for the most headroom both ways."""
        content = max((l.width_trim if self.mode == 'center' else l.x1_trim) for l in self.lines)
        return (content + min(self.needs)) / 2 if self.needs else content + SLACK


def _median(v: list[float], default: float = 0.0) -> float:
    return statistics.median(v) if v else default


# ------------------------------------------------------------------ spans


def split_glyphs(glyphs: list, size: float) -> list[list]:
    """A text-trace span is one font state, not one line: it can continue on
    the next line or jump across a column gutter. Split it where the glyph
    origins leave the baseline, move backwards, or jump a tab-sized gap."""
    parts: list[list] = [[glyphs[0]]]
    for a, b in zip(glyphs, glyphs[1:]):
        adv = a[4] if a[4] is not None else 0.0
        gap = b[2] - (a[2] + adv)
        if abs(b[3] - a[3]) > 0.1 * size or b[2] < a[2] - 0.5 or gap > TAB_GAP * size:
            parts.append([b])
        else:
            parts[-1].append(b)
    return parts


def build_spans(e: dict, plan: FontPlan | None) -> list[Span]:
    size = float(e["properties"]["font_size"]["value"])
    parts = split_glyphs(e["properties"]["glyphs"]["value"], size)
    return [build_span(e, plan, g, f"{e['id']}" if len(parts) == 1 else f"{e['id']}#{i}") for i, g in enumerate(parts)]


def build_span(e: dict, plan: FontPlan | None, glyphs: list, sid: str) -> Span:
    P = e["properties"]
    # glyphs: [uc, gid, ox, oy, adv]
    size = float(P["font_size"]["value"])
    text = clean_text("".join(chr(g[0]) if g[0] > 0 else "�" for g in glyphs))
    ox = [g[2] for g in glyphs]
    last_adv = glyphs[-1][4] if glyphs[-1][4] is not None else 0.0
    x0, x1 = ox[0], ox[-1] + last_adv
    tmp = Span(sid, text, x0, x1, glyphs[0][3], size, plan, None, 0.0, 0.0, 0.0, e.get("seqno") or 0)
    # spacing fitted against the advances Word will use
    cs_vals, ws_vals = [], []
    for a, b in zip(glyphs, glyphs[1:]):
        if a[0] <= 0:
            continue
        adv = tmp.word_adv(chr(a[0]))
        if adv is None:
            adv = a[4]
        if adv is None:
            continue
        extra = (b[2] - a[2]) - adv
        (ws_vals if a[0] == 32 else cs_vals).append(extra)
    # Word spacing relative to character spacing comes from the glyph gaps; the
    # character spacing itself is fitted to the fragment's total extent (last
    # glyph's advance included), so the width Word lays out equals the PDF's -
    # it decides where Word wraps - also for 1-glyph fragments and substitutes.
    ws = statistics.fmean(ws_vals) - statistics.fmean(cs_vals) if ws_vals and cs_vals else 0.0
    word_total = 0.0
    for g in glyphs:
        adv = tmp.word_adv(chr(g[0])) if g[0] > 0 else None
        word_total += adv if adv is not None else (g[4] or 0.0)
    n_sp = sum(1 for g in glyphs if g[0] == 32)
    cs = ((x1 - x0) - word_total - ws * n_sp) / len(glyphs)
    # first word width (for the forced-break test)
    fw = x1 - x0
    for i, g in enumerate(glyphs):
        if i and g[0] == 32:
            fw = g[2] - x0
            break
    col = P.get("color_hex", {}).get("value")
    tmp.color = col[1:].upper() if col else None
    tmp.cs, tmp.ws, tmp.first_word = cs, ws, fw
    tmp.x1_trim = x1
    for g in reversed(glyphs):
        if g[0] != 32:
            tmp.x1_trim = g[2] + (g[4] if g[4] is not None else 0.0)
            break
    return tmp


# ------------------------------------------------------------------ lines


def build_lines(spans: list[Span], stats: Counter) -> list[Line]:
    spans = sorted(spans, key=lambda s: (s.baseline, s.x0))
    groups: list[list[Span]] = []
    for s in spans:
        g = groups[-1] if groups else None
        if g is not None:
            ref = max(g, key=lambda t: t.size)
            if abs(s.baseline - ref.baseline) <= BASELINE_TOL * min(s.size, ref.size):
                # overprinted duplicate (fake bold / shadow): same text drawn again nearby
                if any(t.text == s.text and abs(t.x0 - s.x0) < 0.25 * s.size for t in g):
                    stats["overprinted-spans-dropped"] += 1
                    continue
                g.append(s)
                continue
        groups.append([s])
    return [_make_line(sorted(g, key=lambda t: t.x0), stats) for g in groups]


def _make_line(g: list[Span], stats: Counter) -> Line:
    dom = max(g, key=lambda t: (t.size, len(t.text)))
    pieces: list[Piece] = []
    has_tab = False
    prev: Span | None = None
    for s in g:
        if prev is not None:
            gap = s.x0 - prev.x1
            small = min(s.size, prev.size)
            if gap > TAB_GAP * small:
                pieces.append(Piece("tab", ref=prev, tab_pos=s.x0))
                has_tab = True
                stats["tabs"] += 1
            elif gap > SPACE_GAP * small and not prev.text.endswith(" ") and not s.text.startswith(" "):
                pieces.append(Piece("space", ref=prev, width=gap))
                stats["gap-spaces"] += 1
        pieces.append(Piece("span", span=s))
        prev = s
    return Line(
        pieces=pieces,
        baseline=dom.baseline,
        x0=g[0].x0,
        x1=g[-1].x1,
        x1_trim=max(s.x1_trim for s in g),
        size=dom.size,
        family=dom.family,
        has_tab=has_tab,
        first_word=g[0].first_word,
        ends_space=g[-1].text.endswith(" "),
        ascent=max(s.ascent() for s in g),
        descent=max(s.descent() for s in g),
        ws=dom.ws,
    )


# ------------------------------------------------------------- paragraphs


def _space_w(line: Line) -> float:
    s = next((p.span for p in line.pieces if p.span), None)
    adv = s.word_adv(" ") if s else None
    return adv if adv is not None else 0.25 * line.size


def _mode_for(first: Line, nxt: Line) -> str | None:
    tol = 1.5
    if abs(nxt.x0 - first.x0) <= tol:
        return "left"
    if abs(nxt.center - first.center) <= tol:
        return "center"
    if abs(nxt.x1 - first.x1) <= tol:
        return "right"
    if abs(first.x0 - nxt.x0) <= 4 * first.size:
        return "left"  # first-line indent or hanging indent
    return None


def _can_join(p: Para, ln: Line) -> bool:
    last = p.lines[-1]
    if last.has_tab or ln.has_tab:
        return False
    if abs(ln.size - last.size) > 0.5 or ln.family != last.family:
        return False
    d = ln.baseline - last.baseline
    if not (0.8 * ln.size <= d <= 1.7 * ln.size):
        return False
    if len(p.lines) >= 2:
        pitch = p.lines[1].baseline - p.lines[0].baseline
        if abs(d - pitch) > max(0.5, 0.06 * ln.size):
            return False
    first = p.lines[0]
    if len(p.lines) == 1:
        mode = _mode_for(first, ln)
        if mode is None:
            return False
    else:
        mode = p.mode
        ref = p.lines[1]
        ok = {
            "left": abs(ln.x0 - ref.x0) <= 1.5,
            "center": abs(ln.center - ref.center) <= 1.5,
            "right": abs(ln.x1 - ref.x1) <= 1.5,
        }[mode]
        if not ok:
            return False
    # forced-break test: the next line's first word must not fit on the previous line
    # (same right boundary / wrap width that build_section gives the paragraph)
    lines = p.lines + [ln]
    # Word ignores trailing spaces when it fits a line, so trimmed edges are compared.
    if mode == "center":
        need = last.width_trim + _space_w(last) + ln.first_word
        content = max(x.width_trim for x in lines)
    else:
        need = last.x1_trim + _space_w(last) + ln.first_word
        content = max(x.x1_trim for x in lines)
    needs = p.needs + [need]
    if min(needs) <= content + 2 * MIN_WRAP_MARGIN:
        return False
    p.mode, p.needs = mode, needs
    return True


def group_paragraphs(lines: list[Line], stats: Counter) -> list[Para]:
    paras: list[Para] = []
    for ln in lines:
        if paras and _can_join(paras[-1], ln):
            paras[-1].lines.append(ln)
            stats["lines-merged"] += 1
        else:
            paras.append(Para([ln]))
    return paras


# ------------------------------------------------------------------- runs


def _run(s: Span, text: str, spacing: float, base_line: float) -> Run:
    plan = s.plan
    return Run(
        text=text,
        family=s.family,
        bold=plan.bold if plan else False,
        italic=plan.italic if plan else False,
        size=_hp(s.size),
        color=s.color,
        char_spacing=round(spacing * 20) / 20,
        baseline_shift=round((base_line - s.baseline) * 2) / 2,
        source_ids=[s.id],
    )


WS_SPLIT = 0.25  # extra word spacing (points) worth separate space runs


def _tw(v: float) -> float:
    """Round to what w:spacing can store (twips)."""
    return round(v * 20) / 20


CHUNK = 12  # characters per run when spacing is error-diffused


def _chunks(text: str) -> list[str]:
    """Split at spaces into pieces of about CHUNK characters (spaces kept)."""
    out, cur = [], ""
    for word in re.findall(r"\S+\s*|\s+", text):
        if cur and len(cur) + len(word) > CHUNK:
            out.append(cur)
            cur = ""
        cur += word
    return out + ([cur] if cur else [])


def _span_runs(s: Span, base_line: float, split_spaces: bool) -> list[Run]:
    """Runs for one fragment, so that Word places every word where the PDF has it.

    split_spaces=False (justified): Word stretches the spaces itself; only the
    character spacing is written. Otherwise large word spacing gets its own
    space runs, small word spacing is folded into the character spacing.
    w:spacing is stored in twips, so per-character rounding would add up along
    the line: each piece gets the rounded spacing that keeps the running total
    exact (error diffusion), which also bounds the error inside the line."""
    text = s.text
    n_sp = text.count(" ")
    if not split_spaces or not n_sp:
        return [_run(s, text, s.cs, base_line)]
    if abs(s.ws) >= WS_SPLIT:
        pieces = [(t, s.cs + s.ws if t.startswith(" ") else s.cs) for t in re.split(r"( +)", text) if t]
    else:
        per = s.cs + s.ws * n_sp / len(text)
        pieces = [(t, per) for t in _chunks(text)]
    runs, exact, written = [], 0.0, 0.0
    for t, sp in pieces:
        exact += sp * len(t)
        tw = _tw((exact - written) / len(t))
        written += tw * len(t)
        runs.append(_run(s, t, tw, base_line))
    return runs


def _line_runs(ln: Line, split_spaces: bool) -> list[Run]:
    runs: list[Run] = []
    for pc in ln.pieces:
        if pc.kind == "span":
            runs += _span_runs(pc.span, ln.baseline, split_spaces)
        elif pc.kind == "tab":
            runs.append(_run(pc.ref, "\t", 0.0, ln.baseline))
        else:  # gap rendered as a space whose width is fitted to the gap
            adv = pc.ref.word_adv(" ")
            if adv is None:
                adv = 0.25 * pc.ref.size
            runs.append(_run(pc.ref, " ", pc.width - adv, ln.baseline))
    return runs


def _merge_runs(runs: list[Run]) -> list[Run]:
    out: list[Run] = []
    for r in runs:
        if out and out[-1].same_format(r) and "\t" not in r.text and "\t" not in out[-1].text:
            out[-1].text += r.text
            out[-1].source_ids += [i for i in r.source_ids if i not in out[-1].source_ids]
        else:
            out.append(r)
    return out


# --------------------------------------------------------------- sections

SPACER = 1.0  # height of the empty paragraph Word needs around a table (points)


def _baseline_offset(line_pitch: float, ascent: float, descent: float) -> float:
    """Distance from the top of an exact-height Word line to its baseline.
    Word keeps the descent at the bottom of the line box (measured)."""
    return line_pitch - descent


def _spacer(before: float = 0.0) -> Paragraph:
    return Paragraph(runs=[], line=SPACER, before=max(0.0, before))


def layout_flow(spans: list[Span], left: float, right: float, y0: float | None, stats: Counter) -> tuple[list[Block], float, float]:
    """Flowing paragraphs in the area [left, right]. y0 = where the previous
    block ended (None: start at the first line's own top). Returns blocks,
    start y and end y, as Word will lay them out."""
    lines = build_lines(spans, stats)
    paras = group_paragraphs(lines, stats)
    out: list[Block] = []
    cur_y = y0
    start = y0
    for p in paras:
        ls = p.lines
        multi = len(ls) > 1
        pitch = _median([b.baseline - a.baseline for a, b in zip(ls, ls[1:])]) if multi else max(l.ascent + l.descent for l in ls)
        off = _baseline_offset(pitch, max(l.ascent for l in ls), max(l.descent for l in ls))
        top = ls[0].baseline - off
        if cur_y is None:
            start = cur_y = top
        before = top - cur_y
        if before < -0.01:
            stats["overlapping-paragraphs"] += 1
            before = 0.0
        before = max(0.0, before)
        cur_y += before + pitch * len(ls)

        justify = multi and p.mode == "left" and any(l.ws > 0.3 for l in ls[:-1])
        runs: list[Run] = []
        for i, ln in enumerate(ls):
            if i:
                prev_text = runs[-1].text if runs else ""
                if not prev_text.endswith((" ", "-", "\u00ad")):
                    ref = next(pc.span for pc in ln.pieces if pc.span)
                    runs.append(_run(ref, " ", ref.cs, ln.baseline))
            runs += _line_runs(ln, split_spaces=not justify)
        runs = _merge_runs(runs)

        para = Paragraph(runs=runs, line=pitch, before=before, line_count=len(ls))
        para.source_ids = [r_id for r in runs for r_id in r.source_ids]
        if p.mode == "center" and multi:
            c = _median([l.center for l in ls])
            w = p.wrap_edge()
            para.align = "center"
            para.left = c - w / 2 - left
            para.right = right - (c + w / 2)
        elif p.mode == "right" and multi:
            para.align = "right"
            para.left = min(l.x0 for l in ls) - SLACK - left
            para.right = right - max(l.x1 for l in ls)
        else:
            para.align = "both" if justify else "left"
            ref_x = ls[1].x0 if multi else ls[0].x0
            para.left = ref_x - left
            para.first_line = ls[0].x0 - ref_x
            para.right = min(right - p.wrap_edge(), right - max(l.x1_trim for l in ls)) if multi else 0.0
            para.tabs = [TabStop(pos=pc.tab_pos - left) for l in ls for pc in l.pieces if pc.kind == "tab"]
        stats["paragraphs"] += 1
        stats["runs"] += len(runs)
        out.append(para)
    return out, (start if start is not None else 0.0), (cur_y if cur_y is not None else 0.0)


def layout_items(items: list, left: float, right: float, y0: float | None, stats: Counter) -> tuple[list[Block], float, float]:
    """Lay out segmented items top to bottom: runs of flow items as paragraphs,
    region bands as a borderless one-row table (one cell per region)."""
    blocks: list[Block] = []
    cur = y0
    start = y0
    i = 0
    while i < len(items):
        it = items[i]
        if isinstance(it, FlowItem):
            spans: list[Span] = []
            while i < len(items) and isinstance(items[i], FlowItem):
                spans += items[i].spans
                i += 1
            b, st, end = layout_flow(spans, left, right, cur, stats)
            if start is None:
                start = st
            blocks += b
            cur = end
            continue
        i += 1
        regions = it.regions
        rights = [regions[k + 1].x0 for k in range(len(regions) - 1)] + [max(regions[-1].x1 + 2 * SLACK, right)]
        # pass 1: where each region's content naturally starts
        tops = [layout_items(r.items, r.x0, rr, None, Counter())[1] for r, rr in zip(regions, rights)]
        band_top = min(tops)
        if cur is None:
            cur = band_top - SPACER
            if start is None:
                start = cur
        gap = band_top - cur
        blocks.append(_spacer(gap - SPACER))
        content_top = cur + max(gap, SPACER)
        cells: list[Cell] = []
        ends: list[float] = []
        for r, rr in zip(regions, rights):
            b, _, end = layout_items(r.items, r.x0, rr, content_top, stats)
            if not b or isinstance(b[-1], Table):
                b.append(_spacer())
                end += SPACER
            cells.append(Cell(width=rr - r.x0, blocks=b))
            ends.append(end)
        blocks.append(Table(widths=[c.width for c in cells], rows=[cells], indent=regions[0].x0 - left))
        stats["layout-tables"] += 1
        cur = max(ends)
    return blocks, (start if start is not None else 0.0), (cur if cur is not None else 0.0)


def build_section(page: dict, spans: list[Span], stats: Counter) -> Section:
    x0b, y0b, x1b, y1b = page["cropbox"]
    width, height = x1b - x0b, y1b - y0b
    if not spans:
        return Section(page["number"], width, height, 36, 36, 36, 36, [Paragraph(runs=[], line=12)])
    margin_l = max(0.0, min(s.x0 for s in spans))
    margin_r = max(0.0, width - max(s.x1 for s in spans) - 2 * SLACK)
    items = segment(spans, stats)
    blocks, start, end = layout_items(items, margin_l, width - margin_r, None, stats)
    if isinstance(blocks[-1], Table):  # the section properties need a paragraph after it
        blocks.append(_spacer())
        end += SPACER
    margin_t = max(0.0, start)
    margin_b = max(0.0, min(36.0, height - end - 4.0))
    return Section(page["number"], width, height, margin_t, margin_b, margin_l, margin_r, blocks)


def build_model(data: dict, fonts: FontSet) -> tuple[DocModel, Counter, Counter, list[Limitation]]:
    stats: Counter = Counter()
    skipped: Counter = Counter()
    limitations: list[Limitation] = []
    by_page: dict[int, list[dict]] = {}
    for e in data["elements"]:
        by_page.setdefault(e["page"], []).append(e)
    sections: list[Section] = []
    size_votes: Counter = Counter()
    family_votes: Counter = Counter()
    for page in data["pages"]:
        pno = page["number"]
        spans: list[Span] = []
        rotated = 0
        for e in by_page.get(pno, []):
            if e["type"] != "text":
                if e["type"] in ("path", "image", "shading"):
                    skipped[e["type"]] += 1
                continue
            P = e["properties"]
            mode = P["render_mode"]["value"]
            if mode in ("invisible", "clip"):
                skipped[f"{mode}-text"] += 1
                continue
            dx, dy = P["direction"]["value"]
            if abs(dx - 1) > 1e-3 or abs(dy) > 1e-3:
                skipped["rotated-text"] += 1
                rotated += 1
                continue
            plan = fonts.for_element(e)
            parts = build_spans(e, plan)
            if len(parts) > 1:
                stats["spans-split-by-position"] += 1
            for s in parts:
                if not s.text.strip():
                    stats["blank-fragments"] += 1
                    continue
                if "�" in s.text:
                    stats["fragments-with-unmapped-glyphs"] += 1
                if _near_white(s.color):
                    stats["near-white-fragments"] += 1
                size_votes[_hp(s.size)] += len(s.text)
                family_votes[s.family] += len(s.text)
                spans.append(s)
        if rotated:
            limitations.append(
                Limitation(scope=f"page:{pno}", category="rotated-text", message=f"{rotated} rotated text span(s) not written yet (anchored text boxes are planned, M3).")
            )
        if page.get("rotation"):
            limitations.append(
                Limitation(
                    scope=f"page:{pno}",
                    category="page-rotation",
                    message=f"Page has /Rotate {page['rotation']}: Word pages cannot be rotated, so the section is laid out unrotated "
                    f"({page['cropbox'][2] - page['cropbox'][0]:.0f}x{page['cropbox'][3] - page['cropbox'][1]:.0f} pt).",
                )
            )
        sections.append(build_section(page, spans, stats))
    for kind, n in sorted(skipped.items()):
        if kind in ("path", "image", "shading"):
            limitations.append(
                Limitation(scope="document", category="not-yet-written", message=f"{n} {kind} element(s) not written yet (tables M2, images/shapes M3).")
            )
        elif kind.endswith("-text") and kind != "rotated-text":
            limitations.append(Limitation(scope="document", category="text", message=f"{n} {kind.replace('-', ' ')} span(s) not written (they do not paint)."))
    if stats["near-white-fragments"]:
        limitations.append(
            Limitation(
                scope="document",
                category="text",
                message=f"{stats['near-white-fragments']} text fragment(s) are white or near-white. They are written, but the fills behind them "
                "(header bars, table header cells) are not written yet (M2/M3), so they are invisible on a white page.",
            )
        )
    if stats["overlapping-paragraphs"]:
        limitations.append(
            Limitation(
                scope="document",
                category="layout",
                message=f"{stats['overlapping-paragraphs']} paragraph(s) overlap the one above in the PDF (overprint, or side-by-side text "
                "that region detection did not separate); placed below it instead.",
            )
        )
    model = DocModel(
        sections=sections,
        default_family=family_votes.most_common(1)[0][0] if family_votes else "Arial",
        default_size=size_votes.most_common(1)[0][0] if size_votes else 10.0,
    )
    return model, stats, skipped, limitations
