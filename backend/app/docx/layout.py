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

import math
import re
import statistics
from collections import Counter
from dataclasses import dataclass, field, replace

from ..schemas import Limitation
from .fonts import FontPlan, FontSet, _system_metrics
from .model import Block, Cell, DocModel, ListDef, Paragraph, Run, Section, Table, TabStop, TextBox, iter_paragraphs
from .regions import FlowItem, segment
from .running import covers, find_running, inside, page_bands, separated
from .tables import GridTable, find_tables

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
    fields: list = field(default_factory=list)  # (start, end, instruction): characters that are a field's result
    marker: str | None = None  # a list marker split off the start of a fragment ("1.", "•")
    tag: str | None = None  # template: API field of the element (content control)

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


# a list marker at the start of a fragment, followed by spaces and text
MARKER = re.compile(r"^([\u2022\u00b7\u25cf\u25aa\u25a0\u25e6\u2023\u2043\u2013\u2212\-\*\ufffd]|\(?(?:\d{1,3}|[a-zA-Z]|[ivxlc]{2,5})[.)])( +)(?=\S)")


def build_spans(e: dict, plan: FontPlan | None) -> list[Span]:
    size = float(e["properties"]["font_size"]["value"])
    parts = split_glyphs(e["properties"]["glyphs"]["value"], size)
    out = []
    for i, g in enumerate(parts):
        sid = f"{e['id']}" if len(parts) == 1 else f"{e['id']}#{i}"
        m = MARKER.match("".join(chr(x[0]) if x[0] > 0 else "\ufffd" for x in g))
        if m:
            # the marker and its spaces as their own fragment: both keep their glyph
            # positions, so the line is unchanged; whether it is a list item is
            # decided per line (layout_flow)
            k = m.end()
            mk = build_span(e, plan, g[:k], sid)
            mk.marker = m.group(1)
            out += [mk, build_span(e, plan, g[k:], sid)]
        else:
            out.append(build_span(e, plan, g, sid))
    return out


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
            if abs(s.baseline - ref.baseline) <= BASELINE_TOL * min(s.size, ref.size) or _script(s, g):
                # overprinted duplicate (fake bold / shadow): same text drawn again nearby
                if any(t.text == s.text and abs(t.x0 - s.x0) < 0.25 * s.size for t in g):
                    stats["overprinted-spans-dropped"] += 1
                    continue
                g.append(s)
                continue
        groups.append([s])
    return [_make_line(sorted(g, key=lambda t: t.x0), stats) for g in groups]


SCRIPT_SIZE = 0.85  # a superscript / subscript is at most this size of its line's text
SCRIPT_SHIFT = 0.5  # ... and its baseline within this many ems of the line's


def _script(s: Span, g: list[Span]) -> bool:
    """s is a superscript or subscript of the line g (or g holds only one of s's):
    clearly smaller, near the baseline, and beside the line's text, not over it."""
    big = max([s, *g], key=lambda t: t.size)
    small = [t for t in (s, *g) if t is not big]
    if any(t.size > SCRIPT_SIZE * big.size or abs(t.baseline - big.baseline) > SCRIPT_SHIFT * big.size for t in small):
        return False
    return all(s.x1_trim <= t.x0 + 0.5 or t.x1_trim <= s.x0 + 0.5 for t in g)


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


def _item_start(ln: Line) -> int:
    """Pieces taken by a list marker at the start of the line (0: not a list item)."""
    pcs = ln.pieces
    if not pcs or pcs[0].kind != "span" or not pcs[0].span.marker:
        return 0
    k = 2 if len(pcs) > 2 and pcs[1].kind == "space" else 1
    return k if k < len(pcs) and pcs[k].kind == "span" else 0


def _can_join(p: Para, ln: Line) -> bool:
    last = p.lines[-1]
    if _item_start(ln):
        return False  # a list item starts a paragraph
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
        mode = "left" if _item_start(first) and abs(first.x0 - ln.x0) <= 4 * first.size else _mode_for(first, ln)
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
        tag=s.tag,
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


def _with_fields(s: Span, runs: list[Run]) -> list[Run]:
    """Split the runs of a span at its field ranges (spacing kept per piece)."""
    if not s.fields:
        return runs
    cuts = sorted({c for a, b, _ in s.fields for c in (a, b)})
    out: list[Run] = []
    pos = 0
    for r in runs:
        start, end = pos, pos + len(r.text)
        pos = end
        edges = [start] + [c for c in cuts if start < c < end] + [end]
        for a, b in zip(edges, edges[1:]):
            piece = Run(**{**r.__dict__, "text": r.text[a - start : b - start], "source_ids": list(r.source_ids)})
            piece.field = next((f for fa, fb, f in s.fields if fa <= a and b <= fb), None)
            out.append(piece)
    return out


def _line_runs(ln: Line, split_spaces: bool) -> list[Run]:
    runs: list[Run] = []
    spans = [pc.span for pc in ln.pieces]
    for i, pc in enumerate(ln.pieces):
        if pc.kind == "span":
            runs += _with_fields(pc.span, _span_runs(pc.span, ln.baseline, split_spaces))
            continue
        if pc.kind == "tab":
            r = _run(pc.ref, "\t", 0.0, ln.baseline)
        else:  # gap rendered as a space whose width is fitted to the gap
            adv = pc.ref.word_adv(" ")
            if adv is None:
                adv = 0.25 * pc.ref.size
            r = _run(pc.ref, " ", pc.width - adv, ln.baseline)
        # a gap belongs to a field only inside it (both neighbours tagged alike); a tab never
        before = next((s for s in reversed(spans[:i]) if s), None)
        after = next((s for s in spans[i + 1 :] if s), None)
        r.tag = before.tag if pc.kind != "tab" and before and after and before.tag == after.tag else None
        runs.append(r)
    for r in runs:
        if r.field:
            r.tag = None  # PAGE / NUMPAGES results are Word's, not data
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

CAP_HEIGHT = 0.75  # em: glyph height a shortened line box must keep above the baseline
SPACER = 1.0  # height of the empty paragraph Word needs around a table (points)


BASELINE = 0.8  # Word puts the baseline of an exact-height line at 80% of its height


def _baseline_offset(line_pitch: float) -> float:
    """Distance from the top of an exact-height Word line to its baseline: 0.8 x the
    line height, whatever the font (measured with Arial and Times New Roman at
    6-28 pt, lines of 1-2 em: within 0.1 pt). It is not the font's descent."""
    return BASELINE * line_pitch


def _spacer(before: float = 0.0) -> Paragraph:
    return Paragraph(runs=[], line=SPACER, before=max(0.0, before))


MIN_SPACER = 0.1  # smallest exact line Word is given (points; 2 twips)


def _gap_spacer(gap: float) -> tuple[Paragraph, float]:
    """The empty paragraph Word needs before a table, filling a vertical gap:
    a gap smaller than SPACER gets a shorter line, so the table is not pushed down.
    Returns the paragraph and the height it takes."""
    line = max(MIN_SPACER, min(SPACER, gap))
    return Paragraph(runs=[], line=line, before=max(0.0, gap - line)), max(gap, line)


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
        off = _baseline_offset(pitch)
        top = ls[0].baseline - off
        if cur_y is None:
            start = cur_y = top
        before = top - cur_y
        if before < -0.01 and not multi:
            # a one-line paragraph whose line box (font ascent + descent) reaches into
            # the block above: shorten the exact line height so its top moves down
            # and the baseline stays where it is (the baseline sits at 0.8 x the
            # height); the glyphs above the baseline (cap height) must still fit
            floor = CAP_HEIGHT * ls[0].size / BASELINE
            short = max(floor, pitch + before / BASELINE)
            if short < pitch - 1e-6:
                before += BASELINE * (pitch - short)
                pitch = short
                stats["line-boxes-shortened"] += 1
        if before < -0.01:
            stats["overlapping-paragraphs"] += 1
            before = 0.0
        # Word stores the line height and the space before in whole twips: lay out
        # with the stored values, so each paragraph's space before absorbs the
        # rounding of the ones above instead of letting it add up down the page
        pitch = max(MIN_SPACER, _tw(pitch))
        before = _tw(max(0.0, ls[0].baseline - _baseline_offset(pitch) - cur_y)) if before > 0 else 0.0
        para_y = cur_y
        cur_y += before + pitch * len(ls)

        justify = multi and p.mode == "left" and any(l.ws > 0.3 for l in ls[:-1])
        item = _item(p)
        if item is None and _item_start(ls[0]):
            stats["list-markers-kept-as-text"] += 1
        runs: list[Run] = []
        for i, ln in enumerate(ls):
            if i:
                prev_text = runs[-1].text if runs else ""
                if not prev_text.endswith((" ", "-", "\u00ad")):
                    ref = next(pc.span for pc in ln.pieces if pc.span)
                    sp = _run(ref, " ", ref.cs, ln.baseline)
                    sp.tag = ref.tag if runs and runs[-1].tag == ref.tag else None
                    runs.append(sp)
            runs += _line_runs(ln, split_spaces=not justify)
        runs = _merge_runs(runs)

        para = Paragraph(runs=runs, line=pitch, before=before, line_count=len(ls), y=para_y)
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
            edge = p.wrap_edge()
            if justify:
                # justified lines end at the box edge, but stretched: Word measures them with
                # natural spaces, so a next word that missed by less than the stretch would fit
                edge = min(edge, max(l.x1_trim for l in ls) + SLACK)
            para.right = min(right - edge, right - max(l.x1_trim for l in ls)) if multi else 0.0
            para.tabs = [TabStop(pos=pc.tab_pos - left) for l in ls for pc in l.pieces if pc.kind == "tab"]
        if item is not None:
            # Word draws the marker at the first-line position and tabs to the next
            # stop: the hanging indent, or a stop where the PDF's text starts
            item.literal = (para.runs, para.align, para.left, para.first_line, para.tabs)
            first = replace(ls[0], pieces=ls[0].pieces[item.skip :])
            item_runs: list[Run] = []
            for i, ln in enumerate([first, *ls[1:]]):
                if i and not item_runs[-1].text.endswith((" ", "-", "\u00ad")):
                    ref = next(pc.span for pc in ln.pieces if pc.span)
                    item_runs.append(_run(ref, " ", ref.cs, ln.baseline))
                item_runs += _line_runs(ln, split_spaces=not justify)
            para.runs = _merge_runs(item_runs)
            para.item = item
            para.align = "both" if justify else "left"
            para.left = item.left_x - left
            para.first_line = item.marker_x - item.left_x
            tabs = para.tabs if multi or p.mode == "left" else []
            if abs(item.text_x - item.left_x) > 0.25:
                tabs = [*tabs, TabStop(pos=item.text_x - left)]
            para.tabs = sorted(tabs, key=lambda t: t.pos)
        stats["paragraphs"] += 1
        stats["runs"] += len(runs)
        out.append(para)
    return out, (start if start is not None else 0.0), (cur_y if cur_y is not None else 0.0)


@dataclass
class Item:
    """A list item's marker, as found in the PDF."""

    fmt: str  # bullet | decimal | lowerLetter | upperLetter | lowerRoman | upperRoman
    lvl_text: str  # "%1." / "(%1)" / the bullet character
    value: int
    marker_x: float
    text_x: float
    span: Span  # the marker fragment (its font is the marker's)
    skip: int  # line pieces taken by the marker
    left_x: float = 0.0  # where the continuation lines start (one line: the text)
    inferred: bool = False  # an unmapped glyph taken as a bullet
    literal: tuple = ()  # the paragraph as plain text: runs, align, left, first_line, tabs


_ROMAN = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100}


def _roman(t: str) -> int | None:
    v = [_ROMAN.get(c) for c in t.lower()]
    if None in v:
        return None
    return sum(-a if a < b else a for a, b in zip(v, v[1:] + [0]))


def parse_marker(m: str) -> tuple[str, str, int] | None:
    """(numFmt, lvlText, value) of a marker, or None."""
    if len(m) == 1 and not m.isalnum():
        return ("bullet", "\u2022" if m == "\ufffd" else m, 1)
    pre = "(" if m.startswith("(") else ""
    core, post = m[len(pre) : -1], m[-1]
    if pre and post != ")":
        return None
    lvl = f"{pre}%1{post}"
    if core.isdigit():
        return None if (len(core) > 1 and core.startswith("0")) else ("decimal", lvl, int(core))
    if len(core) == 1:
        return ("lowerLetter" if core.islower() else "upperLetter", lvl, ord(core.lower()) - 96)
    r = _roman(core)
    return ("lowerRoman" if core.islower() else "upperRoman", lvl, r) if r else None


def _item(p: Para) -> Item | None:
    """The paragraph as a list item: a marker, then text whose continuation lines
    start where the first line's text does; the marker must end before the text
    (Word tabs from the marker to the hanging indent)."""
    first = p.lines[0]
    k = _item_start(first)
    if not k or p.mode != "left":
        return None
    mk = first.pieces[0].span
    parsed = parse_marker(mk.marker)
    if parsed is None:
        return None
    text_x = first.pieces[k].span.x0
    conts = p.lines[1:]
    left_x = conts[0].x0 if conts else text_x
    if any(abs(l.x0 - left_x) > 1.5 for l in conts):
        return None
    w = sum((mk.word_adv(c) or 0.6 * mk.size) for c in mk.marker)
    if mk.x0 + w + 0.5 > text_x:
        return None
    fmt, lvl, value = parsed
    return Item(fmt, lvl, value, mk.x0, text_x, mk, k, left_x, inferred=mk.marker == "\ufffd")


def assign_lists(paras, stats: Counter) -> list[ListDef]:
    """Word lists for the list items, in document order. Bullets of one look share
    a list; a numbered item continues the most recent list of its look whose last
    value is one less, otherwise it starts a new list at its own value."""
    def look_of(it: Item) -> tuple:
        s = it.span
        return (it.fmt, it.lvl_text, s.family, _hp(s.size), s.plan.bold if s.plan else False, s.color)

    paras = [p for p in paras if p.item is not None]
    looks = [look_of(p.item) for p in paras]
    keep = []
    for i, (para, look) in enumerate(zip(paras, looks)):
        it = para.item
        if it.fmt == "bullet" and it.lvl_text in "\u2022\u25cf\u25aa\u25a0\u25e6\u2023\u2043" and not it.inferred:
            keep.append(True)
            continue
        # a numbered item (or a dash / unmapped bullet) needs a neighbour in its column:
        # the previous value before it, or the next value after it
        same = lambda j: looks[j] == look and abs(paras[j].item.marker_x - it.marker_x) <= 1.5
        if it.fmt == "bullet":
            keep.append(any(same(j) for j in range(len(paras)) if j != i))
        else:
            keep.append(
                any(same(j) and paras[j].item.value == it.value - 1 for j in range(i))
                or any(same(j) and paras[j].item.value == it.value + 1 for j in range(i + 1, len(paras)))
            )
    defs: list[ListDef] = []
    last: dict[int, int] = {}  # numId -> last value
    by_look: dict[tuple, list[ListDef]] = {}
    for para, look, ok in zip(paras, looks, keep):
        it = para.item
        para.item = None
        if not ok:
            para.runs, para.align, para.left, para.first_line, para.tabs = it.literal
            stats["list-markers-kept-as-text"] += 1
            continue
        s = it.span
        bold = look[4]
        cands = by_look.setdefault(look, [])
        ld = None
        if it.fmt == "bullet":
            ld = cands[0] if cands else None
        else:
            ld = next((d for d in reversed(cands) if last[d.num_id] == it.value - 1), None)
        if ld is None:
            ld = ListDef(
                num_id=len(defs) + 1, fmt=it.fmt, lvl_text=it.lvl_text, start=it.value,
                left=para.left, hanging=-para.first_line, family=s.family, size=_hp(s.size), color=s.color, bold=bold,
            )
            defs.append(ld)
            cands.append(ld)
        last[ld.num_id] = it.value
        para.num = ld.num_id
        stats["list-items-numbered" if it.fmt != "bullet" else "list-items-bulleted"] += 1
        if it.inferred:
            stats["list-bullets-inferred"] += 1
    stats["lists"] = len(defs)
    return defs


def _bw(b) -> float:
    """Border width as Word stores it (eighths of a point, 2..96)."""
    return max(2, min(96, round(b.width * 8))) / 8 if b is not None else 0.0


def layout_table(t: GridTable, left: float, y0: float | None, stats: Counter) -> tuple[list[Block], float, float]:
    """A detected table: a spacer paragraph up to its top, then a w:tbl whose
    rows are at least as tall as in the PDF (they grow with their content).
    Cell text is laid out like any other area, relative to its row's top."""
    blocks: list[Block] = []
    # Word draws a row's top border inside the row, on top of its height, starts
    # cell content below it and right of the left border, and draws the last row's
    # bottom border below the table (measured). A PDF rule is centred on its line,
    # so each Word row boundary sits half a border width above the PDF's.
    nr = len(t.rows)
    tb = [max((_bw(tc.borders.get("top")) for tc in row), default=0.0) for row in t.rows]
    bb = max((_bw(tc.borders.get("bottom")) for tc in t.rows[-1]), default=0.0)
    e = [t.ys[k] - tb[k] / 2 for k in range(nr)] + [t.ys[nr] - bb / 2]
    top = e[0]
    cur = y0
    if cur is None:
        cur = top - SPACER
    start = cur
    gap = top - cur
    sp, used = _gap_spacer(gap)
    sp.y = cur
    blocks.append(sp)
    if gap < MIN_SPACER - 0.01:
        stats["tables-overlapping-above"] += 1
    shift = cur + used - top  # Word's table top minus the PDF's
    rows: list[list[Cell]] = []
    heights: list[float | None] = []
    for row in t.rows:
        r = row[0].r
        min_h = max(1.0, e[r + 1] - e[r] - tb[r])  # trHeight: row height without its top border
        content_top = e[r] + tb[r]
        need = min_h
        cells: list[Cell] = []
        for tc in row:
            cx0, cx1 = t.xs[tc.c], t.xs[tc.c + tc.span]
            b: list[Block] = []
            if tc.spans and tc.vmerge != "continue":
                b, _, end = layout_items(segment(tc.spans, stats, depth=1), cx0 + _bw(tc.borders.get("left")), cx1, content_top, stats)
                if tc.align != "left" and len(b) == 1 and isinstance(b[0], Paragraph) and not b[0].tabs:
                    # aligned like its column, so a longer value grows away from the aligned edge
                    p = b[0]
                    p.align, p.first_line = tc.align, 0.0
                    if tc.align == "right":
                        p.left, p.right = 0.0, max(0.0, cx1 - max(s.x1_trim for s in tc.spans))
                    else:
                        c = (min(s.x0 for s in tc.spans) + max(s.x1_trim for s in tc.spans)) / 2
                        p.left, p.right = max(0.0, 2 * (c - cx0) - (cx1 - cx0)), max(0.0, (cx1 - cx0) - 2 * (c - cx0))
                    stats[f"table-cells-aligned-{tc.align}"] += 1
                if not tc.vmerge:
                    need = max(need, end - content_top)
            cells.append(Cell(width=cx1 - cx0, blocks=b, span=tc.span, vmerge=tc.vmerge, borders=dict(tc.borders), shading=tc.shading))
        rows.append(cells)
        heights.append(min_h)
        shift += need - min_h
    shift += e[nr] + bb - t.ys[nr]
    blocks.append(
        Table(
            widths=[b - a for a, b in zip(t.xs, t.xs[1:])],
            rows=rows,
            indent=t.x0 - left,
            kind="grid",
            row_heights=heights,
            header_rows=t.header_rows,
            source_ids=sorted(t.path_ids),
        )
    )
    stats["grid-tables"] += 1
    return blocks, start, t.y1 + shift


def _layout_flow_with_tables(items: list, left: float, right: float, y0: float | None, stats: Counter) -> tuple[list[Block], float, float]:
    """Flowing text with tables among it, top to bottom."""
    tables = sorted((s for s in items if isinstance(s, GridTable)), key=lambda t: t.y0)
    text = [s for s in items if not isinstance(s, GridTable)]
    if not tables:
        return layout_flow(text, left, right, y0, stats)
    blocks: list[Block] = []
    cur, start = y0, y0
    for t in tables:
        above = [s for s in text if s.baseline - 0.7 * s.size < t.y0]
        text = [s for s in text if s.baseline - 0.7 * s.size >= t.y0]
        if above:
            b, st, end = layout_flow(above, left, right, cur, stats)
            start = st if start is None else start
            blocks += b
            cur = end
        b, st, end = layout_table(t, left, cur, stats)
        start = st if start is None else start
        blocks += b
        cur = end
    if text:
        b, st, end = layout_flow(text, left, right, cur, stats)
        blocks += b
        cur = end
    return blocks, (start if start is not None else 0.0), (cur if cur is not None else 0.0)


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
            b, st, end = _layout_flow_with_tables(spans, left, right, cur, stats)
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
        sp, used = _gap_spacer(gap)
        sp.y = cur
        blocks.append(sp)
        content_top = cur + used
        cells: list[Cell] = []
        ends: list[float] = []
        for r, rr in zip(regions, rights):
            b, _, end = layout_items(r.items, r.x0, rr, content_top, stats)
            if not b:
                b.append(_spacer())
                end += SPACER
            elif isinstance(b[-1], Table):
                # a cell must end with a paragraph; after a nested table Word gives
                # that end-of-cell paragraph no height (measured)
                b.append(_spacer())
            cells.append(Cell(width=rr - r.x0, blocks=b))
            ends.append(end)
        blocks.append(Table(widths=[c.width for c in cells], rows=[cells], indent=regions[0].x0 - left))
        stats["layout-tables"] += 1
        cur = max(ends)
    return blocks, (start if start is not None else 0.0), (cur if cur is not None else 0.0)


def build_section(page: dict, spans: list, stats: Counter, frame: list | None = None) -> Section:
    """spans: text fragments and detected tables (GridTable) of one page.
    frame: also these spans (running header/footer) set the left/right margins."""
    x0b, y0b, x1b, y1b = page["cropbox"]
    width, height = x1b - x0b, y1b - y0b
    if not spans:
        return Section(page["number"], width, height, 36, 36, 36, 36, [Paragraph(runs=[], line=12, y=36.0)])
    edge = [*spans, *(frame or [])]
    margin_l = max(0.0, min(s.x0 for s in edge))
    margin_r = max(0.0, width - max(s.x1 for s in edge) - 2 * SLACK)
    items = segment(spans, stats)
    blocks, start, end = layout_items(items, margin_l, width - margin_r, None, stats)
    if isinstance(blocks[-1], Table):  # the section properties need a paragraph after it
        blocks.append(_spacer())
        blocks[-1].y = end
        end += SPACER
    margin_t = max(0.0, start)
    margin_b = max(0.0, min(36.0, height - end - 4.0))
    return Section(page["number"], width, height, margin_t, margin_b, margin_l, margin_r, blocks)


def rotated_textbox(e: dict, plan: FontPlan | None, stats: Counter, tag: str | None = None) -> TextBox | None:
    """Rotated text as a text box: the glyph origins are taken into the text's
    own frame (x along the writing direction, y down from the baseline), laid
    out like flowing text there, and the frame is rotated back onto the page."""
    P = e["properties"]
    dx, dy = P["direction"]["value"]
    n = math.hypot(dx, dy) or 1.0
    dx, dy = dx / n, dy / n
    glyphs = P["glyphs"]["value"]
    if not glyphs:
        return None
    ox, oy = glyphs[0][2], glyphs[0][3]
    local = [[g[0], g[1], (g[2] - ox) * dx + (g[3] - oy) * dy, -(g[2] - ox) * dy + (g[3] - oy) * dx, *g[4:]] for g in glyphs]
    e2 = {**e, "properties": {**P, "glyphs": {"value": local}}}
    spans = [sp for sp in build_spans(e2, plan) if sp.text.strip()]
    if not spans:
        return None
    for sp in spans:
        sp.tag = tag
    # exactly the text's width: the box does not wrap (bodyPr wrap="none"), and Word
    # pushes the text to the far end of a wider frame at 270 degrees (measured)
    w = max(sp.x1 for sp in spans)
    paras, top, bottom = layout_flow(spans, 0.0, w + 2 * SLACK, None, Counter())
    h = bottom - top
    # centre of the local frame [0, w] x [top, bottom], mapped back to the page
    cu, cv = w / 2, (top + bottom) / 2
    cx, cy = ox + cu * dx - cv * dy, oy + cu * dy + cv * dx
    stats["text-boxes"] += 1
    return TextBox(
        x=cx - w / 2,
        y=cy - h / 2,
        w=w,
        h=h,
        rotation=math.degrees(math.atan2(dy, dx)) % 360,
        paragraphs=[b for b in paras if isinstance(b, Paragraph)],
        seq=e.get("seqno") or 0,
        source_ids=[e["id"]],
    )


def _pv(e: dict, k: str):
    x = e["properties"].get(k)
    return x.get("value") if isinstance(x, dict) else x


KEPT_REASONS = {
    "touches-body": "it is not separated from the body text by a gap (or the page has no other text)",
    "covered": "a body object or picture lies over its text (Word draws headers and footers below the body's objects)",
    "too-tall": "it reaches below the body's top margin",
}


def _running_section(page: dict, running, pi: int, spans: list, tables: list, objs: list, stats: Counter, kept: Counter, build=None, anchor_body=None) -> Section:
    """The page's section, with its running header/footer bands moved into
    header/footer blocks where they are clear of the body (see running.py).
    Objects inside a band's zone go with it; the rest are anchored in the body.
    build(page, body_items, stats, frame) lays out the body (build_section);
    anchor_body(section, objs) anchors the body's objects (floats.anchor)."""
    from .floats import anchor

    build = build or build_section
    anchor_body = anchor_body or anchor

    H = page["cropbox"][3] - page["cropbox"][1]
    bands = page_bands(running, pi, spans)
    rejected: dict[str, str] = {}
    while True:
        body, rest, parts = spans, objs, {}
        for b in bands:
            if b.kind in rejected:
                continue
            ids = {id(s) for s in b.spans}
            remaining = [s for s in body if id(s) not in ids]
            zone = separated(b, remaining, tables)
            mine = [o for o in rest if zone is not None and inside(o, zone)]
            others = [o for o in rest if not (zone is not None and inside(o, zone))]
            if zone is None or any(covers(o, b) for o in others):
                rejected[b.kind] = "touches-body" if zone is None else "covered"
                continue
            body, rest, parts[b.kind] = remaining, others, (b, mine)
        st = Counter()
        section = build(page, [*body, *tables], st, frame=spans)
        right = section.width - section.margin_right
        fits = True
        for kind, (b, mine) in parts.items():
            blocks, start, end = layout_items(segment(b.spans, st), section.margin_left, right, None, st)
            if kind == "header":
                # Word pushes the body down below a header that reaches past the top margin
                if end > section.margin_top + 0.5:
                    rejected[kind] = "too-tall"
                    fits = False
                    break
                section.header, section.header_dist = blocks, max(0.0, start)
            else:
                section.margin_bottom = max(0.0, min(section.margin_bottom, H - start))
                section.footer, section.footer_dist = blocks, max(0.0, H - end)
        if fits:
            break
    stats.update(st)
    for kind in ("header", "footer"):
        if kind in parts:
            b, mine = parts[kind]
            anchor(section, mine, getattr(section, kind))
            stats[f"{kind}-pages"] += 1
            stats[f"{kind}-objects"] += len(mine)
        elif kind in rejected:
            stats[f"{kind}-kept-in-body"] += 1
            kept[(kind, rejected[kind])] += 1
    anchor_body(section, rest)
    return section


class RulePlanner:
    """Page structure decided by rules: tables from ruling lines and fills
    (tables.py), side-by-side regions (regions.py), running headers/footers.
    The AI engine (docx/ai/) supplies another planner with the same two steps."""

    name = "rules"

    def tables(self, pi: int, page: dict, paths: list, clips: dict, spans: list, W: float, H: float, stats: Counter):
        return find_tables(paths, clips, spans, W, H, stats)

    def section(self, page: dict, running, pi: int, spans: list, tables: list, floats: list, stats: Counter, kept: Counter) -> Section:
        return _running_section(page, running, pi, spans, tables, floats, stats, kept)


def collect_pages(data: dict, fonts: FontSet, tags: dict[str, str], stats: Counter, skipped: Counter):
    """Per page: (spans, paths, images/shadings, rotated text boxes), plus the
    size and family votes (characters per value) for the document defaults."""
    by_page: dict[int, list[dict]] = {}
    for e in data["elements"]:
        by_page.setdefault(e["page"], []).append(e)
    size_votes: Counter = Counter()
    family_votes: Counter = Counter()
    collected = []
    for page in data["pages"]:
        pno = page["number"]
        spans: list[Span] = []
        paths: list[dict] = []
        others: list[dict] = []
        boxes: list[TextBox] = []
        collected.append((spans, paths, others, boxes))
        for e in by_page.get(pno, []):
            if e["type"] != "text":
                if e["type"] == "path":
                    paths.append(e)
                elif e["type"] in ("image", "shading"):
                    others.append(e)
                continue
            P = e["properties"]
            mode = P["render_mode"]["value"]
            if mode in ("invisible", "clip"):
                skipped[f"{mode}-text"] += 1
                continue
            dx, dy = P["direction"]["value"]
            plan = fonts.for_element(e)
            if abs(dx - 1) > 1e-3 or abs(dy) > 1e-3:
                tb = rotated_textbox(e, plan, stats, tags.get(e["id"]))
                if tb is None:
                    stats["blank-fragments"] += 1  # only spaces
                else:
                    boxes.append(tb)
                continue
            parts = build_spans(e, plan)
            for s in parts:
                s.tag = tags.get(e["id"])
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
    return collected, size_votes, family_votes


def build_model(data: dict, fonts: FontSet, read=None, raster=None, tags: dict[str, str] | None = None, planner=None) -> tuple[DocModel, Counter, Counter, list[Limitation]]:
    """read: asset reader of the extraction dir (images); raster: fallback.Rasterizer
    for areas Word cannot draw natively. None leaves them out (reported).
    tags: element id -> API field tag (template); its runs become content controls.
    planner: who decides tables and page structure (RulePlanner by default)."""
    tags = tags or {}
    planner = planner or RulePlanner()
    from .fallback import missing_areas, render_written
    from .floats import ImageCache, Leftover, image_picture, path_shape, release_cell_fills, soft_masked
    from .model import Picture, Shape

    images = ImageCache(data, read) if read else None
    omitted: list[Leftover] = []  # not written at all
    pictured: list[Leftover] = []  # written as pictures of their area
    stats: Counter = Counter()
    skipped: Counter = Counter()
    limitations: list[Limitation] = []
    clips = {e["id"]: e for e in data["elements"] if e["type"] == "clip"}
    sections: list[Section] = []
    kept_bands: Counter = Counter()  # (header|footer, reason) -> pages
    collected, size_votes, family_votes = collect_pages(data, fonts, tags, stats, skipped)
    heights = [p["cropbox"][3] - p["cropbox"][1] for p in data["pages"]]
    running = find_running([c[0] for c in collected], heights, stats)
    for pi, page in enumerate(data["pages"]):
        pno = page["number"]
        spans, paths, others, boxes = collected[pi]
        if page.get("rotation"):
            limitations.append(
                Limitation(
                    scope=f"page:{pno}",
                    category="page-rotation",
                    message=f"Page has /Rotate {page['rotation']}: Word pages cannot be rotated, so the section is laid out unrotated "
                    f"({page['cropbox'][2] - page['cropbox'][0]:.0f}x{page['cropbox'][3] - page['cropbox'][1]:.0f} pt).",
                )
            )
        x0b, y0b, x1b, y1b = page["cropbox"]
        tables, spans = planner.tables(pi, page, paths, clips, spans, x1b - x0b, y1b - y0b, stats)
        used = set().union(*(t.path_ids for t in tables)) if tables else set()
        stats["paths-in-tables"] += sum(1 for e in paths if e["id"] in used)
        W, H = x1b - x0b, y1b - y0b
        masks = [tuple(e["bbox"]) for e in others if e["type"] == "image" and _pv(e, "role") == "soft-mask-content"]
        floats: list = []
        left: list[Leftover] = []
        masked: list[Leftover] = []
        for e in paths:
            if e["id"] in used:
                continue
            if masks and "fill" in (_pv(e, "paint") or "") and float(_pv(e, "fill_opacity") or 1.0) < 0.5 and soft_masked(e, masks):
                masked.append(Leftover(e["id"], "path", tuple(e["bbox"]), e.get("seqno") or 0, "translucent fill painted through a soft mask (a shadow)"))
                continue
            o = path_shape(e, clips, W, H, stats)
            if isinstance(o, Leftover):
                left.append(o)
            elif o is not None:
                stats["shapes"] += 1
                floats.append(o)
        for e in others:
            if e["type"] == "shading":
                left.append(Leftover(e["id"], "shading", tuple(e["bbox"]), e.get("seqno") or 0, "shading (gradient)"))
                continue
            if images is None:
                left.append(Leftover(e["id"], "image", tuple(e["bbox"]), e.get("seqno") or 0, "no asset reader"))
                continue
            o = image_picture(e, clips, images, stats)
            if isinstance(o, Leftover):
                left.append(o)
            elif o is not None:
                floats.append(o)
        # what has no native Word form: pictures of what the written objects do not reproduce
        left += masked
        if left:
            a = raster.page_rgb(pno, W, H) if raster is not None else None
            if a is None:
                omitted += left
            else:
                table_shapes = [o for e in paths if e["id"] in used for o in [path_shape(e, clips, W, H, Counter())] if isinstance(o, Shape)]
                b = render_written(W, H, floats + table_shapes, a.shape[:2])
                top = max((o.seq for o in floats), default=0) + 1
                for k, (box, png, px) in enumerate(missing_areas(a, b)):
                    ids = [o.id for o in left if o.bbox[0] < box[2] and box[0] < o.bbox[2] and o.bbox[1] < box[3] and box[1] < o.bbox[3]]
                    floats.append(
                        Picture(
                            x=box[0], y=box[1], w=box[2] - box[0], h=box[3] - box[1], data=png, ext="png",
                            seq=top + k, source_ids=ids, name=f"area-p{pno}-{k + 1}.png",
                        )
                    )
                    stats["fallback-pictures"] += 1
                    stats["fallback-picture-pixels"] += px
                pictured += left
        for i, tb in enumerate(boxes):  # rotated text stays above pictures
            tb.seq = max((o.seq for o in floats), default=0) + 1 + i
        floats += release_cell_fills(tables, floats, stats)
        floats += boxes
        section = planner.section(page, running, pi, spans, tables, floats, stats, kept_bands)
        stats["floating-objects"] += len(floats)
        sections.append(section)
    for (kind, reason), n in sorted(kept_bands.items()):
        limitations.append(
            Limitation(
                scope="document",
                category="header-footer",
                message=f"Running {kind} text repeated across pages stays in the page body on {n} page(s): {KEPT_REASONS[reason]}. "
                f"It does not repeat on pages Word adds when a section overflows.",
            )
        )
    for (kind, reason), n in sorted(Counter((o.kind, o.reason) for o in omitted).items()):
        skipped[kind] += n
        why = f" (rendering failed: {raster.error})" if raster is not None and raster.error else ""
        limitations.append(Limitation(scope="document", category="not-written", message=f"{n} {kind} element(s) not written: {reason}{why}."))
    for (kind, reason), n in sorted(Counter((o.kind, o.reason) for o in pictured).items()):
        stats[f"{kind}-not-native"] += n
        limitations.append(Limitation(scope="document", category="fallback-picture", message=f"{n} {kind} element(s) not written as Word objects: {reason}."))
    if pictured:
        from .fallback import DIFF

        limitations.append(
            Limitation(
                scope="document",
                category="fallback-picture",
                message=f"What those elements add to the page is written as {stats['fallback-pictures']} transparent picture(s), found by comparing a render "
                "of the written content with the page regenerated from the raw store (text removed). The pictures hold only the missing pixels "
                "and move with their paragraph, but they are not editable and do not grow with a table or text around them. Differences fainter "
                f"than {DIFF}/255 per channel (such as the outer edge of soft shadows) are left out.",
            )
        )
    for kind, n in sorted(skipped.items()):
        if kind in ("path", "image", "shading"):
            pass
        elif kind.endswith("-text"):
            limitations.append(Limitation(scope="document", category="text", message=f"{n} {kind.replace('-', ' ')} span(s) not written (they do not paint)."))
    if stats["near-white-fragments"] and omitted:
        limitations.append(
            Limitation(
                scope="document",
                category="text",
                message=f"{stats['near-white-fragments']} text fragment(s) are white or near-white: they show only on the fill written behind "
                "them; where that fill is one of the elements not written (see above), they are invisible on the white page.",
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

    def all_paragraphs():
        for s in sections:
            for blocks in (s.header or [], s.blocks, s.footer or []):
                for p in iter_paragraphs(blocks):
                    yield p
                    for a in p.floats:
                        if isinstance(a.obj, TextBox):
                            yield from a.obj.paragraphs

    model.lists = assign_lists(all_paragraphs(), stats)
    if stats["list-bullets-inferred"]:
        limitations.append(
            Limitation(
                scope="document",
                category="text",
                message=f"{stats['list-bullets-inferred']} list marker(s) are glyphs without a Unicode mapping; written as Word bullets (\u2022), inferred from their place before indented text.",
            )
        )
    return model, stats, skipped, limitations
