import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { ChevronLeft, ChevronRight, Maximize, Minimize, MoveHorizontal, Scan, ZoomIn, ZoomOut } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Separator } from '@/components/ui/separator'
import { PdfPage, usePdf } from '@/components/PdfPage'
import { ErrorNote } from '@/components/common'

type Fit = 'page' | 'width' | null

export function PdfViewer({ url, toolbar, title }: { url: string; toolbar?: ReactNode; title: string }) {
  const { doc, error } = usePdf(url)
  const [page, setPage] = useState(1)
  const [scale, setScale] = useState(1)
  const [fit, setFit] = useState<Fit>('page')
  const [full, setFull] = useState(false)
  const box = useRef<HTMLDivElement>(null)
  const root = useRef<HTMLDivElement>(null)
  const [size, setSize] = useState({ w: 800, h: 600 })

  useEffect(() => setPage(1), [url])

  useLayoutEffect(() => {
    const el = box.current
    if (!el) return
    const ro = new ResizeObserver(() => setSize({ w: el.clientWidth, h: el.clientHeight }))
    ro.observe(el)
    return () => ro.disconnect()
  }, [])

  useEffect(() => {
    if (!doc || !fit) return
    let live = true
    doc.getPage(page).then((p) => {
      if (!live) return
      const vp = p.getViewport({ scale: 1 })
      const pad = 64
      const sw = (size.w - pad) / vp.width
      const sh = (size.h - pad) / vp.height
      setScale(Math.max(0.1, +(fit === 'page' ? Math.min(sw, sh) : sw).toFixed(3)))
    })
    return () => {
      live = false
    }
  }, [doc, page, fit, size])

  useEffect(() => {
    const on = () => setFull(document.fullscreenElement === root.current)
    document.addEventListener('fullscreenchange', on)
    return () => document.removeEventListener('fullscreenchange', on)
  }, [])

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.target as HTMLElement)?.tagName === 'INPUT') return
      if (!doc) return
      if (e.key === 'ArrowRight' || e.key === 'PageDown') setPage((p) => Math.min(doc.numPages, p + 1))
      if (e.key === 'ArrowLeft' || e.key === 'PageUp') setPage((p) => Math.max(1, p - 1))
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [doc])

  const n = doc?.numPages ?? 0
  const zoom = (d: number) => {
    setFit(null)
    setScale((s) => Math.min(6, Math.max(0.1, +(s * d).toFixed(3))))
  }

  return (
    <div ref={root} className="bg-background flex h-full min-h-0 flex-col">
      <div className="bg-card flex flex-wrap items-center gap-1 border-b px-2 py-1.5" role="toolbar" aria-label={`${title} controls`}>
        <Button size="icon" variant="ghost" aria-label="Previous page" disabled={page <= 1} onClick={() => setPage(page - 1)}>
          <ChevronLeft />
        </Button>
        <label className="flex items-center gap-1 font-mono text-xs">
          <input
            aria-label="Page number"
            className="bg-background h-7 w-10 rounded border text-center"
            value={page}
            onChange={(e) => {
              const v = parseInt(e.target.value, 10)
              if (v >= 1 && v <= n) setPage(v)
            }}
          />
          / {n || '–'}
        </label>
        <Button size="icon" variant="ghost" aria-label="Next page" disabled={page >= n} onClick={() => setPage(page + 1)}>
          <ChevronRight />
        </Button>
        <Separator orientation="vertical" className="mx-1 !h-5" />
        <Button size="icon" variant="ghost" aria-label="Zoom out" onClick={() => zoom(1 / 1.2)}>
          <ZoomOut />
        </Button>
        <span className="w-12 text-center font-mono text-xs">{Math.round(scale * 100)}%</span>
        <Button size="icon" variant="ghost" aria-label="Zoom in" onClick={() => zoom(1.2)}>
          <ZoomIn />
        </Button>
        <Button size="sm" variant={fit === 'page' ? 'secondary' : 'ghost'} onClick={() => setFit('page')} aria-pressed={fit === 'page'}>
          <Scan /> Fit page
        </Button>
        <Button size="sm" variant={fit === 'width' ? 'secondary' : 'ghost'} onClick={() => setFit('width')} aria-pressed={fit === 'width'}>
          <MoveHorizontal /> Fit width
        </Button>
        <Button size="sm" variant="ghost" onClick={() => { setScale(1); setFit(null) }}>
          100%
        </Button>
        <Button
          size="sm"
          variant="ghost"
          aria-label={full ? 'Exit full-page preview' : 'Full-page preview'}
          onClick={() => (full ? document.exitFullscreen() : root.current?.requestFullscreen())}
        >
          {full ? <Minimize /> : <Maximize />} {full ? 'Exit' : 'Full page'}
        </Button>
        <div className="ml-auto flex items-center gap-1">{toolbar}</div>
      </div>
      <div ref={box} className="bg-muted/60 min-h-0 flex-1 overflow-auto p-6">
        {error ? (
          <ErrorNote>{error}</ErrorNote>
        ) : (
          <div className="mx-auto w-fit">
            <PdfPage doc={doc} page={page} scale={scale} label={`${title} page ${page}`} />
          </div>
        )}
      </div>
    </div>
  )
}
