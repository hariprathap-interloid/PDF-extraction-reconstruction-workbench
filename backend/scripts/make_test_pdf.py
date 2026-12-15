"""Generate the initial test document for the workbench.

Exercises: embedded TrueType fonts (regular/bold/italic/serif/mono), a base-14
font, a bordered table with coloured fills, rounded rectangles, Bézier curves,
dashed strokes, semi-transparent shapes, a clipped region, a PNG with alpha,
an opaque JPEG, and a second page with /Rotate 90.

Usage:  python scripts/make_test_pdf.py [output.pdf]
"""

from __future__ import annotations

import io
import math
import sys
from pathlib import Path

from PIL import Image, ImageDraw
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

FONT_DIR = Path("C:/Windows/Fonts")
FONTS = {
    "Arial": "arial.ttf",
    "Arial-Bold": "arialbd.ttf",
    "Arial-Italic": "ariali.ttf",
    "Georgia": "georgia.ttf",
    "Consolas": "consola.ttf",
}


def register_fonts() -> None:
    for name, file in FONTS.items():
        pdfmetrics.registerFont(TTFont(name, str(FONT_DIR / file)))


def make_png_with_alpha() -> ImageReader:
    img = Image.new("RGBA", (240, 160), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    for i in range(160):
        d.line([(0, i), (240, i)], fill=(30, 120 + i // 2, 220, 255))
    d.ellipse((60, 20, 180, 140), fill=(255, 200, 40, 255), outline=(120, 60, 0, 255), width=6)
    # transparent hole
    d.ellipse((100, 60, 140, 100), fill=(0, 0, 0, 0))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    buf.seek(0)
    return ImageReader(buf)


def make_jpeg() -> ImageReader:
    img = Image.new("RGB", (200, 120))
    px = img.load()
    for x in range(200):
        for y in range(120):
            px[x, y] = (int(255 * x / 200), int(255 * y / 120), 128)
    d = ImageDraw.Draw(img)
    d.rectangle((20, 20, 80, 100), fill=(250, 250, 250))
    d.text((30, 50), "JPEG", fill=(10, 10, 10))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=90)
    buf.seek(0)
    return ImageReader(buf)


def page_one(c: canvas.Canvas) -> None:
    w, h = A4

    # header band
    c.setFillColor(colors.HexColor("#1f2937"))
    c.rect(0, h - 70, w, 70, stroke=0, fill=1)
    c.setFillColor(colors.white)
    c.setFont("Arial-Bold", 22)
    c.drawString(40, h - 45, "Quarterly Report — Test Document")
    c.setFont("Arial", 10)
    c.setFillColor(colors.HexColor("#9ca3af"))
    c.drawRightString(w - 40, h - 45, "Generated for extraction tests")

    # paragraph text in several fonts
    y = h - 110
    c.setFillColor(colors.black)
    c.setFont("Georgia", 13)
    c.drawString(40, y, "Serif body text set in Georgia 13pt with kerning: AVA WAVE To.")
    y -= 20
    c.setFont("Arial-Italic", 11)
    c.setFillColor(colors.HexColor("#b91c1c"))
    c.drawString(40, y, "Italic red Arial 11pt — colour and style must survive reconstruction.")
    y -= 18
    c.setFont("Consolas", 10)
    c.setFillColor(colors.HexColor("#065f46"))
    c.drawString(40, y, "mono: def reconstruct(page) -> bytes:  # Consolas 10pt")
    y -= 18
    c.setFont("Helvetica", 10)
    c.setFillColor(colors.HexColor("#1d4ed8"))
    c.drawString(40, y, "Base-14 Helvetica (not embedded) with character spacing.")
    y -= 16
    t = c.beginText(40, y)
    t.setFont("Arial", 9)
    t.setCharSpace(1.5)
    t.setWordSpace(4)
    t.setFillColor(colors.HexColor("#374151"))
    t.textLine("Character spacing 1.5 and word spacing 4 applied to this line.")
    c.drawText(t)

    # table
    top = h - 230
    cols = [40, 190, 300, 410, w - 40]
    rows = 5
    row_h = 22
    data = [
        ["Region", "Q1", "Q2", "Q3"],
        ["North", "1,204", "1,388", "1,502"],
        ["South", "982", "1,045", "1,231"],
        ["East", "1,640", "1,590", "1,710"],
        ["West", "870", "940", "1,020"],
    ]
    for r in range(rows):
        y0 = top - (r + 1) * row_h
        if r == 0:
            c.setFillColor(colors.HexColor("#2563eb"))
        elif r % 2 == 0:
            c.setFillColor(colors.HexColor("#eff6ff"))
        else:
            c.setFillColor(colors.white)
        c.rect(cols[0], y0, cols[-1] - cols[0], row_h, stroke=0, fill=1)
        for ci in range(4):
            if r == 0:
                c.setFillColor(colors.white)
                c.setFont("Arial-Bold", 10)
            else:
                c.setFillColor(colors.HexColor("#111827"))
                c.setFont("Arial", 10)
            if ci == 0:
                c.drawString(cols[ci] + 6, y0 + 7, data[r][ci])
            else:
                c.drawRightString(cols[ci + 1] - 6, y0 + 7, data[r][ci])
    c.setStrokeColor(colors.HexColor("#93c5fd"))
    c.setLineWidth(0.75)
    for r in range(rows + 1):
        c.line(cols[0], top - r * row_h, cols[-1], top - r * row_h)
    for x in cols:
        c.line(x, top, x, top - rows * row_h)

    # rounded rectangles, transparency, dashes
    base = top - rows * row_h - 40
    c.setFillColor(colors.HexColor("#fde68a"))
    c.setStrokeColor(colors.HexColor("#d97706"))
    c.setLineWidth(2)
    c.roundRect(40, base - 80, 150, 80, 14, stroke=1, fill=1)
    c.setFillColor(colors.HexColor("#78350f"))
    c.setFont("Arial-Bold", 12)
    c.drawCentredString(115, base - 45, "Rounded card")

    c.saveState()
    c.setFillColor(colors.Color(0.9, 0.1, 0.4, alpha=0.5))
    c.setStrokeColor(colors.Color(0.2, 0.2, 0.8, alpha=0.7))
    c.setLineWidth(3)
    c.setDash(6, 3)
    c.roundRect(170, base - 60, 140, 70, 20, stroke=1, fill=1)
    c.restoreState()

    # bezier curve + circle
    c.setStrokeColor(colors.HexColor("#7c3aed"))
    c.setLineWidth(2.5)
    c.setLineCap(1)
    c.bezier(330, base - 80, 380, base + 10, 430, base - 120, 540, base - 20)
    c.setFillColor(colors.HexColor("#10b981"))
    c.setStrokeColor(colors.HexColor("#064e3b"))
    c.setLineWidth(1)
    c.circle(500, base - 70, 22, stroke=1, fill=1)

    # clipped region: star pattern clipped by a circle
    clip_y = base - 200
    c.saveState()
    p = c.beginPath()
    p.circle(120, clip_y, 55)
    c.clipPath(p, stroke=0, fill=0)
    for i in range(12):
        c.setFillColor(colors.HexColor("#f97316") if i % 2 else colors.HexColor("#0ea5e9"))
        c.rect(60 + i * 10, clip_y - 60, 10, 120, stroke=0, fill=1)
    c.setFont("Arial-Bold", 16)
    c.setFillColor(colors.white)
    c.drawString(70, clip_y - 6, "CLIPPED TEXT")
    c.restoreState()
    c.setStrokeColor(colors.black)
    c.setLineWidth(0.5)
    c.circle(120, clip_y, 55, stroke=1, fill=0)

    # images
    c.drawImage(make_png_with_alpha(), 220, clip_y - 60, width=150, height=100, mask="auto")
    c.drawImage(make_jpeg(), 400, clip_y - 60, width=150, height=90)
    c.setFont("Arial", 8)
    c.setFillColor(colors.HexColor("#6b7280"))
    c.drawString(220, clip_y - 72, "PNG with alpha channel")
    c.drawString(400, clip_y - 72, "Opaque JPEG")

    # rotated text
    c.saveState()
    c.translate(w - 30, 120)
    c.rotate(90)
    c.setFont("Arial", 9)
    c.setFillColor(colors.HexColor("#4b5563"))
    c.drawString(0, 0, "Rotated text (90 degrees)")
    c.restoreState()

    # polygon via path
    c.setFillColor(colors.HexColor("#c084fc"))
    p = c.beginPath()
    cx, cy, R = 470, 120, 45
    for i in range(10):
        r = R if i % 2 == 0 else R * 0.45
        a = math.pi / 2 + i * math.pi / 5
        (p.moveTo if i == 0 else p.lineTo)(cx + r * math.cos(a), cy + r * math.sin(a))
    p.close()
    c.drawPath(p, stroke=0, fill=1)

    c.setFont("Arial", 8)
    c.setFillColor(colors.HexColor("#9ca3af"))
    c.drawString(40, 30, "Page 1 of 2")


def page_two(c: canvas.Canvas) -> None:
    # ReportLab stores a landscape MediaBox (842 x 595) when rotation is 90; draw in it.
    w, h = A4[1], A4[0]
    c.setFillColor(colors.HexColor("#f3f4f6"))
    c.rect(0, 0, w, h, stroke=0, fill=1)
    c.setFillColor(colors.HexColor("#111827"))
    c.setFont("Georgia", 18)
    c.drawString(50, h - 70, "Page two: landscape MediaBox stored with /Rotate 90")
    c.setFont("Arial", 11)
    c.drawString(50, h - 95, "Viewers display this page rotated by 90 degrees clockwise.")
    c.setStrokeColor(colors.HexColor("#ef4444"))
    c.setLineWidth(4)
    c.rect(50, h - 300, 200, 150, stroke=1, fill=0)
    c.setFillColor(colors.HexColor("#22c55e"))
    c.roundRect(300, h - 300, 200, 150, 30, stroke=0, fill=1)
    c.drawImage(make_jpeg(), 50, 100, width=200, height=120)
    c.setFont("Arial", 8)
    c.setFillColor(colors.HexColor("#6b7280"))
    c.drawString(50, 30, "Page 2 of 2")


def main(out: str) -> None:
    register_fonts()
    c = canvas.Canvas(out, pagesize=A4)
    c.setTitle("Workbench test document")
    page_one(c)
    c.showPage()
    c.setPageRotation(90)
    page_two(c)
    c.showPage()
    c.save()
    print("wrote", out)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "samples/test_document.pdf")
