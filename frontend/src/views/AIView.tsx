import { useCallback, useEffect, useMemo, useRef, useState, type PointerEvent as RPointerEvent } from 'react'
import {
  AlertTriangle,
  Bot,
  CheckCircle2,
  CircleStop,
  Columns2,
  Cpu,
  Eye,
  EyeOff,
  FileType,
  Image as ImageIcon,
  Loader2,
  MousePointer2,
  Play,
  RefreshCw,
  RotateCcw,
  Save,
  ShieldCheck,
  SquareDashed,
  Table2,
  Trash2,
  Type,
} from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { ScrollArea } from '@/components/ui/scroll-area'
import { EmptyState, ErrorNote, InfoNote } from '@/components/common'
import { api } from '@/lib/api'
import { useStore } from '@/lib/store'
import { AI_LABELS, type AiJobPage, type AiLabel, type AiModels, type AiOutlineBlock, type AiPageReview, type AiRegion, type AiState, type DocxReport } from '@/lib/types'
import { cn, formatBytes } from '@/lib/utils'

const LABEL: Record<AiLabel, { color: string; name: string; hint: string }> = {
  title: { color: '#7c3aed', name: 'Title', hint: 'the page title' },
  heading: { color: '#a21caf', name: 'Heading', hint: 'a section, table or chart heading' },
  text: { color: '#2563eb', name: 'Text', hint: 'paragraphs, notes, labels' },
  list: { color: '#0891b2', name: 'List', hint: 'bulleted or numbered items' },
  table: { color: '#059669', name: 'Table', hint: 'rows and columns, also label/value grids' },
  chart: { color: '#ea580c', name: 'Chart', hint: 'its labels stay on the graphic and it moves with the text above' },
  figure: { color: '#d97706', name: 'Figure', hint: 'a picture or diagram with its labels' },
  card: { color: '#64748b', name: 'Card', hint: 'a framed box: groups what is inside' },
  tile: { color: '#475569', name: 'Tile', hint: 'a small stat box: groups what is inside' },
  header: { color: '#a1a1aa', name: 'Header', hint: 'running page header (placed by the rules)' },
  footer: { color: '#a1a1aa', name: 'Footer', hint: 'running page footer (placed by the rules)' },
}

const PHASE_TEXT: Record<string, string> = {
  queued: 'Waiting',
  preparing: 'Preparing page image',
  reading: 'Reading the page',
  writing: 'Writing regions',
  done: 'Done',
  cached: 'Already analysed',
  failed: 'Failed',
  cancelled: 'Cancelled',
}

function minutes(s: number): string {
  if (s < 60) return `${Math.max(1, Math.round(s))} s`
  const m = Math.round(s / 60)
  return `${m} min`
}

type Box = [number, number, number, number]
type Drag = { kind: 'move' | 'resize' | 'draw'; index: number; start: [number, number]; orig: Box }

export function AIView() {
  const { doc, docId, refreshDoc, setView } = useStore()
  const [models, setModels] = useState<AiModels | null>(null)
  const [modelsBusy, setModelsBusy] = useState(false)
  const [model, setModel] = useState<string>('')
  const [state, setState] = useState<AiState | null>(null)
  const [page, setPage] = useState(1)
  const [chosen, setChosenState] = useState<Set<number>>(new Set())
  const [picked, setPicked] = useState(false) // the user chose pages; until then the page under review is the choice
  const setChosen = (s: Set<number>) => {
    setPicked(true)
    setChosenState(s)
  }
  const [review, setReview] = useState<AiPageReview | null>(null)
  const [regions, setRegions] = useState<AiRegion[]>([])
  const [dirty, setDirty] = useState(false)
  const [selected, setSelected] = useState<number | null>(null)
  const [mode, setMode] = useState<'select' | 'draw'>('select')
  const [drawLabel, setDrawLabel] = useState<AiLabel>('table')
  const [showPieces, setShowPieces] = useState(false)
  const [hover, setHover] = useState<Box | null>(null)
  const [busy, setBusy] = useState<'analyze' | 'save' | 'build' | 'cancel' | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [built, setBuilt] = useState<DocxReport | null>(null)
  const [imgStamp, setImgStamp] = useState(() => Date.now())
  const [width, setWidth] = useState(800)
  const paneRef = useRef<HTMLDivElement>(null)
  const svgRef = useRef<SVGSVGElement>(null)
  const drag = useRef<Drag | null>(null)
  const lastPhase = useRef<string>('')

  // ------------------------------------------------------------ loading

  const loadModels = useCallback(async () => {
    setModelsBusy(true)
    try {
      const m = await api.aiModels()
      setModels(m)
      setModel((cur) => (cur && m.models.some((x) => x.name === cur) ? cur : m.recommended ?? ''))
    } catch (e) {
      setModels({ reachable: false, url: '', version: null, error: (e as Error).message, models: [], recommended: null })
    } finally {
      setModelsBusy(false)
    }
  }, [])

  const loadState = useCallback(async () => {
    if (!docId) return
    try {
      setState(await api.aiState(docId))
    } catch (e) {
      setError((e as Error).message)
    }
  }, [docId])

  const loadReview = useCallback(
    async (n: number) => {
      if (!docId) return
      try {
        const r = await api.aiPage(docId, n)
        setReview(r)
        setRegions(r.regions)
        setDirty(false)
        setSelected(null)
      } catch (e) {
        setError((e as Error).message)
      }
    },
    [docId],
  )

  useEffect(() => {
    loadModels()
  }, [loadModels])

  useEffect(() => {
    if (!doc?.status.extracted) return
    loadState()
  }, [loadState, doc?.status.extracted])

  useEffect(() => {
    if (!doc?.status.extracted) return
    if (!picked) setChosenState(new Set([page]))
    loadReview(page)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [page, docId, doc?.status.extracted])

  const running = state?.job?.state === 'running'

  // poll while a job runs; reload the page under review when its analysis finishes
  useEffect(() => {
    if (!running && !state?.busy_elsewhere) return
    const t = window.setInterval(loadState, 2000)
    return () => window.clearInterval(t)
  }, [running, state?.busy_elsewhere, loadState])

  useEffect(() => {
    const jp = state?.job?.pages.find((p) => p.number === page)
    const key = jp ? `${state?.job?.state}:${jp.phase}` : ''
    if (key !== lastPhase.current) {
      if (jp && (jp.phase === 'done' || jp.phase === 'cached') && !dirty) {
        loadReview(page)
        setImgStamp(Date.now())
      }
      lastPhase.current = key
    }
  }, [state, page, dirty, loadReview])

  // fit the page to the pane
  useEffect(() => {
    const el = paneRef.current
    if (!el) return
    const ro = new ResizeObserver(() => setWidth(el.clientWidth))
    ro.observe(el)
    setWidth(el.clientWidth)
    return () => ro.disconnect()
  }, [review?.number])

  // ------------------------------------------------------------ actions

  const visionModels = useMemo(() => models?.models.filter((m) => m.vision) ?? [], [models])
  const jobPage = (n: number): AiJobPage | undefined => state?.job?.pages.find((p) => p.number === n)

  const analyze = async (force: boolean) => {
    if (!docId || !model) return
    setBusy('analyze')
    setError(null)
    try {
      await api.aiAnalyze(docId, model, [...chosen].sort((a, b) => a - b), force)
      await loadState()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(null)
    }
  }

  const cancel = async () => {
    if (!docId) return
    setBusy('cancel')
    try {
      await api.aiCancel(docId)
      await loadState()
    } finally {
      setBusy(null)
    }
  }

  const save = async () => {
    if (!docId) return
    setBusy('save')
    setError(null)
    try {
      const r = await api.aiSaveRegions(docId, page, regions)
      setReview(r)
      setRegions(r.regions)
      setDirty(false)
      await loadState()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(null)
    }
  }

  const reset = async () => {
    if (!docId) return
    setBusy('save')
    try {
      const r = await api.aiResetRegions(docId, page)
      setReview(r)
      setRegions(r.regions)
      setDirty(false)
      setSelected(null)
      await loadState()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(null)
    }
  }

  const build = async () => {
    if (!docId) return
    if (dirty) await save()
    setBusy('build')
    setError(null)
    try {
      setBuilt(await api.docx(docId, 'ai'))
      await refreshDoc()
      await loadState()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(null)
    }
  }

  const edit = (next: AiRegion[]) => {
    setRegions(next)
    setDirty(true)
  }

  const removeSelected = useCallback(() => {
    if (selected === null) return
    setRegions((rs) => rs.filter((_, i) => i !== selected))
    setSelected(null)
    setDirty(true)
  }, [selected])

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement
      if (t && (t.tagName === 'INPUT' || t.tagName === 'SELECT' || t.tagName === 'TEXTAREA')) return
      if ((e.key === 'Delete' || e.key === 'Backspace') && selected !== null) {
        e.preventDefault()
        removeSelected()
      } else if (e.key === 'Escape') {
        setSelected(null)
        setMode('select')
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [selected, removeSelected])

  // ------------------------------------------------------------ canvas

  const toPage = (e: RPointerEvent): [number, number] => {
    const svg = svgRef.current
    if (!svg) return [0, 0]
    const pt = svg.createSVGPoint()
    pt.x = e.clientX
    pt.y = e.clientY
    const m = svg.getScreenCTM()
    if (!m) return [0, 0]
    const p = pt.matrixTransform(m.inverse())
    return [p.x, p.y]
  }

  const onDown = (e: RPointerEvent, index: number | null, handle = false) => {
    e.stopPropagation()
    const p = toPage(e)
    ;(e.target as Element).setPointerCapture?.(e.pointerId)
    if (mode === 'draw' && !handle) {
      const box: Box = [p[0], p[1], p[0], p[1]]
      setRegions((rs) => [...rs, { label: drawLabel, box, source: 'user' }])
      drag.current = { kind: 'draw', index: regions.length, start: p, orig: box }
      setSelected(regions.length)
      setDirty(true)
      return
    }
    if (index === null) {
      setSelected(null)
      return
    }
    setSelected(index)
    drag.current = { kind: handle ? 'resize' : 'move', index, start: p, orig: [...regions[index].box] as Box }
  }

  const onMove = (e: RPointerEvent) => {
    const d = drag.current
    if (!d) return
    const [x, y] = toPage(e)
    const dx = x - d.start[0]
    const dy = y - d.start[1]
    const [a, b, c, f] = d.orig
    let box: Box
    if (d.kind === 'move') box = [a + dx, b + dy, c + dx, f + dy]
    else if (d.kind === 'resize') box = [a, b, Math.max(a + 4, c + dx), Math.max(b + 4, f + dy)]
    else box = [Math.min(d.start[0], x), Math.min(d.start[1], y), Math.max(d.start[0], x), Math.max(d.start[1], y)]
    setRegions((rs) => rs.map((r, i) => (i === d.index ? { ...r, box, source: 'user' } : r)))
    setDirty(true)
  }

  const onUp = () => {
    const d = drag.current
    drag.current = null
    if (d?.kind === 'draw') {
      setRegions((rs) => {
        const r = rs[d.index]
        if (r && (r.box[2] - r.box[0] < 4 || r.box[3] - r.box[1] < 4)) {
          setSelected(null)
          return rs.filter((_, i) => i !== d.index)
        }
        return rs
      })
      setMode('select')
    }
  }

  // ------------------------------------------------------------ render

  if (!doc || !docId) return <EmptyState icon={<Bot />} title="No document" />
  if (!doc.status.extracted)
    return (
      <EmptyState icon={<Bot />} title="Extract the document first">
        <Button size="sm" className="mt-2" onClick={() => setView('extraction')}>
          Go to extraction
        </Button>
      </EmptyState>
    )

  const W = review?.width ?? 612
  const H = review?.height ?? 792
  const scale = Math.max(0.3, Math.min(1.6, (width - 32) / W))
  const sel = selected !== null ? regions[selected] : null
  const analysedPages = state?.pages.filter((p) => p.status !== 'none').length ?? 0
  const job = state?.job
  const otherBusy = !!state?.busy_elsewhere
  const modelInfo = models?.models.find((m) => m.name === model)

  return (
    <div className="grid h-full grid-cols-[270px_minmax(0,1fr)_320px] xl:grid-cols-[290px_minmax(0,1fr)_360px]">
      {/* ---------------------------------------------------- left: model + pages */}
      <aside className="bg-card flex min-h-0 flex-col border-r" aria-label="Local model and pages">
        <div className="space-y-2 border-b p-3">
          <div className="flex items-center gap-2 text-sm font-semibold">
            <Bot className="size-4" /> AI Conversion
          </div>
          <p className="text-muted-foreground text-xs">
            A local vision model finds the page's layout (headings, text, tables, charts, cards). You check it here, then the Word document is built from
            it with the extracted text, fonts and graphics.
          </p>
          <div className="flex items-start gap-1.5 rounded-md border border-emerald-200 bg-emerald-50 px-2 py-1.5 text-[11px] text-emerald-900">
            <ShieldCheck className="mt-0.5 size-3.5 shrink-0" />
            Runs on this computer (Ollama). The page images stay here; nothing is sent to an online service.
          </div>
        </div>

        <div className="space-y-2 border-b p-3">
          <div className="flex items-center justify-between">
            <span className="text-[11px] font-semibold uppercase">Local model</span>
            <Button size="xs" variant="ghost" onClick={loadModels} disabled={modelsBusy} title="Check Ollama again">
              {modelsBusy ? <Loader2 className="animate-spin" /> : <RefreshCw />}
            </Button>
          </div>
          {!models ? (
            <Loader2 className="text-muted-foreground size-4 animate-spin" />
          ) : !models.reachable ? (
            <ErrorNote>
              <div className="font-semibold">Ollama is not running</div>
              <div>Start the Ollama app (or run ollama serve), then press refresh. {models.error}</div>
            </ErrorNote>
          ) : visionModels.length === 0 ? (
            <ErrorNote>
              No model that can read images is installed. Install one, for example: <span className="font-mono">ollama pull qwen3-vl:30b-a3b-instruct</span>
            </ErrorNote>
          ) : (
            <>
              <div className="text-muted-foreground flex items-center gap-1 text-[11px]">
                <span className="size-2 rounded-full bg-emerald-500" /> Ollama {models.version} running
              </div>
              <select
                className="bg-background h-8 w-full rounded-md border px-1 text-xs"
                value={model}
                onChange={(e) => setModel(e.target.value)}
                aria-label="Model"
                disabled={running}
              >
                {models.models.map((m) => (
                  <option key={m.name} value={m.name} disabled={!m.vision}>
                    {m.name}
                    {m.name === models.recommended ? ' (recommended)' : ''}
                    {!m.vision ? ' (cannot read images)' : ''}
                  </option>
                ))}
              </select>
              {modelInfo && (
                <div className="text-muted-foreground text-[11px]">
                  {modelInfo.parameters} parameters · {formatBytes(modelInfo.size_bytes)} in memory{modelInfo.loaded ? ' · loaded' : ''}
                  {modelInfo.thinking && !modelInfo.name.includes('instruct') && (
                    <div className="text-amber-700">This model thinks before answering: slower on CPU. An "instruct" variant is faster.</div>
                  )}
                </div>
              )}
            </>
          )}
        </div>

        <div className="flex items-center justify-between px-3 pt-2">
          <span className="text-[11px] font-semibold uppercase">Pages</span>
          <span className="text-muted-foreground text-[11px]">
            {analysedPages} of {doc.page_count} with regions
          </span>
        </div>
        <div className="flex gap-1 px-3 py-1">
          <Button size="xs" variant="ghost" onClick={() => setChosen(new Set(doc.pages.map((p) => p.number)))} disabled={running}>
            All
          </Button>
          <Button size="xs" variant="ghost" onClick={() => setChosen(new Set())} disabled={running}>
            None
          </Button>
          <Button
            size="xs"
            variant="ghost"
            onClick={() => setChosen(new Set(state?.pages.filter((p) => p.status === 'none').map((p) => p.number)))}
            disabled={running}
            title="Pages without regions"
          >
            Not analysed
          </Button>
        </div>
        <ScrollArea className="min-h-0 flex-1">
          <ul className="space-y-0.5 px-2 pb-2">
            {(state?.pages ?? doc.pages.map((p) => ({ number: p.number, status: 'none' as const, model: null, regions: 0, seconds: null }))).map((p) => {
              const jp = jobPage(p.number)
              const live = jp && job && (job.state === 'running' || jp.phase === 'failed')
              return (
                <li key={p.number}>
                  <div
                    className={cn(
                      'flex cursor-pointer items-center gap-2 rounded-md px-1.5 py-1 text-xs',
                      p.number === page ? 'bg-accent' : 'hover:bg-accent/50',
                    )}
                    onClick={() => !dirty || window.confirm('Discard unsaved region changes on this page?') ? setPage(p.number) : undefined}
                  >
                    <input
                      type="checkbox"
                      aria-label={`Analyze page ${p.number}`}
                      checked={chosen.has(p.number)}
                      disabled={running}
                      onClick={(e) => e.stopPropagation()}
                      onChange={(e) => {
                        const next = new Set(chosen)
                        if (e.target.checked) next.add(p.number)
                        else next.delete(p.number)
                        setChosen(next)
                      }}
                    />
                    <span className="w-12 shrink-0 font-medium">Page {p.number}</span>
                    <span className="ml-auto flex min-w-0 items-center gap-1 truncate">
                      {live && jp ? (
                        <span className={cn('flex items-center gap-1 truncate', jp.phase === 'failed' ? 'text-red-700' : 'text-sky-800')} title={jp.error ?? ''}>
                          {(jp.phase === 'reading' || jp.phase === 'writing' || jp.phase === 'preparing') && <Loader2 className="size-3 animate-spin" />}
                          {PHASE_TEXT[jp.phase]}
                          {jp.phase === 'writing' ? ` · ${jp.tokens}` : ''}
                          {(jp.phase === 'reading' || jp.phase === 'writing') && jp.seconds ? ` · ${Math.round(jp.seconds)} s` : ''}
                        </span>
                      ) : p.status === 'reviewed' ? (
                        <Badge variant="ok">
                          <CheckCircle2 /> Reviewed
                        </Badge>
                      ) : p.status === 'done' ? (
                        <Badge variant="calculated" title={p.model ?? ''}>
                          <Bot /> {p.regions} regions
                        </Badge>
                      ) : (
                        <span className="text-muted-foreground">Rules</span>
                      )}
                    </span>
                  </div>
                </li>
              )
            })}
          </ul>
        </ScrollArea>
        <div className="space-y-2 border-t p-3">
          {job && job.state === 'running' ? (
            <>
              <div className="text-xs">
                <div className="font-medium">
                  Analysing {job.pages.filter((p) => ['done', 'cached', 'failed', 'cancelled'].includes(p.phase)).length} of {job.pages.length} page(s)…
                </div>
                <div className="text-muted-foreground">
                  {minutes(job.elapsed)} so far · about {minutes(job.eta_seconds)} left ({minutes(job.seconds_per_page)} per page)
                </div>
              </div>
              <div className="bg-muted h-1.5 overflow-hidden rounded">
                <div
                  className="h-full bg-sky-600 transition-all"
                  style={{ width: `${(100 * job.elapsed) / Math.max(1, job.elapsed + job.eta_seconds)}%` }}
                />
              </div>
              <Button size="sm" variant="outline" className="w-full" onClick={cancel} disabled={busy === 'cancel'}>
                <CircleStop /> Stop
              </Button>
            </>
          ) : (
            <>
              {otherBusy && <InfoNote>Another document is being analysed; wait for it to finish.</InfoNote>}
              <Button
                className="w-full"
                onClick={() => analyze(false)}
                disabled={!models?.reachable || !model || chosen.size === 0 || busy === 'analyze' || otherBusy}
              >
                {busy === 'analyze' ? <Loader2 className="animate-spin" /> : <Play />} Analyze {chosen.size} page{chosen.size === 1 ? '' : 's'}
              </Button>
              <Button
                size="xs"
                variant="ghost"
                className="w-full"
                onClick={() => analyze(true)}
                disabled={!models?.reachable || !model || chosen.size === 0 || otherBusy}
                title="Ask the model again even for pages it already analysed (your corrections are kept separately until you reset them)"
              >
                <RefreshCw /> Analyze again (ignore saved answers)
              </Button>
              <div className="text-muted-foreground text-[11px]">
                On this computer's CPU a page takes about 2–3 minutes; the first page also loads the model. You can review finished pages while the
                others run.
              </div>
              {job && job.state !== 'running' && (
                <div className="text-muted-foreground text-[11px]">
                  Last run: {job.state}, {job.pages.filter((p) => p.phase === 'done').length} analysed, {job.pages.filter((p) => p.phase === 'cached').length}{' '}
                  already done, {job.pages.filter((p) => p.phase === 'failed').length} failed ({minutes(job.elapsed)}).
                </div>
              )}
            </>
          )}
        </div>
      </aside>

      {/* ---------------------------------------------------- centre: page + regions */}
      <section className="flex min-h-0 flex-col" aria-label="Page layout review">
        <div className="bg-card flex flex-wrap items-center gap-1.5 border-b px-2 py-1.5">
          <span className="mr-1 text-sm font-semibold">Page {page}</span>
          <Button size="xs" variant={mode === 'select' ? 'secondary' : 'ghost'} onClick={() => setMode('select')} title="Select, move (drag) and resize (corner) regions">
            <MousePointer2 /> Select
          </Button>
          <Button size="xs" variant={mode === 'draw' ? 'secondary' : 'ghost'} onClick={() => setMode('draw')} title="Drag on the page to add a region">
            <SquareDashed /> Draw
          </Button>
          <select
            className="bg-background h-7 rounded-md border px-1 text-xs"
            aria-label={sel ? 'Type of the selected region' : 'Type of new regions'}
            value={sel ? sel.label : drawLabel}
            onChange={(e) => {
              const v = e.target.value as AiLabel
              if (sel && selected !== null) edit(regions.map((r, i) => (i === selected ? { ...r, label: v, source: 'user' } : r)))
              else setDrawLabel(v)
            }}
          >
            {AI_LABELS.map((l) => (
              <option key={l} value={l}>
                {LABEL[l].name}
              </option>
            ))}
          </select>
          <Button size="xs" variant="ghost" onClick={removeSelected} disabled={selected === null} title="Delete the selected region (Delete key)">
            <Trash2 />
          </Button>
          <span className="bg-border mx-1 h-5 w-px" />
          <Button size="xs" variant="ghost" onClick={() => setShowPieces((v) => !v)} title="Show the extracted text pieces">
            {showPieces ? <EyeOff /> : <Eye />} Text pieces
          </Button>
          <div className="ml-auto flex items-center gap-1.5">
            {dirty && <span className="text-[11px] text-amber-700">Unsaved changes</span>}
            <Button size="xs" variant="outline" onClick={reset} disabled={!review || review.regions_source !== 'user' || busy === 'save'} title="Back to the model's regions">
              <RotateCcw /> AI regions
            </Button>
            <Button size="xs" onClick={save} disabled={!dirty || busy === 'save'}>
              {busy === 'save' ? <Loader2 className="animate-spin" /> : <Save />} Save corrections
            </Button>
          </div>
        </div>
        {sel && <div className="bg-muted/40 border-b px-3 py-1 text-[11px]">{LABEL[sel.label].name}: {LABEL[sel.label].hint}</div>}
        <div ref={paneRef} className="min-h-0 flex-1 overflow-auto">
          {review ? (
            <div className="p-4">
              {regions.length === 0 && (
                <div className="mx-auto mb-3 max-w-xl">
                  <InfoNote>
                    No layout regions on this page yet: the rule engine lays it out. Analyze it with the local model (left), or draw regions yourself with
                    Draw.
                  </InfoNote>
                </div>
              )}
              <div className="relative mx-auto shadow-sm" style={{ width: W * scale, height: H * scale }}>
                <img
                  src={api.aiPageImageUrl(docId, page, imgStamp)}
                  alt={`Page ${page} as the model sees it`}
                  className="absolute inset-0 size-full border select-none"
                  draggable={false}
                />
                <svg
                  ref={svgRef}
                  className={cn('absolute inset-0 size-full', mode === 'draw' ? 'cursor-crosshair' : 'cursor-default')}
                  viewBox={`0 0 ${W} ${H}`}
                  onPointerDown={(e) => onDown(e, null)}
                  onPointerMove={onMove}
                  onPointerUp={onUp}
                  role="application"
                  aria-label="Layout regions; drag to move, corner to resize"
                >
                  {showPieces &&
                    review.units.map((u) => (
                      <rect key={u.id} x={u.box[0]} y={u.box[1]} width={u.box[2] - u.box[0]} height={u.box[3] - u.box[1]} fill="none" stroke="#94a3b8" strokeWidth={0.4}>
                        <title>{`${u.id}: ${u.text}`}</title>
                      </rect>
                    ))}
                  {regions.map((r, i) => {
                    const c = LABEL[r.label].color
                    const [x0, y0, x1, y1] = r.box
                    const isSel = i === selected
                    const group = r.label === 'card' || r.label === 'tile' || r.label === 'header' || r.label === 'footer'
                    return (
                      <g key={i}>
                        <rect
                          x={x0}
                          y={y0}
                          width={x1 - x0}
                          height={y1 - y0}
                          fill={c}
                          fillOpacity={group ? 0.02 : isSel ? 0.16 : 0.08}
                          stroke={c}
                          strokeWidth={isSel ? 1.6 : 0.8}
                          strokeDasharray={group ? '3 2' : undefined}
                          className={mode === 'select' ? 'cursor-move' : undefined}
                          onPointerDown={(e) => onDown(e, i)}
                        >
                          <title>{`${LABEL[r.label].name}${r.source === 'user' ? ' (your change)' : ''}`}</title>
                        </rect>
                        <text x={x0 + 1} y={y0 - 1.5} fontSize={6} fill={c} fontWeight={600} style={{ pointerEvents: 'none' }}>
                          {LABEL[r.label].name}
                          {r.source === 'user' ? ' ✎' : ''}
                        </text>
                        {isSel && (
                          <rect
                            x={x1 - 3}
                            y={y1 - 3}
                            width={6}
                            height={6}
                            fill="white"
                            stroke={c}
                            strokeWidth={1}
                            className="cursor-nwse-resize"
                            onPointerDown={(e) => onDown(e, i, true)}
                          />
                        )}
                      </g>
                    )
                  })}
                  {hover && (
                    <rect
                      x={hover[0] - 2}
                      y={hover[1] - 2}
                      width={hover[2] - hover[0] + 4}
                      height={hover[3] - hover[1] + 4}
                      fill="none"
                      stroke="#0f172a"
                      strokeWidth={1.4}
                      strokeDasharray="4 2"
                      style={{ pointerEvents: 'none' }}
                    />
                  )}
                </svg>
              </div>
              <p className="text-muted-foreground mx-auto mt-2 max-w-2xl text-center text-[11px]">
                The image is the page as regenerated from the extraction (form-field values drawn in). Regions only decide the structure; the text,
                fonts, positions and graphics always come from the extraction.
              </p>
            </div>
          ) : (
            <div className="flex h-full items-center justify-center">
              <Loader2 className="text-muted-foreground size-5 animate-spin" />
            </div>
          )}
        </div>
      </section>

      {/* ---------------------------------------------------- right: structure + build */}
      <aside className="bg-card min-h-0 border-l" aria-label="Structure and build">
        <ScrollArea className="h-full">
          <div className="space-y-3 p-3">
            {error && <ErrorNote>{error}</ErrorNote>}
            <div>
              <div className="mb-1 flex items-center justify-between">
                <span className="text-[11px] font-semibold uppercase">Word structure of this page</span>
                {review && (
                  <span className="text-muted-foreground text-[11px]">
                    {review.regions_source === 'user' ? 'your corrections' : review.regions_source === 'model' ? review.model : 'rule engine'}
                  </span>
                )}
              </div>
              {dirty && <div className="mb-1 text-[11px] text-amber-700">Save the corrections to update the structure.</div>}
              {review && review.outline.length > 0 ? (
                <ul className="space-y-0.5 text-xs">
                  {review.outline.map((b, i) => (
                    <OutlineItem key={i} block={b} review={review} onHover={setHover} />
                  ))}
                </ul>
              ) : (
                <div className="text-muted-foreground text-xs">No regions: the rule engine decides this page's structure.</div>
              )}
            </div>
            {review && review.warnings.length > 0 && (
              <div className="rounded-md border border-amber-200 bg-amber-50 text-xs text-amber-900">
                <div className="flex items-center gap-1 px-2 py-1 font-semibold">
                  <AlertTriangle className="size-3.5" /> Check these
                </div>
                {review.warnings.map((w, i) => (
                  <div
                    key={i}
                    className="border-t border-amber-200 px-2 py-1"
                    onMouseEnter={() => {
                      const us = review.units.filter((u) => w.ids.includes(u.id))
                      if (us.length) setHover([Math.min(...us.map((u) => u.box[0])), Math.min(...us.map((u) => u.box[1])), Math.max(...us.map((u) => u.box[2])), Math.max(...us.map((u) => u.box[3]))])
                    }}
                    onMouseLeave={() => setHover(null)}
                  >
                    {w.message}
                    {w.ids.length > 0 && (
                      <div className="text-amber-800/80 mt-0.5 truncate font-mono text-[10px]">
                        {review.units
                          .filter((u) => w.ids.includes(u.id))
                          .slice(0, 4)
                          .map((u) => u.text)
                          .join(' · ')}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            )}
            {review?.stats && review.regions_source !== 'none' && review.stats.total_seconds !== undefined && (
              <div className="text-muted-foreground text-[11px]">
                Model answer: {review.stats.output_tokens} tokens in {minutes(Number(review.stats.total_seconds))} ({review.created_at?.replace('T', ' ').slice(0, 16)})
                {Number(review.stats.drawn_in) > 0 && ` · ${review.stats.drawn_in} form-field text(s) drawn onto the image`}
              </div>
            )}

            <div className="space-y-2 rounded-md border p-2">
              <div className="flex items-center gap-1.5 text-sm font-semibold">
                <FileType className="size-4" /> Build the Word document
              </div>
              <p className="text-muted-foreground text-xs">
                Pages with regions are laid out from them; the other pages by the rule engine. The template mapping and fill steps use this document.
              </p>
              <Button className="w-full" onClick={build} disabled={busy === 'build' || analysedPages === 0}>
                {busy === 'build' ? <Loader2 className="animate-spin" /> : <Cpu />} Build with AI structure
              </Button>
              {analysedPages === 0 && <div className="text-muted-foreground text-[11px]">Analyze or draw at least one page first.</div>}
              {(built || state?.docx_engine) && (
                <div className="rounded-md bg-emerald-50 px-2 py-1.5 text-xs text-emerald-900">
                  {built ? (
                    <>
                      Built in {Math.round(built.duration_ms / 100) / 10} s with the AI engine: page(s) {built.ai_pages.join(', ') || 'none'} from regions
                      {built.ai_reviewed_pages.length > 0 && ` (${built.ai_reviewed_pages.join(', ')} corrected by you)`}, the rest by rules.
                    </>
                  ) : (
                    <>
                      Current Word document: {state?.docx_engine === 'ai' ? `AI engine (pages ${state.docx_ai_pages.join(', ') || 'none'} from regions)` : 'rule engine'}.
                    </>
                  )}
                  <div className="mt-1 flex gap-1.5">
                    <Button size="xs" variant="outline" onClick={() => setView('word')}>
                      <FileType /> Word Export
                    </Button>
                    <Button size="xs" variant="outline" asChild>
                      <a href={api.docxDownloadUrl(docId)} download>
                        .docx
                      </a>
                    </Button>
                  </div>
                </div>
              )}
            </div>

            <div className="text-muted-foreground space-y-1 text-[11px]">
              <div className="font-semibold uppercase">Region types</div>
              {AI_LABELS.map((l) => (
                <div key={l} className="flex items-start gap-1.5">
                  <span className="mt-0.5 size-2.5 shrink-0 rounded-sm" style={{ background: LABEL[l].color }} />
                  <span>
                    <span className="text-foreground font-medium">{LABEL[l].name}</span>: {LABEL[l].hint}
                  </span>
                </div>
              ))}
            </div>
          </div>
        </ScrollArea>
      </aside>
    </div>
  )
}

function OutlineItem({ block, review, onHover }: { block: AiOutlineBlock; review: AiPageReview; onHover: (b: Box | null) => void }) {
  const first = block.ids?.length ? review.units.find((u) => u.id === block.ids![0])?.text ?? '' : ''
  const icon =
    block.type === 'table' ? <Table2 className="size-3.5 text-emerald-700" /> : block.type === 'figure' ? <ImageIcon className="size-3.5 text-orange-600" /> : block.type === 'columns' ? <Columns2 className="size-3.5 text-slate-600" /> : <Type className="size-3.5 text-blue-700" />
  const label =
    block.type === 'table'
      ? `Table ${block.rows}×${block.cols}${block.header_rows ? `, ${block.header_rows} heading row` : ''}`
      : block.type === 'figure'
        ? 'Chart / figure (moves with the text above)'
        : block.type === 'columns'
          ? `${block.columns?.length} columns side by side`
          : 'Text'
  return (
    <li>
      <div
        className="hover:bg-accent flex items-center gap-1.5 rounded px-1 py-0.5"
        onMouseEnter={() => onHover(block.box)}
        onMouseLeave={() => onHover(null)}
      >
        {icon}
        <span className="font-medium whitespace-nowrap">{label}</span>
        {block.type !== 'columns' && <span className="text-muted-foreground truncate">{first}</span>}
      </div>
      {block.type === 'columns' && (
        <ul className="ml-3 border-l pl-2">
          {block.columns?.map((col, k) => (
            <li key={k}>
              <div className="text-muted-foreground text-[10px] uppercase">Column {k + 1}</div>
              <ul>
                {col.map((b, j) => (
                  <OutlineItem key={j} block={b} review={review} onHover={onHover} />
                ))}
              </ul>
            </li>
          ))}
        </ul>
      )}
    </li>
  )
}
