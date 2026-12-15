from __future__ import annotations

import math
import re
from typing import Any, Iterable

import pymupdf

from ..schemas import Prop

SUBSET_RE = re.compile(r"^[A-Z]{6}\+")


def E(value: Any, note: str | None = None) -> Prop:
    return Prop(value=value, source="extracted", note=note)


def C(value: Any, note: str | None = None) -> Prop:
    return Prop(value=value, source="calculated", note=note)


def I(value: Any, note: str | None = None) -> Prop:  # noqa: E743 - short helper name on purpose
    return Prop(value=value, source="inferred", note=note)


def r4(v: float) -> float:
    return round(float(v), 4)


def rect_t(r: Any) -> tuple[float, float, float, float]:
    r = pymupdf.Rect(r)
    return (r4(r.x0), r4(r.y0), r4(r.x1), r4(r.y1))


def pt(p: Any) -> tuple[float, float]:
    p = pymupdf.Point(p)
    return (r4(p.x), r4(p.y))


def mat_t(m: Any) -> tuple[float, float, float, float, float, float]:
    m = pymupdf.Matrix(m)
    return (r4(m.a), r4(m.b), r4(m.c), r4(m.d), r4(m.e), r4(m.f))


def base_font_name(name: str) -> str:
    return SUBSET_RE.sub("", name or "")


def color_hex(color: Iterable[float] | None) -> str | None:
    """Hex for display only. Gray/RGB/CMYK components (0..1) -> #rrggbb (naive CMYK)."""
    if color is None:
        return None
    c = [max(0.0, min(1.0, float(x))) for x in color]
    if len(c) == 1:
        r = g = b = c[0]
    elif len(c) == 3:
        r, g, b = c
    elif len(c) == 4:
        cc, m, y, k = c
        r, g, b = (1 - cc) * (1 - k), (1 - m) * (1 - k), (1 - y) * (1 - k)
    else:
        return None
    return "#{:02x}{:02x}{:02x}".format(round(r * 255), round(g * 255), round(b * 255))


def colorspace_name(n: int) -> str:
    return {1: "DeviceGray", 3: "DeviceRGB", 4: "DeviceCMYK"}.get(n, f"{n}-component")


def angle_of(dx: float, dy: float) -> float:
    return r4(math.degrees(math.atan2(dy, dx)))
