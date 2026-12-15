import { useEffect, useRef, useState, type ReactNode } from 'react'
import { Loader2 } from 'lucide-react'
import { loadPdf, type PageViewport, type PDFDocumentProxy } from '@/lib/pdf'
import { cn } from '@/lib/utils'

export function usePdf(url: string | null) {
  const [doc, setDoc] = useState<PDFDocumentProxy | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    let live = true
    setDoc(null)
    setError(null)
    if (!url) return
    loadPdf(url).then(
      (d) => live && setDoc(d),
      (e) => live && setError(String(e?.message ?? e)),
    )
    return () => {
      live = false
    }
  }, [url])
  return { doc, error }
}

interface Props {
  doc: PDFDocumentProxy | null
  page: number
  scale: number
  className?: string
  onViewport?: (vp: PageViewport) => void
  children?: (vp: PageViewport) => ReactNode
  label?: string
}

/** Renders one PDF page with pdf.js; `children` receives the viewport for overlays. */
export function PdfPage({ doc, page, scale, className, onViewport, children, label }: Props) {
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const [vp, setVp] = useState<PageViewport | null>(null)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)

  useEffect(() => {
    if (!doc || page < 1 || page > doc.numPages) return
    let cancelled = false
    let task: { cancel: () => void; promise: Promise<void> } | null = null
    setBusy(true)
    setErr(null)
    doc.getPage(page).then((p) => {
      if (cancelled || !canvasRef.current) return
      const viewport = p.getViewport({ scale })
      const dpr = window.devicePixelRatio || 1
      const canvas = canvasRef.current
      canvas.width = Math.floor(viewport.width * dpr)
      canvas.height = Math.floor(viewport.height * dpr)
      canvas.style.width = `${viewport.width}px`
      canvas.style.height = `${viewport.height}px`
      task = p.render({ canvas, viewport, transform: dpr !== 1 ? [dpr, 0, 0, dpr, 0, 0] : undefined })
      task.promise.then(
        () => {
          if (cancelled) return
          setVp(viewport)
          onViewport?.(viewport)
          setBusy(false)
        },
        (e: Error) => {
          if (!cancelled && e?.name !== 'RenderingCancelledException') setErr(e.message)
          setBusy(false)
        },
      )
    })
    return () => {
      cancelled = true
      task?.cancel()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [doc, page, scale])

  return (
    <div className={cn('relative inline-block bg-white shadow-sm ring-1 ring-black/10', className)} aria-label={label}>
      <canvas ref={canvasRef} className="block" />
      {vp && children && <div className="absolute inset-0">{children(vp)}</div>}
      {(busy || !doc) && !err && (
        <div className="absolute inset-0 grid min-h-24 min-w-24 place-items-center">
          <Loader2 className="text-muted-foreground size-5 animate-spin" />
        </div>
      )}
      {err && <div className="text-destructive absolute inset-0 grid place-items-center p-4 text-xs">{err}</div>}
    </div>
  )
}
