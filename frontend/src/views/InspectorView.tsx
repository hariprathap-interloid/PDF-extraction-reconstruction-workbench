import { useEffect, useMemo, useRef, useState } from 'react'
import {
  Braces,
  ChevronLeft,
  ChevronRight,
  Crop,
  Eye,
  EyeOff,
  FileSearch,
  FileType,
  Image as ImageIcon,
  Layers,
  Search,
  Shapes,
  SquareDashed,
  Type,
  ZoomIn,
  ZoomOut,
} from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { ScrollArea } from '@/components/ui/scroll-area'
import { Separator } from '@/components/ui/separator'
import { EmptyState, SourceBadge, Swatch } from '@/components/common'
import { PdfPage, usePdf } from '@/components/PdfPage'
import { api } from '@/lib/api'
import { itemsToSvg, rectToView, toPdf, toView } from '@/lib/geom'
import { useStore } from '@/lib/store'
import type { Element, ElementType, Extraction, FontResource, ImageResource, PageInfo, Prop } from '@/lib/types'
import { cn, fmtNum } from '@/lib/utils'

const TYPE_META: Record<ElementType, { label: string; color: string; icon: typeof Type }> = {
  text: { label: 'Text', color: '#2563eb', icon: Type },
  path: { label: 'Paths', color: '#16a34a', icon: Shapes },
  image: { label: 'Images', color: '#c026d3', icon: ImageIcon },
  clip: { label: 'Clips', color: '#ea580c', icon: Crop },
  group: { label: 'Groups', color: '#64748b', icon: SquareDashed },
  shading: { label: 'Shadings', color: '#dc2626', icon: Layers },
  unsupported: { label: 'Other', color: '#dc2626', icon: Layers },
}
const LIST_TYPES: ElementType[] = ['text', 'path', 'image', 'clip', 'group', 'shading']

function label(e: Element): string {
  const p = e.properties
  if (e.type === 'text') return String(p.text?.value ?? '')
  if (e.type === 'path') return `${p.shape_kind?.value ?? 'path'} · ${p.paint?.value ?? ''}`
  if (e.type === 'image') return `${e.resources[0] ?? 'image'} · ${(p.intrinsic_size_px?.value as number[] | undefined)?.join('×') ?? ''}`
  if (e.type === 'clip') return `clip · ${p.shape_kind?.value ?? ''}`
  if (e.type === 'group') return `group · opacity ${fmtNum(p.opacity?.value)}`
  return e.type
}

export function InspectorView() {
  const { doc, docId, loadExtraction, setView } = useStore()
  const [ex, setEx] = useState<Extraction | null>(null)
  const [page, setPage] = useState(1)
  const [selected, setSelected] = useState<string | null>(null)
  const [visible, setVisible] = useState<Record<string, boolean>>({ text: true, path: true, image: true, clip: false, group: false, shading: true })
  const [query, setQuery] = useState('')
  const [scale, setScale] = useState(1.2)
  const { doc: pdf } = usePdf(docId && doc?.status.extracted ? api.originalUrl(docId) : null)

  useEffect(() => {
    if (doc?.status.extracted) loadExtraction().then(setEx)
  }, [doc?.status.extracted, loadExtraction])

  const pageInfo = ex?.pages.find((p) => p.number === page)
  const pageEls = useMemo(() => (ex ? ex.elements.filter((e) => e.page === page) : []), [ex, page])
  const byId = useMemo(() => new Map(ex?.elements.map((e) => [e.id, e]) ?? []), [ex])
  const sel = selected ? (byId.get(selected) ?? null) : null

  const listEls = useMemo(() => {
    const q = query.trim().toLowerCase()
    return pageEls.filter((e) => visible[e.type] !== false && (!q || e.id.includes(q) || label(e).toLowerCase().includes(q)))
  }, [pageEls, visible, query])

  if (!doc || !docId) return <EmptyState icon={<FileSearch />} title="No document" />
  if (!doc.status.extracted)
    return (
      <EmptyState icon={<FileSearch />} title="Nothing to inspect yet">
        <Button size="sm" className="mt-2" onClick={() => setView('extraction')}>
          Go to extraction
        </Button>
      </EmptyState>
    )
  if (!ex || !pageInfo) return <EmptyState icon={<FileSearch />} title="Loading extraction…" />

  return (
    <div className="grid h-full grid-cols-[260px_minmax(0,1fr)_340px] xl:grid-cols-[300px_minmax(0,1fr)_400px]">
      {/* LEFT: explorer */}
      <aside aria-label="Element explorer" className="bg-card flex min-h-0 flex-col border-r">
        <div className="space-y-2 border-b p-2">
          <div className="text-muted-foreground px-1 text-[11px] font-medium uppercase">Pages</div>
          <div className="flex flex-wrap gap-1">
            {ex.pages.map((p) => (
              <button
                key={p.number}
                type="button"
                onClick={() => {
                  setPage(p.number)
                  setSelected(null)
                }}
                className={cn(
                  'min-w-8 cursor-pointer rounded border px-1.5 py-0.5 font-mono text-xs',
                  p.number === page ? 'bg-primary text-primary-foreground border-primary' : 'hover:bg-accent',
                )}
                aria-label={`Page ${p.number}`}
                aria-pressed={p.number === page}
              >
                {p.number}
              </button>
            ))}
          </div>
          <div className="flex flex-wrap gap-1">
            {LIST_TYPES.map((t) => {
              const n = pageInfo.element_counts[t] ?? 0
              const M = TYPE_META[t]
              const on = visible[t] !== false
              return (
                <button
                  key={t}
                  type="button"
                  aria-pressed={on}
                  onClick={() => setVisible((v) => ({ ...v, [t]: !on }))}
                  className={cn(
                    'inline-flex cursor-pointer items-center gap-1 rounded-full border px-2 py-0.5 text-[11px]',
                    on ? 'bg-card' : 'text-muted-foreground bg-muted line-through opacity-60',
                  )}
                  title={`${on ? 'Hide' : 'Show'} ${M.label}`}
                >
                  <span className="size-2 rounded-full" style={{ background: M.color }} />
                  {M.label} <span className="text-muted-foreground font-mono">{n}</span>
                </button>
              )
            })}
          </div>
          <label className="bg-background flex items-center gap-1.5 rounded-md border px-2">
            <Search className="text-muted-foreground size-3.5" />
            <input
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Filter by text, id, shape…"
              className="h-7 w-full bg-transparent text-xs outline-none"
              aria-label="Filter elements"
            />
          </label>
        </div>
        <ElementList els={listEls} selected={selected} onSelect={setSelected} />
      </aside>

      {/* CENTER: page */}
      <section aria-label="Page visualization" className="flex min-h-0 flex-col">
        <div className="bg-card flex items-center gap-1 border-b px-2 py-1.5">
          <Button size="icon" variant="ghost" aria-label="Previous page" disabled={page <= 1} onClick={() => setPage(page - 1)}>
            <ChevronLeft />
          </Button>
          <span className="font-mono text-xs">
            {page} / {ex.page_count}
          </span>
          <Button size="icon" variant="ghost" aria-label="Next page" disabled={page >= ex.page_count} onClick={() => setPage(page + 1)}>
            <ChevronRight />
          </Button>
          <Separator orientation="vertical" className="mx-1 !h-5" />
          <Button size="icon" variant="ghost" aria-label="Zoom out" onClick={() => setScale((s) => Math.max(0.4, +(s - 0.2).toFixed(2)))}>
            <ZoomOut />
          </Button>
          <span className="w-10 text-center font-mono text-xs">{Math.round(scale * 100)}%</span>
          <Button size="icon" variant="ghost" aria-label="Zoom in" onClick={() => setScale((s) => Math.min(5, +(s + 0.2).toFixed(2)))}>
            <ZoomIn />
          </Button>
          <Separator orientation="vertical" className="mx-1 !h-5" />
          <Button size="xs" variant="ghost" onClick={() => setView('word')} title="Open the Word export of this document">
            <FileType /> Word Export
          </Button>
          <Button size="xs" variant="ghost" onClick={() => setView('mapping')} title="Map text to API fields for a Word template">
            <Braces /> Template Mapping
          </Button>
          <div className="text-muted-foreground ml-auto hidden text-[11px] xl:block">
            Original PDF (pdf.js) · {pageInfo.width.toFixed(1)}×{pageInfo.height.toFixed(1)} pt · rot {pageInfo.rotation}° · click a box to select
          </div>
        </div>
        <div className="bg-muted/60 min-h-0 flex-1 overflow-auto p-6">
          <div className="mx-auto w-fit">
            <PdfPage doc={pdf} page={page} scale={scale} label={`Original page ${page}`}>
              {(vp) => (
                <Overlay vp={vp} page={pageInfo} els={pageEls} visible={visible} selected={sel} byId={byId} onSelect={setSelected} />
              )}
            </PdfPage>
          </div>
        </div>
      </section>

      {/* RIGHT: properties */}
      <aside aria-label="Property inspector" className="bg-card min-h-0 border-l">
        <ScrollArea className="h-full">
          {sel ? (
            <PropertyPanel el={sel} page={pageInfo} ex={ex} docId={docId} byId={byId} onSelect={setSelected} />
          ) : (
            <PagePanel page={pageInfo} />
          )}
        </ScrollArea>
      </aside>
    </div>
  )
}

function ElementList({ els, selected, onSelect }: { els: Element[]; selected: string | null; onSelect: (id: string) => void }) {
  const ref = useRef<HTMLDivElement>(null)
  const LIMIT = 1500
  useEffect(() => {
    if (!selected) return
    ref.current?.querySelector(`[data-id="${selected}"]`)?.scrollIntoView({ block: 'nearest' })
  }, [selected])
  return (
    <ScrollArea className="min-h-0 flex-1">
      <div ref={ref} role="listbox" aria-label="Elements" className="p-1">
        {els.slice(0, LIMIT).map((e) => {
          const M = TYPE_META[e.type]
          return (
            <button
              key={e.id}
              data-id={e.id}
              type="button"
              role="option"
              aria-selected={selected === e.id}
              onClick={() => onSelect(e.id)}
              className={cn(
                'flex w-full cursor-pointer items-center gap-2 rounded px-1.5 py-1 text-left text-xs',
                selected === e.id ? 'bg-sky-100 text-sky-950' : 'hover:bg-accent',
              )}
            >
              <M.icon className="size-3.5 shrink-0" style={{ color: M.color }} />
              <span className="text-muted-foreground w-14 shrink-0 font-mono text-[10px]">{e.id.split('-')[1]}</span>
              <span className="min-w-0 flex-1 truncate">{label(e) || <i className="text-muted-foreground">empty</i>}</span>
              {e.extraction.status !== 'ok' && <span className={cn('size-1.5 shrink-0 rounded-full', e.extraction.status === 'partial' ? 'bg-amber-500' : 'bg-red-500')} />}
            </button>
          )
        })}
        {els.length > LIMIT && <div className="text-muted-foreground p-2 text-[11px]">Showing first {LIMIT} of {els.length}; use the filter.</div>}
        {els.length === 0 && <div className="text-muted-foreground p-3 text-xs">No elements match.</div>}
      </div>
    </ScrollArea>
  )
}

function Overlay({
  vp,
  page,
  els,
  visible,
  selected,
  byId,
  onSelect,
}: {
  vp: import('@/lib/pdf').PageViewport
  page: PageInfo
  els: Element[]
  visible: Record<string, boolean>
  selected: Element | null
  byId: Map<string, Element>
  onSelect: (id: string) => void
}) {
  const m = page.to_pdf_matrix
  const shown = els.filter((e) => visible[e.type] !== false)
  const rects = useMemo(() => shown.map((e) => ({ e, r: rectToView(vp, m, e.bbox) })), [shown, vp, m])
  const cycle = useRef<{ key: string; i: number }>({ key: '', i: 0 })

  const onClick = (ev: React.MouseEvent<SVGSVGElement>) => {
    const box = ev.currentTarget.getBoundingClientRect()
    const x = ev.clientX - box.left
    const y = ev.clientY - box.top
    const hits = rects
      .filter(({ r }) => x >= r.x - 2 && x <= r.x + r.w + 2 && y >= r.y - 2 && y <= r.y + r.h + 2)
      .sort((a, b) => a.r.w * a.r.h - b.r.w * b.r.h)
    if (!hits.length) return
    const key = hits.map((h) => h.e.id).join(',')
    cycle.current = key === cycle.current.key ? { key, i: (cycle.current.i + 1) % hits.length } : { key, i: 0 }
    onSelect(hits[cycle.current.i].e.id)
  }

  const selPath =
    selected && (selected.type === 'path' || selected.type === 'clip') && Array.isArray(selected.properties.items?.value)
      ? itemsToSvg(vp, m, selected.properties.items.value as [string, ...unknown[]][])
      : null
  const selRect = selected && selected.page === page.number ? rectToView(vp, m, selected.bbox) : null
  const glyphs = selected?.type === 'text' ? (selected.properties.glyphs?.value as number[][] | undefined) : undefined
  const clips = selected ? selected.clip_ids.map((c) => byId.get(c)).filter((c): c is Element => !!c && c.type === 'clip') : []

  return (
    <svg width={vp.width} height={vp.height} className="absolute inset-0 cursor-crosshair" onClick={onClick} role="img" aria-label="Element overlays">
      {rects.map(({ e, r }) => (
        <rect
          key={e.id}
          x={r.x}
          y={r.y}
          width={Math.max(r.w, 1)}
          height={Math.max(r.h, 1)}
          fill="none"
          stroke={TYPE_META[e.type].color}
          strokeOpacity={selected ? 0.25 : 0.55}
          strokeWidth={0.75}
          strokeDasharray={e.type === 'clip' || e.type === 'group' ? '3 2' : undefined}
        >
          <title>{`${e.id} · ${label(e).slice(0, 80)}`}</title>
        </rect>
      ))}
      {clips.map((c) => (
        <path
          key={c.id}
          d={itemsToSvg(vp, m, (c.properties.items?.value ?? []) as [string, ...unknown[]][])}
          fill="none"
          stroke="#ea580c"
          strokeWidth={1.5}
          strokeDasharray="5 3"
        />
      ))}
      {selRect && (
        <rect
          x={selRect.x - 1}
          y={selRect.y - 1}
          width={Math.max(selRect.w, 1) + 2}
          height={Math.max(selRect.h, 1) + 2}
          fill="rgba(14,165,233,0.12)"
          stroke="#0284c7"
          strokeWidth={2}
          pointerEvents="none"
        />
      )}
      {selPath && <path d={selPath} fill="rgba(234,88,12,0.15)" stroke="#ea580c" strokeWidth={1.5} pointerEvents="none" />}
      {glyphs?.map((g, i) => {
        const [x, y] = toView(vp, m, g[2], g[3])
        return <circle key={i} cx={x} cy={y} r={1.6} fill="#dc2626" pointerEvents="none" />
      })}
    </svg>
  )
}

function fmtValue(key: string, v: unknown): React.ReactNode {
  if (v === null || v === undefined) return <span className="text-muted-foreground">—</span>
  if (typeof v === 'boolean') return v ? 'true' : 'false'
  if (typeof v === 'number') return fmtNum(v, 4)
  if (typeof v === 'string') {
    if (/^#[0-9a-f]{6}$/i.test(v))
      return (
        <span className="inline-flex items-center gap-1">
          <Swatch hex={v} /> {v}
        </span>
      )
    return v
  }
  if (Array.isArray(v)) {
    if (v.length <= 8 && v.every((x) => typeof x === 'number')) return `[${v.map((x) => fmtNum(x, 3)).join(', ')}]`
    return <span className="text-muted-foreground">{`${v.length} items (${key})`}</span>
  }
  return <span className="break-all">{JSON.stringify(v)}</span>
}

const ORDER = [
  'text',
  'font_name',
  'font_size',
  'bold',
  'italic',
  'serif',
  'monospace',
  'color',
  'color_hex',
  'colorspace',
  'opacity',
  'render_mode',
  'char_spacing',
  'word_spacing',
  'origin',
  'text_matrix',
  'direction',
  'rotation_deg',
  'paint',
  'shape_kind',
  'fill_color',
  'fill_hex',
  'fill_opacity',
  'stroke_color',
  'stroke_hex',
  'stroke_opacity',
  'line_width',
  'line_cap',
  'line_join',
  'dashes',
  'even_odd',
  'close_path',
  'segment_counts',
]

function PropRow({ k, p }: { k: string; p: Prop }) {
  return (
    <div className="grid grid-cols-[120px_minmax(0,1fr)_auto] items-start gap-2 border-b px-3 py-1.5 text-xs last:border-0">
      <div className="text-muted-foreground font-mono text-[11px] break-all">{k}</div>
      <div className="min-w-0 font-mono text-[11px] break-words">
        {fmtValue(k, p.value)}
        {p.note && <div className="text-muted-foreground font-sans text-[10px]">{p.note}</div>}
      </div>
      <SourceBadge source={p.source} />
    </div>
  )
}

function Section({ title, children, right }: { title: string; children: React.ReactNode; right?: React.ReactNode }) {
  return (
    <div className="border-b">
      <div className="bg-muted/50 text-muted-foreground flex items-center px-3 py-1 text-[11px] font-semibold tracking-wide uppercase">
        {title}
        <span className="ml-auto">{right}</span>
      </div>
      {children}
    </div>
  )
}

function PropertyPanel({
  el,
  page,
  ex,
  docId,
  byId,
  onSelect,
}: {
  el: Element
  page: PageInfo
  ex: Extraction
  docId: string
  byId: Map<string, Element>
  onSelect: (id: string) => void
}) {
  const [showGlyphs, setShowGlyphs] = useState(false)
  const [showItems, setShowItems] = useState(false)
  const { setView, setPendingMap } = useStore()
  const b = el.bbox
  const p0 = toPdf(page.to_pdf_matrix, b[0], b[3])
  const p1 = toPdf(page.to_pdf_matrix, b[2], b[1])
  const keys = Object.keys(el.properties)
  const ordered = [...ORDER.filter((k) => keys.includes(k)), ...keys.filter((k) => !ORDER.includes(k) && k !== 'glyphs' && k !== 'items')]
  const font = el.resources.map((r) => ex.fonts.find((f) => f.id === r)).find(Boolean) as FontResource | undefined
  const image = el.resources.map((r) => ex.images.find((i) => i.id === r)).find(Boolean) as ImageResource | undefined
  const glyphs = el.properties.glyphs?.value as number[][] | undefined
  const items = el.properties.items?.value as unknown[] | undefined
  const counts = { extracted: 0, calculated: 0, inferred: 0 }
  Object.values(el.properties).forEach((p) => counts[p.source]++)

  return (
    <div>
      <div className="space-y-1.5 border-b p-3">
        <div className="flex items-center gap-2">
          <span className="size-2.5 rounded-full" style={{ background: TYPE_META[el.type].color }} />
          <span className="font-mono text-sm font-semibold">{el.id}</span>
          <Badge variant="outline">{el.type}</Badge>
          <Badge variant={el.extraction.status} className="ml-auto">
            {el.extraction.status}
          </Badge>
        </div>
        <div className="text-muted-foreground text-[11px]">{el.extraction.method}</div>
        {el.type === 'text' && (
          <Button
            size="xs"
            variant="outline"
            onClick={() => {
              setPendingMap({ ids: [el.id], page: el.page })
              setView('mapping')
            }}
            title="Make this text an API field of the Word template"
          >
            <Braces /> Map to API field
          </Button>
        )}
        {el.extraction.notes.map((n, i) => (
          <div key={i} className="rounded border border-amber-200 bg-amber-50 px-2 py-1 text-[11px] text-amber-900">
            {n}
          </div>
        ))}
        <div className="flex gap-1.5 text-[10px]">
          <span className="inline-flex items-center gap-1">
            <SourceBadge source="extracted" /> {counts.extracted}
          </span>
          <span className="inline-flex items-center gap-1">
            <SourceBadge source="calculated" /> {counts.calculated}
          </span>
          <span className="inline-flex items-center gap-1">
            <SourceBadge source="inferred" /> {counts.inferred}
          </span>
        </div>
      </div>

      <Section title="Geometry">
        <div className="grid grid-cols-2 gap-x-3 gap-y-1 px-3 py-2 font-mono text-[11px]">
          <div className="text-muted-foreground">bbox (page, y↓)</div>
          <div>[{b.map((v) => v.toFixed(2)).join(', ')}]</div>
          <div className="text-muted-foreground">bbox (PDF, y↑)</div>
          <div>[{[p0[0], p0[1], p1[0], p1[1]].map((v) => v.toFixed(2)).join(', ')}]</div>
          <div className="text-muted-foreground">x, y</div>
          <div>
            {b[0].toFixed(2)}, {b[1].toFixed(2)}
          </div>
          <div className="text-muted-foreground">width × height</div>
          <div>
            {(b[2] - b[0]).toFixed(2)} × {(b[3] - b[1]).toFixed(2)} pt
          </div>
          <div className="text-muted-foreground">paint order (seqno)</div>
          <div>{el.seqno ?? '—'}</div>
          <div className="text-muted-foreground">page</div>
          <div>{el.page}</div>
        </div>
        {el.clip_ids.length > 0 && (
          <div className="flex flex-wrap gap-1 px-3 pb-2">
            <span className="text-muted-foreground text-[11px]">inside:</span>
            {el.clip_ids.map((c) => (
              <button key={c} type="button" className="cursor-pointer font-mono text-[11px] text-sky-700 hover:underline" onClick={() => byId.has(c) && onSelect(c)}>
                {c}
              </button>
            ))}
          </div>
        )}
      </Section>

      <Section title="Properties">
        {ordered.map((k) => (
          <PropRow key={k} k={k} p={el.properties[k]} />
        ))}
      </Section>

      {glyphs && (
        <Section
          title={`Glyphs (${glyphs.length})`}
          right={
            <Button size="xs" variant="ghost" onClick={() => setShowGlyphs((s) => !s)}>
              {showGlyphs ? <EyeOff /> : <Eye />}
            </Button>
          }
        >
          {showGlyphs && (
            <div className="max-h-72 overflow-auto px-3 py-1">
              <table className="w-full font-mono text-[10px]">
                <thead className="text-muted-foreground">
                  <tr className="text-left">
                    <th>char</th>
                    <th>U+</th>
                    <th>gid</th>
                    <th>x</th>
                    <th>y</th>
                    <th>adv</th>
                  </tr>
                </thead>
                <tbody>
                  {glyphs.map((g, i) => (
                    <tr key={i} className="border-t">
                      <td>{g[0] > 32 ? String.fromCodePoint(g[0]) : '·'}</td>
                      <td>{g[0].toString(16).toUpperCase().padStart(4, '0')}</td>
                      <td>{g[1]}</td>
                      <td>{g[2].toFixed(2)}</td>
                      <td>{g[3].toFixed(2)}</td>
                      <td>{g[4] == null ? '—' : g[4].toFixed(2)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Section>
      )}

      {items && (
        <Section
          title={`Path segments (${items.length})`}
          right={
            <Button size="xs" variant="ghost" onClick={() => setShowItems((s) => !s)}>
              {showItems ? <EyeOff /> : <Eye />}
            </Button>
          }
        >
          {showItems && (
            <pre className="max-h-72 overflow-auto px-3 py-1 font-mono text-[10px] leading-relaxed">
              {items.map((it) => JSON.stringify(it)).join('\n')}
            </pre>
          )}
        </Section>
      )}

      {font && (
        <Section title="Font resource">
          <div className="space-y-1 px-3 py-2 text-[11px]">
            <div className="font-medium">{font.name}</div>
            <div className="flex flex-wrap gap-1">
              <Badge variant="outline">{font.subtype}</Badge>
              <Badge variant="outline">{font.embedded ? `embedded ${font.file_ext}` : 'not embedded'}</Badge>
              {font.subset && <Badge variant="outline">subset</Badge>}
              <Badge variant={font.strategy === 'substitute' ? 'unsupported' : font.strategy === 'reference' ? 'partial' : 'ok'}>{font.strategy}</Badge>
            </div>
          </div>
          {Object.entries(font.properties).map(([k, p]) => (
            <PropRow key={k} k={k} p={p} />
          ))}
        </Section>
      )}

      {image && (
        <Section title="Image resource">
          <div className="checker m-3 grid max-h-48 place-items-center overflow-hidden rounded border">
            <img src={api.assetUrl(docId, image.asset)} alt={image.id} className="max-h-48 object-contain" />
          </div>
          {Object.entries(image.properties).map(([k, p]) => (
            <PropRow key={k} k={k} p={p} />
          ))}
        </Section>
      )}

      <Section title="Resource references">
        <div className="px-3 py-2 font-mono text-[11px]">{el.resources.length ? el.resources.join(', ') : '—'}</div>
      </Section>
    </div>
  )
}

function PagePanel({ page }: { page: PageInfo }) {
  return (
    <div>
      <div className="border-b p-3">
        <div className="text-sm font-semibold">Page {page.number}</div>
        <div className="text-muted-foreground text-[11px]">Select an element in the list or on the page.</div>
      </div>
      <Section title="Page information">
        <div className="grid grid-cols-2 gap-x-3 gap-y-1 px-3 py-2 font-mono text-[11px]">
          <div className="text-muted-foreground">display size</div>
          <div>
            {page.width.toFixed(2)} × {page.height.toFixed(2)} pt
          </div>
          <div className="text-muted-foreground">rotation</div>
          <div>{page.rotation}°</div>
          {Object.entries(page.pdf_boxes).map(([k, v]) => (
            <div key={k} className="contents">
              <div className="text-muted-foreground">{k}</div>
              <div>[{v.map((x) => +x.toFixed(2)).join(' ')}]</div>
            </div>
          ))}
          <div className="text-muted-foreground">page → PDF matrix</div>
          <div>[{page.to_pdf_matrix.map((x) => +x.toFixed(3)).join(' ')}]</div>
          <div className="text-muted-foreground">rotation matrix</div>
          <div>[{page.rotation_matrix.map((x) => +x.toFixed(3)).join(' ')}]</div>
        </div>
      </Section>
      <Section title="Background">
        <PropRow k="background" p={page.background} />
      </Section>
      <Section title="Element counts">
        <div className="grid grid-cols-2 gap-x-3 gap-y-1 px-3 py-2 font-mono text-[11px]">
          {Object.entries(page.element_counts).map(([k, v]) => (
            <div key={k} className="contents">
              <div className="text-muted-foreground">{k}</div>
              <div>{v}</div>
            </div>
          ))}
        </div>
      </Section>
      <div className="text-muted-foreground space-y-1 p-3 text-[11px]">
        <div className="flex items-center gap-1">
          <SourceBadge source="extracted" /> read directly from PDF operators, dictionaries or font programs
        </div>
        <div className="flex items-center gap-1">
          <SourceBadge source="calculated" /> derived arithmetically from extracted values
        </div>
        <div className="flex items-center gap-1">
          <SourceBadge source="inferred" /> heuristic interpretation
        </div>
      </div>
    </div>
  )
}
