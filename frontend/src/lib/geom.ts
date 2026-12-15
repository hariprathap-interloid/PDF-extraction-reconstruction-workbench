import type { PageViewport } from 'pdfjs-dist'
import type { BBox, Mat } from './types'

/** PyMuPDF (unrotated, y-down) point -> PDF user space. */
export function toPdf(m: Mat, x: number, y: number): [number, number] {
  return [m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5]]
}

/** PyMuPDF point -> viewport (CSS px) point. Handles /Rotate via pdf.js viewport. */
export function toView(vp: PageViewport, m: Mat, x: number, y: number): [number, number] {
  const [px, py] = toPdf(m, x, y)
  const [vx, vy] = vp.convertToViewportPoint(px, py)
  return [vx, vy]
}

export function rectToView(vp: PageViewport, m: Mat, b: BBox): { x: number; y: number; w: number; h: number } {
  const pts = [
    toView(vp, m, b[0], b[1]),
    toView(vp, m, b[2], b[1]),
    toView(vp, m, b[2], b[3]),
    toView(vp, m, b[0], b[3]),
  ]
  const xs = pts.map((p) => p[0])
  const ys = pts.map((p) => p[1])
  const x = Math.min(...xs)
  const y = Math.min(...ys)
  return { x, y, w: Math.max(...xs) - x, h: Math.max(...ys) - y }
}

type Item = [string, ...unknown[]]

/** Path items (PyMuPDF space) -> SVG path data in viewport space. */
export function itemsToSvg(vp: PageViewport, m: Mat, items: Item[]): string {
  const P = (p: unknown) => {
    const [x, y] = p as [number, number]
    const [vx, vy] = toView(vp, m, x, y)
    return `${vx.toFixed(2)} ${vy.toFixed(2)}`
  }
  let d = ''
  let cur: string | null = null
  for (const it of items) {
    const op = it[0]
    if (op === 'l') {
      const a = P(it[1])
      if (cur !== a) d += `M${a}`
      cur = P(it[2])
      d += `L${cur}`
    } else if (op === 'c') {
      const a = P(it[1])
      if (cur !== a) d += `M${a}`
      cur = P(it[4])
      d += `C${P(it[2])} ${P(it[3])} ${cur}`
    } else if (op === 're') {
      const [x0, y0, x1, y1] = it[1] as BBox
      d += `M${P([x0, y0])}L${P([x1, y0])}L${P([x1, y1])}L${P([x0, y1])}Z`
      cur = null
    } else if (op === 'qu') {
      d += `M${P(it[1])}L${P(it[2])}L${P(it[3])}L${P(it[4])}Z`
      cur = null
    }
  }
  return d
}
