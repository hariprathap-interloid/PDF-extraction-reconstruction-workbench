import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Braces,
  ChevronLeft,
  ChevronRight,
  Copy,
  Database,
  Download,
  Eye,
  ExternalLink,
  FileType,
  Loader2,
  Plus,
  Rows3,
  Save,
  Sparkles,
  Trash2,
  Type,
  X,
  ZoomIn,
  ZoomOut,
} from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { ScrollArea } from '@/components/ui/scroll-area'
import { Separator } from '@/components/ui/separator'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { EmptyState, ErrorNote, InfoNote } from '@/components/common'
import { PdfPage, usePdf } from '@/components/PdfPage'
import { api } from '@/lib/api'
import { rectToView } from '@/lib/geom'
import { dataPaths, itemPaths, preview, resolve } from '@/lib/jsonpath'
import { useStore } from '@/lib/store'
import {
  VALUE_FORMATS,
  type Element,
  type Extraction,
  type FillRender,
  type FillReport,
  type Mapping,
  type MappingField,
  type MockSource,
  type PageInfo,
  type RowSuggestion,
  type Suggestions,
  type TemplateApi,
  type TextSuggestion,
  type ValueFormat,
} from '@/lib/types'
import { cn } from '@/lib/utils'

const COLORS = ['#2563eb', '#16a34a', '#c026d3', '#ea580c', '#0891b2', '#ca8a04', '#dc2626', '#7c3aed', '#0d9488', '#db2777']

/** Where clicked elements go: a text field, one column of a table-row field, or its list of the PDF's other sample rows. */
type Target = { field: number; col: number | null | 'drop' }
type Tab = 'fields' | 'suggest' | 'api' | 'preview'

function slug(text: string, taken: Set<string>): string {
  let base = text
    .toLowerCase()
    .normalize('NFKD')
    .replace(/[^a-z0-9]+/g, '_')
    .replace(/^_+|_+$/g, '')
    .slice(0, 28)
  if (!/^[a-z]/.test(base)) base = `field_${base}`.replace(/_+$/, '')
  let key = base || 'field'
  for (let i = 2; taken.has(key); i++) key = `${base}_${i}`
  return key
}

function elText(e: Element | undefined): string {
  return e ? String(e.properties.text?.value ?? '').trim() : ''
}

/** element id -> where it is mapped */
function owners(m: Mapping): Map<string, Target> {
  const out = new Map<string, Target>()
  m.fields.forEach((f, fi) => {
    f.element_ids.forEach((id) => out.set(id, { field: fi, col: null }))
    f.columns.forEach((c, ci) => c.element_ids.forEach((id) => out.set(id, { field: fi, col: ci })))
    f.drop_element_ids.forEach((id) => out.set(id, { field: fi, col: 'drop' }))
  })
  return out
}

function textField(key: string, ids: string[], path = '', format: ValueFormat = 'text'): MappingField {
  return { key, label: '', type: 'text', element_ids: ids, columns: [], path, format, drop_element_ids: [] }
}

export function MappingView() {
  const { doc, docId, loadExtraction, setView, refreshDoc, pendingMap, setPendingMap } = useStore()
  const [ex, setEx] = useState<Extraction | null>(null)
  const [mapping, setMapping] = useState<Mapping | null>(null)
  const [dirty, setDirty] = useState(false)
  const [target, setTarget] = useState<Target | null>(null)
  const [page, setPage] = useState(1)
  const [scale, setScale] = useState(1.1)
  const [tab, setTab] = useState<Tab>('fields')
  const [apiJson, setApiJson] = useState<TemplateApi | null>(null)
  const [busy, setBusy] = useState<'save' | 'build' | 'suggest' | 'fill' | 'render' | 'open' | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [copied, setCopied] = useState(false)
  const [sources, setSources] = useState<MockSource[]>([])
  const [mock, setMock] = useState<unknown>(undefined)
  const [suggestions, setSuggestions] = useState<Suggestions | null>(null)
  const [fill, setFill] = useState<FillReport | null>(null)
  const [render, setRender] = useState<FillRender | null>(null)
  const [renderBust, setRenderBust] = useState<number | null>(null)
  const [previewPage, setPreviewPage] = useState(1)
  const [opened, setOpened] = useState<string | null>(null)
  const { doc: pdf } = usePdf(docId && doc?.status.extracted ? api.originalUrl(docId) : null)
  const { doc: filledPdf, error: filledError } = usePdf(docId && renderBust ? api.fillRenderedUrl(docId, renderBust) : null)

  useEffect(() => {
    if (doc?.status.extracted) loadExtraction().then(setEx)
  }, [doc?.status.extracted, loadExtraction])

  useEffect(() => {
    api.mockSources().then(
      (r) => setSources(r.sources),
      () => setSources([]),
    )
  }, [])

  useEffect(() => {
    if (!docId || !doc?.status.extracted) return
    let live = true // a response for an earlier request must not overwrite later edits
    api.mapping(docId).then(
      (m) => {
        if (!live) return
        setMapping(m)
        setDirty(false)
      },
      (e) => live && setError((e as Error).message),
    )
    api.templateApi(docId).then(
      (a) => live && setApiJson(a),
      () => live && setApiJson(null),
    )
    api.fillReport(docId).then(
      (r) => {
        if (!live) return
        setFill(r)
        setRenderBust(Date.now()) // shows the last Word render, when there is one
      },
      () => live && setFill(null),
    )
    return () => {
      live = false
    }
  }, [docId, doc?.status.extracted])

  const source = mapping?.source ?? null
  useEffect(() => {
    setSuggestions(null)
    if (!source) {
      setMock(undefined)
      return
    }
    let live = true
    api.mockData(source).then(
      (d) => live && setMock(d),
      (e) => {
        if (!live) return
        setMock(undefined)
        setError((e as Error).message)
      },
    )
    return () => {
      live = false
    }
  }, [source])

  const byId = useMemo(() => new Map(ex?.elements.map((e) => [e.id, e]) ?? []), [ex])
  const own = useMemo(() => (mapping ? owners(mapping) : new Map<string, Target>()), [mapping])
  const paths = useMemo(() => (mock === undefined ? { scalars: [], arrays: [] } : dataPaths(mock)), [mock])

  const update = useCallback((fn: (m: Mapping) => Mapping) => {
    setMapping((m) => (m ? fn(structuredClone(m)) : m))
    setDirty(true)
  }, [])

  // elements sent from the Inspector: a new text field holding them
  useEffect(() => {
    if (!pendingMap || !mapping || !ex) return
    const fresh = pendingMap.ids.filter((id) => !own.has(id) && byId.get(id)?.type === 'text')
    setPage(pendingMap.page)
    setPendingMap(null)
    if (!fresh.length) return
    const taken = new Set(mapping.fields.map((f) => f.key))
    const key = slug(elText(byId.get(fresh[0])), taken)
    update((m) => {
      m.fields.push(textField(key, fresh))
      return m
    })
    setTarget({ field: mapping.fields.length, col: null })
    setTab('fields')
  }, [pendingMap, mapping, ex, own, byId, setPendingMap, update])

  if (!doc || !docId) return <EmptyState icon={<Braces />} title="No document" />
  if (!doc.status.extracted)
    return (
      <EmptyState icon={<Braces />} title="Extract the document first">
        <Button size="sm" className="mt-2" onClick={() => setView('extraction')}>
          Go to extraction
        </Button>
      </EmptyState>
    )
  if (!ex || !mapping) return <EmptyState icon={<Braces />} title="Loading…" />
  const pageInfo = ex.pages.find((p) => p.number === page) ?? ex.pages[0]
  const texts = ex.elements.filter((e) => e.page === pageInfo.number && e.type === 'text')

  const clickElement = (id: string) => {
    const o = own.get(id)
    if (o) {
      const same = target && o.field === target.field && o.col === target.col
      if (!same) {
        setTarget(o) // show which field holds it; a second click removes it
        return
      }
      update((m) => {
        const f = m.fields[o.field]
        if (o.col === null) f.element_ids = f.element_ids.filter((x) => x !== id)
        else if (o.col === 'drop') f.drop_element_ids = f.drop_element_ids.filter((x) => x !== id)
        else f.columns[o.col].element_ids = f.columns[o.col].element_ids.filter((x) => x !== id)
        return m
      })
      return
    }
    if (target && mapping.fields[target.field]) {
      const f = mapping.fields[target.field]
      if (f.type === 'table_row' && target.col === null) {
        // a table-row field takes elements per column: a new column for this one
        const taken = new Set(f.columns.map((c) => c.key))
        update((m) => {
          // a sample value is a poor column name when it is a number: column_N then
          const t = elText(byId.get(id))
          const key = /[a-z]/i.test(t) ? slug(t, taken) : slug(`column_${f.columns.length + 1}`, taken)
          m.fields[target.field].columns.push({ key, label: '', element_ids: [id], path: '', format: 'text' })
          return m
        })
        return // the field stays active: the next cell becomes the next column
      }
      update((m) => {
        const g = m.fields[target.field]
        if (target.col === null) g.element_ids.push(id)
        else if (target.col === 'drop') g.drop_element_ids.push(id)
        else g.columns[target.col].element_ids.push(id)
        return m
      })
      return
    }
    addField('text', id)
  }

  const addField = (type: MappingField['type'], first?: string) => {
    const taken = new Set(mapping.fields.map((f) => f.key))
    const key = first ? slug(elText(byId.get(first)), taken) : slug(type === 'text' ? 'field' : 'rows', taken)
    const field: MappingField = type === 'text' ? textField(key, first ? [first] : []) : { ...textField(key, []), type }
    update((m) => {
      m.fields.push(field)
      return m
    })
    setTarget({ field: mapping.fields.length, col: null })
  }

  const addSuggestions = (text: TextSuggestion[], rows: RowSuggestion[]) => {
    update((m) => {
      const taken = new Set(m.fields.map((f) => f.key))
      const used = new Set(owners(m).keys())
      for (const r of rows) {
        const ids = [...r.columns.flatMap((c) => c.element_ids), ...r.drop_element_ids]
        if (ids.some((id) => used.has(id))) continue
        ids.forEach((id) => used.add(id))
        const key = slug(r.key, taken)
        taken.add(key)
        m.fields.push({
          ...textField(key, [], r.path),
          type: 'table_row',
          columns: r.columns.map((c) => ({ key: c.key, label: '', element_ids: c.element_ids, path: c.path, format: c.format })),
          drop_element_ids: r.drop_element_ids,
        })
      }
      for (const t of text) {
        const ids = t.element_ids.filter((id) => !used.has(id))
        if (!ids.length) continue
        ids.forEach((id) => used.add(id))
        const key = slug(t.key, taken)
        taken.add(key)
        m.fields.push(textField(key, ids, t.path, t.format))
      }
      return m
    })
  }

  const save = async (): Promise<boolean> => {
    setBusy('save')
    setError(null)
    try {
      const m = await api.saveMapping(docId, mapping)
      setMapping(m)
      setDirty(false)
      setApiJson(await api.templateApi(docId))
      return true
    } catch (e) {
      setError((e as Error).message)
      return false
    } finally {
      setBusy(null)
    }
  }

  const build = async () => {
    if (dirty && !(await save())) return
    setBusy('build')
    setError(null)
    try {
      await api.docx(docId)
      await refreshDoc()
      setApiJson(await api.templateApi(docId))
      setTab('api')
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(null)
    }
  }

  const findSuggestions = async () => {
    if (!source) return
    if (dirty && !(await save())) return
    setBusy('suggest')
    setError(null)
    try {
      setSuggestions(await api.suggest(docId, source))
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(null)
    }
  }

  /** Save, (re)build the template when needed, fill it with the mock data, then lay it out with Word. */
  const fillAndRender = async () => {
    if (!source) return
    if (dirty && !(await save())) return
    setError(null)
    setOpened(null)
    setRender(null)
    setRenderBust(null)
    setBusy('fill')
    try {
      setFill(await api.fill(docId, source))
      await refreshDoc()
      setApiJson(await api.templateApi(docId))
    } catch (e) {
      setError((e as Error).message)
      setBusy(null)
      return
    }
    setBusy('render')
    try {
      setRender(await api.fillRender(docId))
      setRenderBust(Date.now())
      setPreviewPage(1)
    } catch (e) {
      setError(`The filled .docx was written, but Word could not render it: ${(e as Error).message}`)
    } finally {
      setBusy(null)
    }
  }

  const openInWord = async () => {
    setBusy('open')
    setError(null)
    try {
      setOpened((await api.fillOpen(docId)).opened)
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(null)
    }
  }

  const copyPayload = async () => {
    if (!apiJson) return
    await navigator.clipboard.writeText(JSON.stringify(apiJson.example_payload, null, 2))
    setCopied(true)
    setTimeout(() => setCopied(false), 1500)
  }

  const mappedOnPage = texts.filter((e) => own.has(e.id)).length
  const showPreview = tab === 'preview' && !!filledPdf
  const previewCount = filledPdf?.numPages ?? 0
  const pp = Math.min(previewPage, Math.max(previewCount, 1))

  return (
    <div className="grid h-full grid-cols-[minmax(0,1fr)_380px] xl:grid-cols-[minmax(0,1fr)_440px]">
      <section aria-label="Page" className="flex min-h-0 flex-col">
        <div className="bg-card flex items-center gap-1 border-b px-2 py-1.5">
          {showPreview ? (
            <>
              <Button size="icon" variant="ghost" aria-label="Previous page" disabled={pp <= 1} onClick={() => setPreviewPage(pp - 1)}>
                <ChevronLeft />
              </Button>
              <span className="font-mono text-xs">
                {pp} / {previewCount}
              </span>
              <Button size="icon" variant="ghost" aria-label="Next page" disabled={pp >= previewCount} onClick={() => setPreviewPage(pp + 1)}>
                <ChevronRight />
              </Button>
            </>
          ) : (
            <>
              <Button size="icon" variant="ghost" aria-label="Previous page" disabled={page <= 1} onClick={() => setPage(page - 1)}>
                <ChevronLeft />
              </Button>
              <span className="font-mono text-xs">
                {pageInfo.number} / {ex.page_count}
              </span>
              <Button size="icon" variant="ghost" aria-label="Next page" disabled={page >= ex.page_count} onClick={() => setPage(page + 1)}>
                <ChevronRight />
              </Button>
            </>
          )}
          <Separator orientation="vertical" className="mx-1 !h-5" />
          <Button size="icon" variant="ghost" aria-label="Zoom out" onClick={() => setScale((s) => Math.max(0.4, +(s - 0.2).toFixed(2)))}>
            <ZoomOut />
          </Button>
          <span className="w-10 text-center font-mono text-xs">{Math.round(scale * 100)}%</span>
          <Button size="icon" variant="ghost" aria-label="Zoom in" onClick={() => setScale((s) => Math.min(5, +(s + 0.2).toFixed(2)))}>
            <ZoomIn />
          </Button>
          <div className="text-muted-foreground ml-auto hidden text-[11px] lg:block">
            {showPreview
              ? `Filled document as Microsoft Word lays it out${render ? ` · ${render.word_pages} Word page(s) for ${render.pdf_pages} PDF page(s)` : ''}`
              : `${mappedOnPage} of ${texts.length} text elements mapped on this page · click text to add it to the active field`}
          </div>
        </div>
        <div className="bg-muted/60 min-h-0 flex-1 overflow-auto p-6">
          <div className="mx-auto w-fit">
            {showPreview ? (
              <PdfPage doc={filledPdf} page={pp} scale={scale} label={`Filled document, Word page ${pp}`} />
            ) : (
              <PdfPage doc={pdf} page={pageInfo.number} scale={scale} label={`Original page ${pageInfo.number}`}>
                {(vp) => <TextOverlay vp={vp} page={pageInfo} els={texts} own={own} target={target} mapping={mapping} onClick={clickElement} />}
              </PdfPage>
            )}
          </div>
        </div>
      </section>

      <aside aria-label="Template mapping" className="bg-card flex min-h-0 flex-col border-l">
        <div className="space-y-2 border-b p-3">
          <div className="flex flex-wrap items-center gap-2">
            <div className="mr-auto text-sm font-semibold">Template mapping</div>
            <Button size="xs" variant="outline" onClick={save} disabled={!!busy || !dirty}>
              {busy === 'save' ? <Loader2 className="animate-spin" /> : <Save />} Save
            </Button>
            <Button size="xs" onClick={build} disabled={!!busy || !mapping.fields.length}>
              {busy === 'build' ? <Loader2 className="animate-spin" /> : <FileType />} Build tagged template
            </Button>
          </div>
          <label className="flex items-center gap-2 text-xs">
            <Database className="text-muted-foreground size-3.5" />
            <span className="text-muted-foreground">Mock API data</span>
            <select
              className="bg-background h-7 min-w-0 flex-1 rounded-md border px-1"
              value={source ?? ''}
              aria-label="Mock API data source"
              onChange={(e) =>
                update((m) => {
                  m.source = e.target.value || null
                  return m
                })
              }
            >
              <option value="">none</option>
              {sources.map((s) => (
                <option key={s.id} value={s.id} title={s.description}>
                  {s.title} ({s.id})
                </option>
              ))}
            </select>
          </label>
          {dirty && <div className="text-[11px] text-amber-700">Unsaved changes.</div>}
          {error && <ErrorNote>{error}</ErrorNote>}
          <Tabs value={tab} onValueChange={(v) => setTab(v as Tab)}>
            <TabsList>
              <TabsTrigger value="fields">
                <Type /> Fields {mapping.fields.length ? `(${mapping.fields.length})` : ''}
              </TabsTrigger>
              <TabsTrigger value="suggest">
                <Sparkles /> Suggest
              </TabsTrigger>
              <TabsTrigger value="api">
                <Braces /> API JSON
              </TabsTrigger>
              <TabsTrigger value="preview">
                <Eye /> Preview
              </TabsTrigger>
            </TabsList>
          </Tabs>
        </div>
        <datalist id="dl-scalar-paths">
          {paths.scalars.map((p) => (
            <option key={p} value={p} />
          ))}
        </datalist>
        <datalist id="dl-array-paths">
          {paths.arrays.map((p) => (
            <option key={p} value={p} />
          ))}
        </datalist>
        <ScrollArea className="min-h-0 flex-1">
          <div className="space-y-3 p-3">
            {tab === 'fields' && (
              <FieldsPanel
                mapping={mapping}
                mock={mock}
                byId={byId}
                target={target}
                setTarget={setTarget}
                update={update}
                addField={addField}
                setPage={setPage}
              />
            )}
            {tab === 'suggest' && (
              <SuggestPanel
                source={source}
                suggestions={suggestions}
                own={own}
                busy={busy === 'suggest'}
                disabled={!!busy}
                onFind={findSuggestions}
                onAdd={addSuggestions}
                setPage={setPage}
                byId={byId}
              />
            )}
            {tab === 'api' && <ApiPanel api={apiJson} docId={docId} dirty={dirty} copied={copied} onCopy={copyPayload} onWord={() => setView('word')} />}
            {tab === 'preview' && (
              <PreviewPanel
                docId={docId}
                source={source}
                hasFields={mapping.fields.length > 0}
                busy={busy}
                fill={fill}
                rendered={!!filledPdf}
                renderError={renderBust && !filledPdf ? filledError : null}
                opened={opened}
                onFill={fillAndRender}
                onOpen={openInWord}
              />
            )}
          </div>
        </ScrollArea>
      </aside>
    </div>
  )
}

function TextOverlay({
  vp,
  page,
  els,
  own,
  target,
  mapping,
  onClick,
}: {
  vp: import('@/lib/pdf').PageViewport
  page: PageInfo
  els: Element[]
  own: Map<string, Target>
  target: Target | null
  mapping: Mapping
  onClick: (id: string) => void
}) {
  const m = page.to_pdf_matrix
  return (
    <svg width={vp.width} height={vp.height} className="absolute inset-0" role="img" aria-label="Text elements">
      {els.map((e) => {
        const r = rectToView(vp, m, e.bbox)
        const o = own.get(e.id)
        const color = o ? COLORS[o.field % COLORS.length] : '#64748b'
        const active = !!o && !!target && o.field === target.field && (target.col === null || o.col === target.col)
        const f = o ? mapping.fields[o.field] : null
        const drop = o?.col === 'drop'
        const name =
          f && o
            ? o.col === null
              ? f.key
              : o.col === 'drop'
                ? `${f.key}:pdf-row (removed when filled)`
                : `${f.key}.${f.columns[o.col]?.key}`
            : null
        return (
          <g key={e.id} onClick={() => onClick(e.id)} className="cursor-pointer">
            <rect
              x={r.x - 1}
              y={r.y - 1}
              width={Math.max(r.w, 1) + 2}
              height={Math.max(r.h, 1) + 2}
              fill={o && !drop ? color : 'transparent'}
              fillOpacity={o && !drop ? (active ? 0.3 : 0.15) : 0}
              stroke={color}
              strokeOpacity={o ? 0.9 : 0.35}
              strokeWidth={active ? 2 : 0.75}
              strokeDasharray={drop ? '3 2' : undefined}
            />
            <title>{`${e.id}${name ? ` → ${name}` : ''} · ${elText(e).slice(0, 80)}`}</title>
          </g>
        )
      })}
    </svg>
  )
}

function FormatSelect({ value, onChange }: { value: ValueFormat; onChange: (v: ValueFormat) => void }) {
  return (
    <select
      className="bg-background h-6 rounded border px-0.5 text-[11px]"
      value={value}
      aria-label="Value format"
      title="How the API value is written (number 1,310 · currency $1,310 · percent 12% · date June 4, 2026 · date_short 06/04/2026 · date_us 6/4/2026)"
      onClick={(e) => e.stopPropagation()}
      onChange={(e) => onChange(e.target.value as ValueFormat)}
    >
      {VALUE_FORMATS.map((f) => (
        <option key={f} value={f}>
          {f}
        </option>
      ))}
    </select>
  )
}

function PathInput({ value, list, placeholder, onChange }: { value: string; list: string; placeholder: string; onChange: (v: string) => void }) {
  return (
    <input
      value={value}
      list={list}
      placeholder={placeholder}
      spellCheck={false}
      onClick={(e) => e.stopPropagation()}
      onChange={(e) => onChange(e.target.value)}
      aria-label="Data path"
      className="bg-background h-6 min-w-0 flex-1 rounded border px-1 font-mono text-[11px]"
    />
  )
}

function PathValue({ data, path, rows }: { data: unknown; path: string; rows?: boolean }) {
  if (data === undefined || !path || path.includes('{')) return null
  const v = resolve(data, path)
  const text = preview(v)
  const bad = text === 'not in the data' || (rows ? !Array.isArray(v) : typeof v === 'object' && v !== null)
  return (
    <div className={cn('truncate text-[11px]', bad ? 'text-red-700' : 'text-muted-foreground')} title={text}>
      = {text}
      {bad && text !== 'not in the data' && (rows ? ' (needs an array of objects)' : ' (needs a single value)')}
    </div>
  )
}

function FieldsPanel({
  mapping,
  mock,
  byId,
  target,
  setTarget,
  update,
  addField,
  setPage,
}: {
  mapping: Mapping
  mock: unknown
  byId: Map<string, Element>
  target: Target | null
  setTarget: (t: Target | null) => void
  update: (fn: (m: Mapping) => Mapping) => void
  addField: (type: MappingField['type']) => void
  setPage: (p: number) => void
}) {
  const chips = (ids: string[], remove: (id: string) => void, empty = 'Click text on the page to add it.') => (
    <div className="flex flex-wrap gap-1">
      {ids.map((id) => {
        const e = byId.get(id)
        return (
          <span key={id} className={cn('inline-flex max-w-full items-center gap-1 rounded border px-1.5 py-0.5 text-[11px]', !e && 'border-red-300 bg-red-50 text-red-800')}>
            <button type="button" className="min-w-0 cursor-pointer truncate" title={`${id} (page ${e?.page ?? '?'})`} onClick={() => e && setPage(e.page)}>
              {e ? elText(e) || id : `${id} (missing)`}
            </button>
            <button type="button" aria-label={`Remove ${id}`} className="cursor-pointer opacity-60 hover:opacity-100" onClick={() => remove(id)}>
              <X className="size-3" />
            </button>
          </span>
        )
      })}
      {!ids.length && <span className="text-muted-foreground text-[11px]">{empty}</span>}
    </div>
  )
  const hasData = mock !== undefined

  return (
    <>
      <InfoNote>
        Pick the text that comes from your API. Each field becomes a content control tagged with its key in the Word template; a table-row field
        marks the row your backend repeats once per item. Labels and values in one PDF text span cannot be split: the whole span is mapped.
        {hasData
          ? ' Bind each field to a path in the mock data (e.g. property.address.street, or a pattern like "{a.city}, {a.state}") to preview it filled.'
          : ' Choose mock API data above to bind fields to it and preview the filled document.'}
      </InfoNote>
      <div className="flex gap-2">
        <Button size="xs" variant="outline" onClick={() => addField('text')}>
          <Plus /> Text field
        </Button>
        <Button size="xs" variant="outline" onClick={() => addField('table_row')}>
          <Rows3 /> Table row field
        </Button>
      </div>
      {mapping.fields.map((f, fi) => {
        const color = COLORS[fi % COLORS.length]
        const isActive = target?.field === fi
        const set = (fn: (g: MappingField) => void) =>
          update((m) => {
            fn(m.fields[fi])
            return m
          })
        const colList = `dl-cols-${fi}`
        const cols = f.type === 'table_row' && hasData ? itemPaths(mock, f.path) : []
        return (
          <div key={fi} className={cn('rounded-md border', isActive && 'ring-2 ring-sky-300')} onClick={() => setTarget({ field: fi, col: null })}>
            <div className="flex items-center gap-2 border-b px-2 py-1.5" style={{ borderLeft: `4px solid ${color}` }}>
              <Badge variant="outline" className="font-mono text-[10px]">
                {f.type === 'text' ? 'text' : 'table row'}
              </Badge>
              <input
                value={f.key}
                onChange={(e) => set((g) => (g.key = e.target.value.toLowerCase().replace(/[^a-z0-9_]/g, '_')))}
                aria-label="Field key"
                className="bg-background h-7 min-w-0 flex-1 rounded border px-1.5 font-mono text-xs"
              />
              <Button
                size="icon"
                variant="ghost"
                aria-label={`Delete field ${f.key}`}
                onClick={(ev) => {
                  ev.stopPropagation()
                  update((m) => {
                    m.fields.splice(fi, 1)
                    return m
                  })
                  setTarget(null)
                }}
              >
                <Trash2 />
              </Button>
            </div>
            <div className="space-y-1.5 p-2">
              <input
                value={f.label}
                placeholder="Label (optional, shown in Word)"
                onChange={(e) => set((g) => (g.label = e.target.value))}
                aria-label="Field label"
                className="bg-background h-7 w-full rounded border px-1.5 text-xs"
              />
              {f.type === 'text' ? (
                <>
                  <div className="flex items-center gap-1">
                    <span className="text-muted-foreground text-[11px]">data</span>
                    <PathInput value={f.path} list="dl-scalar-paths" placeholder="path in the API data" onChange={(v) => set((g) => (g.path = v))} />
                    <FormatSelect value={f.format} onChange={(v) => set((g) => (g.format = v))} />
                  </div>
                  <PathValue data={mock} path={f.path} />
                  {chips(f.element_ids, (id) => set((g) => (g.element_ids = g.element_ids.filter((x) => x !== id))))}
                </>
              ) : (
                <div className="space-y-1.5">
                  <div className="flex items-center gap-1">
                    <span className="text-muted-foreground text-[11px]">rows</span>
                    <PathInput value={f.path} list="dl-array-paths" placeholder="array in the API data" onChange={(v) => set((g) => (g.path = v))} />
                  </div>
                  <PathValue data={mock} path={f.path} rows />
                  <datalist id={colList}>
                    {cols.map((p) => (
                      <option key={p} value={p} />
                    ))}
                  </datalist>
                  <div className="text-muted-foreground text-[11px]">
                    Columns: click one cell of a sample row per column (with this field active, a click on unmapped text adds a column).
                  </div>
                  {f.columns.map((c, ci) => (
                    <div
                      key={ci}
                      className={cn('rounded border p-1.5', target?.field === fi && target.col === ci && 'border-sky-400 bg-sky-50/60')}
                      onClick={(ev) => {
                        ev.stopPropagation()
                        setTarget({ field: fi, col: ci })
                      }}
                    >
                      <div className="mb-1 flex items-center gap-1">
                        <span className="text-muted-foreground font-mono text-[11px]">{f.key}.</span>
                        <input
                          value={c.key}
                          onChange={(e) => set((g) => (g.columns[ci].key = e.target.value.toLowerCase().replace(/[^a-z0-9_]/g, '_')))}
                          aria-label="Column key"
                          className="bg-background h-6 min-w-0 flex-1 rounded border px-1 font-mono text-[11px]"
                        />
                        <Button
                          size="icon"
                          variant="ghost"
                          className="size-6"
                          aria-label={`Delete column ${c.key}`}
                          onClick={(ev) => {
                            ev.stopPropagation()
                            set((g) => g.columns.splice(ci, 1))
                            setTarget({ field: fi, col: null })
                          }}
                        >
                          <X />
                        </Button>
                      </div>
                      <div className="mb-1 flex items-center gap-1">
                        <span className="text-muted-foreground text-[11px]">item.</span>
                        <PathInput value={c.path} list={colList} placeholder="path in one item" onChange={(v) => set((g) => (g.columns[ci].path = v))} />
                        <FormatSelect value={c.format} onChange={(v) => set((g) => (g.columns[ci].format = v))} />
                      </div>
                      {chips(c.element_ids, (id) => set((g) => (g.columns[ci].element_ids = g.columns[ci].element_ids.filter((x) => x !== id))))}
                    </div>
                  ))}
                  <div
                    className={cn('rounded border border-dashed p-1.5', target?.field === fi && target.col === 'drop' && 'border-sky-400 bg-sky-50/60')}
                    onClick={(ev) => {
                      ev.stopPropagation()
                      setTarget({ field: fi, col: 'drop' })
                    }}
                  >
                    <div className="mb-1 text-[11px] font-medium">Other sample rows in the PDF ({f.drop_element_ids.length} text)</div>
                    <div className="text-muted-foreground mb-1 text-[11px]">
                      Select this box, then click the text of the PDF's other rows: filling with data removes those rows (the data's rows replace them).
                    </div>
                    {chips(f.drop_element_ids, (id) => set((g) => (g.drop_element_ids = g.drop_element_ids.filter((x) => x !== id))), 'None marked.')}
                  </div>
                </div>
              )}
            </div>
          </div>
        )
      })}
      {!mapping.fields.length && <div className="text-muted-foreground text-xs">No fields yet. Click any text on the page to create one, or use Suggest.</div>}
    </>
  )
}

function SuggestPanel({
  source,
  suggestions,
  own,
  busy,
  disabled,
  onFind,
  onAdd,
  setPage,
  byId,
}: {
  source: string | null
  suggestions: Suggestions | null
  own: Map<string, Target>
  busy: boolean
  disabled: boolean
  onFind: () => void
  onAdd: (text: TextSuggestion[], rows: RowSuggestion[]) => void
  setPage: (p: number) => void
  byId: Map<string, Element>
}) {
  if (!source) return <div className="text-muted-foreground text-xs">Choose mock API data above: suggestions match its values against the PDF's text.</div>
  const rows = (suggestions?.rows ?? []).filter((r) => ![...r.columns.flatMap((c) => c.element_ids), ...r.drop_element_ids].some((id) => own.has(id)))
  const text = (suggestions?.text ?? []).filter((t) => t.element_ids.some((id) => !own.has(id)))
  return (
    <>
      <InfoNote>
        Each value of <span className="font-mono">{source}</span> is written in every format (1310 as 1,310 or $1,310, dates in three styles) and
        matched against whole text spans of the PDF. Short values and bare small numbers are skipped, so check what you add and bind the rest by
        hand.
      </InfoNote>
      <div className="flex flex-wrap gap-2">
        <Button size="xs" onClick={onFind} disabled={disabled}>
          {busy ? <Loader2 className="animate-spin" /> : <Sparkles />} Find matches
        </Button>
        {suggestions && (rows.length > 0 || text.length > 0) && (
          <Button size="xs" variant="outline" onClick={() => onAdd(text, rows)}>
            <Plus /> Add all ({rows.length + text.length})
          </Button>
        )}
      </div>
      {suggestions && !rows.length && !text.length && <div className="text-muted-foreground text-xs">No (more) matches between this data and the PDF's text.</div>}
      {rows.length > 0 && (
        <div className="rounded-md border text-xs">
          <div className="bg-muted/50 px-2 py-1 text-[11px] font-semibold uppercase">Repeating rows</div>
          {rows.map((r) => (
            <div key={r.path} className="flex items-start gap-2 border-t px-2 py-1.5">
              <div className="min-w-0 flex-1">
                <button type="button" className="cursor-pointer font-mono" onClick={() => setPage(byId.get(r.columns[0]?.element_ids[0] ?? '')?.page ?? 1)}>
                  {r.path}[]
                </button>
                <div className="text-muted-foreground text-[11px]">{r.columns.map((c) => `${c.path} (${c.format})`).join(' · ')}</div>
                <div className="text-muted-foreground text-[11px]">
                  {r.items} item(s) in the data · {r.rows_in_pdf} row(s) in the PDF table ({r.drop_element_ids.length} text to remove)
                </div>
                {r.notes.map((n, i) => (
                  <div key={i} className="text-[11px] text-amber-700">
                    {n}
                  </div>
                ))}
              </div>
              <Button size="xs" variant="outline" onClick={() => onAdd([], [r])}>
                <Plus /> Add
              </Button>
            </div>
          ))}
        </div>
      )}
      {text.length > 0 && (
        <div className="rounded-md border text-xs">
          <div className="bg-muted/50 px-2 py-1 text-[11px] font-semibold uppercase">Text fields</div>
          {text.map((t) => (
            <div key={t.path} className="flex items-start gap-2 border-t px-2 py-1.5">
              <div className="min-w-0 flex-1">
                <button type="button" className="cursor-pointer font-mono" onClick={() => setPage(t.pages[0] ?? 1)}>
                  {t.path}
                </button>
                <div className="truncate" title={t.example}>
                  {t.example}
                </div>
                <div className="text-muted-foreground text-[11px]">
                  {t.format} · {t.element_ids.length} place(s) · p. {t.pages.join(', ')}
                  {t.alternatives.length > 0 && ` · same value at ${t.alternatives.join(', ')}`}
                </div>
              </div>
              <Button size="xs" variant="outline" onClick={() => onAdd([t], [])}>
                <Plus /> Add
              </Button>
            </div>
          ))}
        </div>
      )}
    </>
  )
}

function PreviewPanel({
  docId,
  source,
  hasFields,
  busy,
  fill,
  rendered,
  renderError,
  opened,
  onFill,
  onOpen,
}: {
  docId: string
  source: string | null
  hasFields: boolean
  busy: string | null
  fill: FillReport | null
  rendered: boolean
  renderError: string | null
  opened: string | null
  onFill: () => void
  onOpen: () => void
}) {
  const missing = fill?.fields.filter((f) => f.status === 'missing') ?? []
  const uncovered = fill?.fields.filter((f) => f.uncovered) ?? []
  return (
    <>
      <InfoNote>
        Fills the tagged template with the mock API data (what your backend does with the real response), then lets Microsoft Word lay it out. The
        filled document stays editable: download it or open a copy in Word.
      </InfoNote>
      <div className="flex flex-wrap gap-2">
        <Button size="xs" onClick={onFill} disabled={!!busy || !source || !hasFields}>
          {busy === 'fill' || busy === 'render' ? <Loader2 className="animate-spin" /> : <Eye />}{' '}
          {busy === 'fill' ? 'Filling…' : busy === 'render' ? 'Word is laying it out…' : 'Fill with mock data & preview'}
        </Button>
        {fill && (
          <>
            <Button size="xs" variant="outline" asChild>
              <a href={api.fillDownloadUrl(docId)} download>
                <Download /> Filled .docx
              </a>
            </Button>
            <Button size="xs" variant="outline" onClick={onOpen} disabled={!!busy}>
              {busy === 'open' ? <Loader2 className="animate-spin" /> : <ExternalLink />} Open in Word
            </Button>
          </>
        )}
      </div>
      {!source && <div className="text-muted-foreground text-xs">Choose mock API data above first.</div>}
      {opened && (
        <div className="rounded-md border border-emerald-300 bg-emerald-50 p-2 text-[11px] text-emerald-900">
          Opened a copy in Word on this computer: <span className="font-mono break-all">{opened}</span>. Edits there do not change the workbench's
          files.
        </div>
      )}
      {renderError && <div className="text-[11px] text-amber-700">No Word render to show: {renderError}</div>}
      {fill && (
        <>
          <div className="flex flex-wrap gap-1.5 text-[11px]">
            <Badge variant="outline">{fill.source ? `data: ${fill.source}` : 'data from the request'}</Badge>
            <Badge variant="ok">{fill.controls_filled} control(s) filled</Badge>
            <Badge variant="outline">{fill.rows_written} row(s) written</Badge>
            {fill.rows_removed > 0 && <Badge variant="outline">{fill.rows_removed} PDF sample row(s) removed</Badge>}
            {missing.length > 0 && <Badge variant="partial">{missing.length} not in the data</Badge>}
            {rendered && <Badge variant="ok">Word render shown on the left</Badge>}
          </div>
          <div className="rounded-md border text-xs">
            <div className="bg-muted/50 px-2 py-1 text-[11px] font-semibold uppercase">Fields</div>
            {fill.fields.map((f) => (
              <div key={f.tag} className="border-t px-2 py-1">
                <div className="flex items-center gap-2">
                  <span className="font-mono">{f.tag}</span>
                  <span className="text-muted-foreground min-w-0 truncate font-mono text-[11px]">← {f.path || '(no path)'}</span>
                  <Badge variant={f.status === 'missing' ? 'partial' : 'ok'} className="ml-auto">
                    {f.status === 'rows' ? `${f.rows} row(s)` : f.status === 'missing' ? 'PDF text kept' : 'filled'}
                  </Badge>
                </div>
                {f.value !== null && (
                  <div className="text-muted-foreground truncate text-[11px]" title={f.value}>
                    {f.value}
                  </div>
                )}
              </div>
            ))}
          </div>
          {uncovered.length > 0 && (
            <div className="rounded-md border border-amber-300 bg-amber-50 p-2 text-[11px] text-amber-900">
              <div className="mb-1 font-medium">Characters the PDF's embedded fonts do not have</div>
              The PDF embeds only the glyphs it used, so Word draws these characters in a fallback font:
              <ul className="mt-1 list-disc pl-4">
                {uncovered.map((f) => (
                  <li key={f.tag}>
                    <span className="font-mono">{f.tag}</span>: <span className="font-mono">{f.uncovered}</span>
                  </li>
                ))}
              </ul>
            </div>
          )}
          {fill.notes.length > 0 && (
            <ul className="list-disc space-y-1 pl-4 text-[11px]">
              {fill.notes.map((n, i) => (
                <li key={i}>{n}</li>
              ))}
            </ul>
          )}
          <div className="text-muted-foreground text-[11px]">
            Values longer than the PDF's push the following text down; cards and boxes drawn as shapes keep their size, so text can run past them.
          </div>
        </>
      )}
    </>
  )
}

function ApiPanel({
  api: a,
  docId,
  dirty,
  copied,
  onCopy,
  onWord,
}: {
  api: TemplateApi | null
  docId: string
  dirty: boolean
  copied: boolean
  onCopy: () => void
  onWord: () => void
}) {
  if (!a || !a.fields.length) return <div className="text-muted-foreground text-xs">Save a mapping with at least one field to see the API JSON.</div>
  return (
    <>
      <div className="flex flex-wrap items-center gap-2">
        {a.template_current && !dirty ? (
          <Badge variant="ok">template built with this mapping</Badge>
        ) : (
          <Badge variant="partial">{dirty ? 'unsaved changes' : 'template not rebuilt since the last save'}</Badge>
        )}
        <div className="ml-auto flex gap-1">
          <Button size="xs" variant="outline" asChild>
            <a href={api.templateApiDownloadUrl(docId)} download>
              <Download /> API JSON
            </a>
          </Button>
          {a.template_current && (
            <Button size="xs" variant="outline" asChild>
              <a href={api.docxDownloadUrl(docId)} download>
                <Download /> .docx template
              </a>
            </Button>
          )}
          <Button size="xs" variant="ghost" onClick={onWord}>
            <FileType /> Word Export
          </Button>
        </div>
      </div>
      <div className="rounded-md border text-xs">
        <div className="bg-muted/50 flex items-center px-2 py-1 text-[11px] font-semibold uppercase">
          Example payload
          <Button size="xs" variant="ghost" className="ml-auto h-6" onClick={onCopy}>
            <Copy /> {copied ? 'Copied' : 'Copy'}
          </Button>
        </div>
        <pre className="max-h-72 overflow-auto p-2 font-mono text-[11px] leading-relaxed">{JSON.stringify(a.example_payload, null, 2)}</pre>
      </div>
      <div className="rounded-md border text-xs">
        <div className="bg-muted/50 px-2 py-1 text-[11px] font-semibold uppercase">Fields and tags</div>
        {a.fields.map((f) => (
          <div key={f.key} className="border-t px-2 py-1">
            <div className="flex items-center gap-2">
              <span className="font-mono">{f.tag}</span>
              <Badge variant="outline" className="text-[10px]">
                {f.type === 'text' ? 'text' : 'table row'}
              </Badge>
              <span className="text-muted-foreground ml-auto text-[11px]">p. {f.pages.join(', ') || '?'}</span>
              {f.controls !== null && <Badge variant={f.controls > 0 ? 'ok' : 'unsupported'}>{f.controls} control(s)</Badge>}
            </div>
            {f.path && (
              <div className="text-muted-foreground pl-3 font-mono text-[11px]">
                ← {f.path}
                {f.format !== 'text' && ` | ${f.format}`}
              </div>
            )}
            {f.columns.map((c) => (
              <div key={c.key} className="text-muted-foreground pl-3 font-mono text-[11px]">
                {c.tag}
                {c.path && ` ← ${c.path}${c.format !== 'text' ? ` | ${c.format}` : ''}`}
              </div>
            ))}
            {f.missing_element_ids.length > 0 && (
              <div className="text-[11px] text-red-700">Not in this extraction: {f.missing_element_ids.join(', ')}</div>
            )}
          </div>
        ))}
      </div>
      <div className="rounded-md border text-xs">
        <div className="bg-muted/50 px-2 py-1 text-[11px] font-semibold uppercase">How your backend fills the template</div>
        <ul className="list-disc space-y-1 py-1.5 pr-2 pl-6">
          {a.fill_notes.map((n, i) => (
            <li key={i}>{n}</li>
          ))}
        </ul>
      </div>
      <details className="rounded-md border text-xs">
        <summary className="bg-muted/50 cursor-pointer px-2 py-1 text-[11px] font-semibold uppercase">JSON Schema</summary>
        <pre className="max-h-72 overflow-auto p-2 font-mono text-[11px]">{JSON.stringify(a.json_schema, null, 2)}</pre>
      </details>
    </>
  )
}
