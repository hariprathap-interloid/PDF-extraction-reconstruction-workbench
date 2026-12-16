import { useEffect, useState } from 'react'
import { Bot, Braces, Download, FileType, Flame, Loader2, RefreshCw, Ruler, ScanEye } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { ScrollArea } from '@/components/ui/scroll-area'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { EmptyState, ErrorNote, InfoNote, LimitationList, Stat } from '@/components/common'
import { PdfViewer } from '@/components/PdfViewer'
import { api } from '@/lib/api'
import { useStore } from '@/lib/store'
import type { ComparisonResult, DocxReport } from '@/lib/types'
import { formatBytes } from '@/lib/utils'

type Tab = 'render' | 'heatmap'

function ssimTone(v: number | undefined): 'good' | 'warn' | 'bad' | undefined {
  if (v === undefined) return undefined
  return v >= 0.98 ? 'good' : v >= 0.9 ? 'warn' : 'bad'
}

export function WordView() {
  const { doc, docId, refreshDoc, setView } = useStore()
  const [loadedReport, setReport] = useState<DocxReport | null>(null)
  const [loadedCmp, setCmp] = useState<ComparisonResult | null>(null)
  const [busy, setBusy] = useState<'build' | 'measure' | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [tab, setTab] = useState<Tab>('render')
  const [page, setPage] = useState(1)
  const [stamp, setStamp] = useState(() => Date.now())

  const hasDocx = !!doc?.status.docx
  const hasCmp = !!doc?.status.docx_compared
  const report = hasDocx ? loadedReport : null
  const cmp = hasCmp ? loadedCmp : null

  useEffect(() => {
    if (!docId || !hasDocx) return
    api.docxReport(docId).then(setReport, () => setReport(null))
  }, [docId, hasDocx])

  useEffect(() => {
    if (!docId || !hasCmp) return
    api.docxComparison(docId).then(setCmp, () => setCmp(null))
  }, [docId, hasCmp])

  if (!doc || !docId) return <EmptyState icon={<FileType />} title="No document" />
  if (!doc.status.extracted)
    return (
      <EmptyState icon={<FileType />} title="Extract the document first">
        <Button size="sm" className="mt-2" onClick={() => setView('extraction')}>
          Go to extraction
        </Button>
      </EmptyState>
    )

  const build = async (engine?: 'rules' | 'ai') => {
    setBusy('build')
    setError(null)
    try {
      setReport(await api.docx(docId, engine))
      setCmp(null)
      await refreshDoc()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(null)
    }
  }

  const measure = async () => {
    setBusy('measure')
    setError(null)
    try {
      setCmp(await api.docxCompare(docId))
      setStamp(Date.now())
      await refreshDoc()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(null)
    }
  }

  if (!hasDocx)
    return (
      <div className="flex h-full flex-col items-center justify-center gap-3 p-6">
        <EmptyState compact icon={<FileType />} title="No Word document yet">
          Builds an editable <span className="font-mono">.docx</span> from the extraction only: flowing paragraphs with exact spacing, indents and tab
          stops, and the extracted fonts embedded. The original PDF is not used.
        </EmptyState>
        <div className="flex gap-2">
          <Button onClick={() => build('rules')} disabled={!!busy}>
            {busy === 'build' ? <Loader2 className="animate-spin" /> : <FileType />} Generate Word document
          </Button>
          <Button variant="outline" onClick={() => setView('ai')} title="Let a local model find the page layout first">
            <Bot /> Use AI Conversion
          </Button>
        </div>
        {error && <ErrorNote>{error}</ErrorNote>}
      </div>
    )

  const s = cmp?.summary
  const pc = cmp?.pages.find((p) => p.page === page) ?? cmp?.pages[0]
  const notWritten = report ? Object.entries(report.skipped) : []

  return (
    <div className="grid h-full grid-cols-[minmax(0,1fr)_340px] xl:grid-cols-[minmax(0,1fr)_400px]">
      <section className="flex min-h-0 flex-col" aria-label="Word render">
        {cmp ? (
          <>
            <div className="bg-card flex flex-wrap items-center gap-2 border-b px-2 py-1.5">
              <Tabs value={tab} onValueChange={(v) => setTab(v as Tab)}>
                <TabsList>
                  <TabsTrigger value="render">
                    <ScanEye /> Word render
                  </TabsTrigger>
                  <TabsTrigger value="heatmap">
                    <Flame /> Difference heatmap
                  </TabsTrigger>
                </TabsList>
              </Tabs>
              {tab === 'heatmap' && (
                <label className="ml-auto flex items-center gap-1 text-xs">
                  Page
                  <select className="bg-background h-8 rounded-md border px-1" value={page} onChange={(e) => setPage(+e.target.value)} aria-label="Page">
                    {cmp.pages.map((p) => (
                      <option key={p.page} value={p.page}>
                        {p.page} · SSIM {p.ssim.toFixed(3)}
                      </option>
                    ))}
                  </select>
                </label>
              )}
            </div>
            <div className="min-h-0 flex-1">
              {tab === 'render' ? (
                <PdfViewer title="Word render (.docx exported to PDF by Microsoft Word)" url={api.docxRenderedUrl(docId, stamp)} />
              ) : (
                pc && (
                  <ScrollArea className="h-full">
                    <div className="flex justify-center p-4">
                      <img src={`${pc.images.heatmap}?t=${stamp}`} alt={`Difference heatmap, page ${pc.page}`} className="max-w-full border shadow-sm" />
                    </div>
                  </ScrollArea>
                )
              )}
            </div>
          </>
        ) : (
          <div className="flex h-full flex-col items-center justify-center gap-3 p-6">
            <EmptyState compact icon={<Ruler />} title="Not measured yet">
              Microsoft Word lays out the <span className="font-mono">.docx</span> and exports it to PDF; that render is compared with the original
              (SSIM, pixel difference) and every text span's position is checked.
            </EmptyState>
            <Button onClick={measure} disabled={!!busy}>
              {busy === 'measure' ? <Loader2 className="animate-spin" /> : <Ruler />} Measure with Word
            </Button>
          </div>
        )}
      </section>

      <aside className="bg-card min-h-0 border-l" aria-label="Word export report">
        <ScrollArea className="h-full">
          <div className="space-y-3 p-3">
            <div className="flex flex-wrap items-center gap-2">
              <div className="mr-auto text-sm font-semibold">Word export</div>
              <Button size="xs" variant="outline" onClick={() => build()} disabled={!!busy} title="Rebuild with the same engine">
                {busy === 'build' ? <Loader2 className="animate-spin" /> : <RefreshCw />} Rebuild
              </Button>
              <Button size="xs" variant="outline" onClick={measure} disabled={!!busy}>
                {busy === 'measure' ? <Loader2 className="animate-spin" /> : <Ruler />} Measure
              </Button>
              <Button size="xs" variant="outline" onClick={() => setView('mapping')} title="Map text to API fields (content controls)">
                <Braces /> Mapping
              </Button>
              <Button size="xs" asChild>
                <a href={api.docxDownloadUrl(docId)} download>
                  <Download /> .docx
                </a>
              </Button>
            </div>
            {error && <ErrorNote>{error}</ErrorNote>}

            {s && cmp && (
              <div className="grid grid-cols-2 gap-2">
                <Stat label="Mean SSIM" value={s.mean_ssim?.toFixed(4)} tone={ssimTone(s.mean_ssim)} hint="whole page: substituted fonts and left-out content lower it" />
                <Stat
                  label="Word pages"
                  value={`${s.word_pages ?? cmp.page_count_regenerated} / ${cmp.page_count_original}`}
                  hint={`Word / PDF · ${s.sections_overflowing ?? 0} section(s) overflow`}
                  tone={(s.extra_word_pages ?? 0) === 0 ? 'good' : 'bad'}
                />
                <Stat
                  label="Text within 1 pt"
                  value={s.text_within_1pt_pct !== undefined ? `${s.text_within_1pt_pct}%` : '–'}
                  hint={`${s.text_spans_found} of ${s.text_spans_checked} spans found`}
                  tone={s.text_within_1pt_pct >= 95 ? 'good' : s.text_within_1pt_pct >= 70 ? 'warn' : 'bad'}
                />
                <Stat
                  label="Text offset (max)"
                  value={s.text_dx_max_pt !== undefined ? `${s.text_dx_max_pt} / ${s.text_dy_max_pt}` : '–'}
                  hint="x / y in points"
                />
              </div>
            )}

            {report ? (
              <>
                <div className="flex flex-wrap items-center gap-2 rounded-md border px-2 py-1.5 text-xs">
                  <span className="text-muted-foreground">Structure by</span>
                  {report.engine === 'ai' ? (
                    <Badge variant="calculated" title={report.ai_models.join(', ')}>
                      <Bot /> AI engine · page(s) {report.ai_pages.join(', ') || 'none'}
                    </Badge>
                  ) : (
                    <Badge variant="outline">Rule engine</Badge>
                  )}
                  <span className="ml-auto flex gap-1">
                    {report.engine === 'ai' ? (
                      <Button size="xs" variant="ghost" onClick={() => build('rules')} disabled={!!busy}>
                        Use rules
                      </Button>
                    ) : (
                      <Button size="xs" variant="ghost" onClick={() => build('ai')} disabled={!!busy} title="Pages with AI layout regions are laid out from them">
                        Use AI structure
                      </Button>
                    )}
                    <Button size="xs" variant="ghost" onClick={() => setView('ai')}>
                      <Bot /> Review
                    </Button>
                  </span>
                </div>
                <div className="grid grid-cols-2 gap-2">
                  <Stat label="Sections (pages)" value={report.page_count} />
                  <Stat label="Paragraphs" value={report.counts.paragraphs ?? 0} hint={`${report.counts['lines-merged'] ?? 0} lines merged`} />
                  <Stat label="Tab stops" value={report.counts.tabs ?? 0} />
                  <Stat label="File size" value={formatBytes(report.size_bytes)} hint={`${report.duration_ms} ms`} />
                </div>
                {report.mapping_updated_at && (
                  <InfoNote>
                    Tagged template: {report.counts['template-fields'] ?? 0} API field(s) written as {report.counts['template-controls'] ?? 0} content
                    control(s) (mapping saved {report.mapping_updated_at}). The API JSON is in{' '}
                    <button type="button" className="cursor-pointer underline" onClick={() => setView('mapping')}>
                      Template Mapping
                    </button>
                    .
                  </InfoNote>
                )}
                <div className="rounded-md border text-xs">
                  <div className="bg-muted/50 px-2 py-1 text-[11px] font-semibold uppercase">Fonts</div>
                  {report.fonts.map((f) => (
                    <div key={f.font_id} className="border-t px-2 py-1">
                      <div className="flex items-center justify-between gap-2">
                        <span className="truncate font-mono text-[11px]" title={f.pdf_name}>
                          {f.pdf_name}
                        </span>
                        <Badge variant={f.strategy === 'embedded' ? 'ok' : 'partial'}>{f.strategy}</Badge>
                      </div>
                      <div className="text-muted-foreground text-[11px]">
                        → {f.family}
                        {f.bold ? ' Bold' : ''}
                        {f.italic ? ' Italic' : ''}
                        {f.strategy === 'embedded' ? ` · ${f.cmap_entries} chars mapped` : ''}
                      </div>
                      {f.notes.map((n, i) => (
                        <div key={i} className="text-muted-foreground text-[11px]">
                          {n}
                        </div>
                      ))}
                    </div>
                  ))}
                </div>
                {notWritten.length > 0 && (
                  <div className="rounded-md border text-xs">
                    <div className="bg-muted/50 px-2 py-1 text-[11px] font-semibold uppercase">Not written yet</div>
                    {notWritten.map(([k, v]) => (
                      <div key={k} className="flex justify-between border-t px-2 py-1 font-mono">
                        <span>{k}</span>
                        <span className="text-amber-700">{v}</span>
                      </div>
                    ))}
                  </div>
                )}
                <InfoNote>
                  Layout is inferred from geometry: spans on a baseline form a line, wide gaps become tab stops, and lines join into one paragraph
                  only where the PDF broke them for width, so Word re-wraps them the same way. Built from the extraction only.
                </InfoNote>
                <div>
                  <div className="mb-1 text-[11px] font-semibold uppercase">Limitations</div>
                  <LimitationList items={report.limitations} />
                </div>
                {cmp && cmp.notes.length > 0 && (
                  <div className="space-y-1">
                    {cmp.notes.map((n, i) => (
                      <InfoNote key={i}>{n}</InfoNote>
                    ))}
                  </div>
                )}
                <div className="rounded-md border text-xs">
                  <div className="bg-muted/50 px-2 py-1 text-[11px] font-semibold uppercase">Inputs read by the engine</div>
                  <div className="max-h-40 overflow-auto px-2 py-1 font-mono text-[10px]">
                    {report.inputs_used.map((u) => (
                      <div key={u}>{u}</div>
                    ))}
                  </div>
                </div>
              </>
            ) : (
              <Loader2 className="text-muted-foreground size-4 animate-spin" />
            )}
          </div>
        </ScrollArea>
      </aside>
    </div>
  )
}
