import { useEffect, useState } from 'react'
import { ArrowRight, Download, FileJson, Layers, Loader2, Play, RefreshCw } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { ScrollArea } from '@/components/ui/scroll-area'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { EmptyState, ErrorNote, InfoNote, LimitationList, SourceBadge, Stat } from '@/components/common'
import { api } from '@/lib/api'
import { forgetPdf } from '@/lib/pdf'
import { useStore } from '@/lib/store'
import type { Extraction } from '@/lib/types'
import { formatBytes } from '@/lib/utils'

const TYPES = ['text', 'path', 'image', 'clip', 'group', 'shading'] as const

export function ExtractionView() {
  const { doc, docId, loadExtraction, refreshDoc, setView, bump } = useStore()
  const [ex, setEx] = useState<Extraction | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (doc?.status.extracted) loadExtraction().then(setEx)
    else setEx(null)
  }, [doc?.status.extracted, loadExtraction])

  if (!doc || !docId) return <EmptyState icon={<Layers />} title="No document" />

  const run = async () => {
    setBusy(true)
    setError(null)
    try {
      await api.extract(docId)
      forgetPdf(`/api/pdf/${docId}/preview`)
      bump()
      await refreshDoc()
      setEx(await loadExtraction(true))
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <ScrollArea className="h-full">
      <div className="mx-auto flex max-w-7xl flex-col gap-4 p-5">
        <div className="flex flex-wrap items-center gap-3">
          <div className="mr-auto">
            <h1 className="text-lg font-semibold">PDF extraction</h1>
            <p className="text-muted-foreground text-xs">
              PyMuPDF (text trace, drawings, images, fonts) · pikepdf (content streams, resources) · FontTools (font programs)
            </p>
          </div>
          {ex && (
            <Button variant="outline" asChild>
              <a href={api.extractionUrl(docId)} download={`${doc.file_name}.extraction.json`}>
                <FileJson /> Download JSON
              </a>
            </Button>
          )}
          <Button onClick={run} disabled={busy || !doc.supported}>
            {busy ? <Loader2 className="animate-spin" /> : ex ? <RefreshCw /> : <Play />}
            {ex ? 'Re-run extraction' : 'Run extraction'}
          </Button>
        </div>
        {!doc.supported && <ErrorNote>This PDF looks scanned / image-only and is not supported by this prototype.</ErrorNote>}
        {error && <ErrorNote>{error}</ErrorNote>}
        {!ex && !busy && (
          <Card>
            <EmptyState icon={<Layers />} title="Not extracted yet">
              Extraction writes <span className="font-mono">extraction.json</span> plus independent font and image assets. The reconstruction engine reads only
              those files.
            </EmptyState>
          </Card>
        )}
        {ex && <ExtractionDetails ex={ex} docId={docId} onNext={() => setView('inspector')} />}
      </div>
    </ScrollArea>
  )
}

function ExtractionDetails({ ex, docId, onNext }: { ex: Extraction; docId: string; onNext: () => void }) {
  const counts = ex.stats.element_counts
  const props = ex.elements.flatMap((e) => Object.values(e.properties))
  const bySource = { extracted: 0, calculated: 0, inferred: 0 }
  props.forEach((p) => bySource[p.source]++)
  const nonOk = ex.elements.filter((e) => e.extraction.status !== 'ok').length

  return (
    <>
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4 lg:grid-cols-8">
        {TYPES.map((t) => (
          <Stat key={t} label={t} value={counts[t] ?? 0} />
        ))}
        <Stat label="fonts" value={ex.fonts.length} />
        <Stat label="images" value={ex.images.length} />
      </div>
      <div className="grid gap-2 sm:grid-cols-4">
        <Stat label="Properties (extracted)" value={bySource.extracted} hint="read directly from the PDF" />
        <Stat label="Properties (calculated)" value={bySource.calculated} hint="derived arithmetically" />
        <Stat label="Properties (inferred)" value={bySource.inferred} hint="heuristic" />
        <Stat label="Elements not OK" value={nonOk} tone={nonOk ? 'warn' : 'good'} hint={`${ex.stats.duration_ms} ms total`} />
      </div>
      {ex.stats.raw_store && (
        <InfoNote>
          Raw store for the raw engine: <b>{ex.stats.raw_store.objects}</b> PDF objects ({ex.stats.raw_store.stream_objects} streams, kept in their original
          encoding) and <b>{formatBytes(ex.stats.raw_store.content_bytes)}</b> of decoded page content, in{' '}
          <span className="font-mono">raw/store/</span>.
        </InfoNote>
      )}

      <Tabs defaultValue="pages">
        <div className="flex items-center gap-2">
          <TabsList>
            <TabsTrigger value="pages">Pages</TabsTrigger>
            <TabsTrigger value="fonts">Fonts ({ex.fonts.length})</TabsTrigger>
            <TabsTrigger value="images">Images ({ex.images.length})</TabsTrigger>
            <TabsTrigger value="resources">Resources & streams</TabsTrigger>
            <TabsTrigger value="limits">Limitations ({ex.limitations.length})</TabsTrigger>
          </TabsList>
          <Button size="sm" className="ml-auto" onClick={onNext}>
            Open inspector <ArrowRight />
          </Button>
        </div>

        <TabsContent value="pages">
          <Card>
            <CardContent className="overflow-x-auto pt-4">
              <table className="w-full text-xs">
                <thead className="text-muted-foreground">
                  <tr className="text-left">
                    <th className="py-1 pr-3 font-medium">Page</th>
                    <th className="py-1 pr-3 font-medium">Size (pt)</th>
                    <th className="py-1 pr-3 font-medium">Rot.</th>
                    <th className="py-1 pr-3 font-medium">MediaBox (PDF space)</th>
                    <th className="py-1 pr-3 font-medium">CropBox</th>
                    <th className="py-1 pr-3 font-medium">Page→PDF matrix</th>
                    <th className="py-1 pr-3 font-medium">Background</th>
                    {TYPES.map((t) => (
                      <th key={t} className="py-1 pr-3 text-right font-medium">
                        {t}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody className="font-mono">
                  {ex.pages.map((p) => {
                    const bg = p.background.value as { kind: string; color?: string }
                    return (
                      <tr key={p.number} className="border-t align-top">
                        <td className="py-1 pr-3">{p.number}</td>
                        <td className="py-1 pr-3">
                          {p.width.toFixed(1)}×{p.height.toFixed(1)}
                        </td>
                        <td className="py-1 pr-3">{p.rotation}°</td>
                        <td className="py-1 pr-3">[{(p.pdf_boxes.mediabox ?? p.mediabox).map((v) => +v.toFixed(1)).join(' ')}]</td>
                        <td className="py-1 pr-3">[{(p.pdf_boxes.cropbox ?? p.cropbox).map((v) => +v.toFixed(1)).join(' ')}]</td>
                        <td className="py-1 pr-3">[{p.to_pdf_matrix.map((v) => +v.toFixed(2)).join(' ')}]</td>
                        <td className="py-1 pr-3">
                          <span className="inline-flex items-center gap-1">
                            {bg.color && <span className="inline-block size-3 rounded-sm ring-1 ring-black/20" style={{ background: bg.color }} />}
                            {bg.kind}
                            <SourceBadge source={p.background.source} />
                          </span>
                        </td>
                        {TYPES.map((t) => (
                          <td key={t} className="py-1 pr-3 text-right">
                            {p.element_counts[t] ?? 0}
                          </td>
                        ))}
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </CardContent>
          </Card>
        </TabsContent>

        <TabsContent value="fonts">
          <Card>
            <CardContent className="overflow-x-auto pt-4">
              <InfoNote className="mb-3">
                Strategy says how reconstruction re-uses the font program: <b>cid-truetype / cid-cff / simple-cff / simple-type1</b> re-embed the extracted
                program and address glyphs by id; <b>reference</b> keeps a non-embedded font name; <b>substitute</b> falls back to a standard-14 font.
              </InfoNote>
              <table className="w-full text-xs">
                <thead className="text-muted-foreground">
                  <tr className="text-left">
                    <th className="py-1 pr-3 font-medium">xref</th>
                    <th className="py-1 pr-3 font-medium">BaseFont</th>
                    <th className="py-1 pr-3 font-medium">Subtype</th>
                    <th className="py-1 pr-3 font-medium">Encoding</th>
                    <th className="py-1 pr-3 font-medium">Program</th>
                    <th className="py-1 pr-3 font-medium">Glyphs</th>
                    <th className="py-1 pr-3 font-medium">Strategy</th>
                    <th className="py-1 pr-3 font-medium">Asset</th>
                  </tr>
                </thead>
                <tbody>
                  {ex.fonts.map((f) => (
                    <tr key={f.id} className="border-t align-top">
                      <td className="py-1 pr-3 font-mono">{f.xref}</td>
                      <td className="py-1 pr-3">
                        <div className="font-medium">{f.base_name}</div>
                        {f.subset && <div className="text-muted-foreground font-mono text-[10px]">{f.name}</div>}
                        {f.notes.map((n, i) => (
                          <div key={i} className="text-[10px] text-amber-700">
                            {n}
                          </div>
                        ))}
                      </td>
                      <td className="py-1 pr-3 font-mono">
                        {f.subtype}
                        {f.properties.descendant_subtype ? ` / ${String(f.properties.descendant_subtype.value)}` : ''}
                      </td>
                      <td className="py-1 pr-3 font-mono">{f.encoding || '—'}</td>
                      <td className="py-1 pr-3 font-mono">{f.embedded ? `${f.file_ext} · ${formatBytes(Number(f.properties.program_bytes?.value ?? 0))}` : 'not embedded'}</td>
                      <td className="py-1 pr-3 font-mono">{String(f.properties.program_num_glyphs?.value ?? '—')}</td>
                      <td className="py-1 pr-3">
                        <Badge variant={f.strategy === 'substitute' ? 'unsupported' : f.strategy === 'reference' ? 'partial' : 'ok'}>{f.strategy}</Badge>
                      </td>
                      <td className="py-1 pr-3">
                        {f.asset ? (
                          <a className="inline-flex items-center gap-1 text-sky-700 hover:underline" href={api.assetUrl(docId, f.asset)} download>
                            <Download className="size-3" /> {f.asset.split('/').pop()}
                          </a>
                        ) : (
                          '—'
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </CardContent>
          </Card>
        </TabsContent>

        <TabsContent value="images">
          {ex.images.length === 0 ? (
            <Card>
              <EmptyState icon={<Layers />} title="No images" />
            </Card>
          ) : (
            <div className="grid grid-cols-2 gap-3 md:grid-cols-4 xl:grid-cols-6">
              {ex.images.map((im) => (
                <Card key={im.id} className="overflow-hidden">
                  <div className="checker grid aspect-square place-items-center border-b p-2">
                    <img src={api.assetUrl(docId, im.asset)} alt={im.id} className="max-h-full max-w-full object-contain" loading="lazy" />
                  </div>
                  <div className="space-y-0.5 p-2 font-mono text-[10px]">
                    <div className="truncate font-medium">{im.id}</div>
                    <div>
                      {im.width}×{im.height}px · {im.colorspace} · {im.bpc}bpc
                    </div>
                    <div className="text-muted-foreground truncate">{String(im.properties.storage?.value ?? im.ext)}</div>
                    {im.mask_asset && (
                      <a className="text-sky-700 hover:underline" href={api.assetUrl(docId, im.mask_asset)} target="_blank" rel="noreferrer">
                        soft mask
                      </a>
                    )}
                  </div>
                </Card>
              ))}
            </div>
          )}
        </TabsContent>

        <TabsContent value="resources">
          <div className="grid gap-3 lg:grid-cols-2">
            {(ex.stats.raw_pages ?? []).map((rp) => (
              <Card key={rp.page}>
                <CardHeader>
                  <CardTitle>Page {rp.page} — content stream</CardTitle>
                  <CardDescription>
                    {formatBytes(rp.content_bytes)} decoded ·{' '}
                    <a className="text-sky-700 hover:underline" href={api.rawUrl(docId, rp.content_file)} target="_blank" rel="noreferrer">
                      view stream
                    </a>{' '}
                    ·{' '}
                    <a className="text-sky-700 hover:underline" href={api.rawUrl(docId, rp.resources_file)} target="_blank" rel="noreferrer">
                      resource dict
                    </a>
                  </CardDescription>
                </CardHeader>
                <CardContent className="space-y-2 text-xs">
                  <div className="flex flex-wrap gap-1">
                    {Object.entries(rp.operator_histogram)
                      .slice(0, 40)
                      .map(([op, n]) => (
                        <span key={op} className="bg-muted rounded px-1.5 py-0.5 font-mono text-[10px]">
                          {op} <span className="text-muted-foreground">{n}</span>
                        </span>
                      ))}
                  </div>
                  {Object.entries(rp.resource_refs).map(([cat, refs]) => (
                    <div key={cat}>
                      <div className="text-muted-foreground font-medium">{cat}</div>
                      <div className="font-mono text-[10px] break-all">{refs.slice(0, 30).join(' · ')}</div>
                    </div>
                  ))}
                </CardContent>
              </Card>
            ))}
            <Card>
              <CardHeader>
                <CardTitle>Graphics states ({ex.graphics_states.length})</CardTitle>
              </CardHeader>
              <CardContent className="max-h-80 overflow-auto font-mono text-[10px]">
                {ex.graphics_states.map((g, i) => (
                  <div key={i} className="border-t py-1 break-all">
                    p{String(g.page)} {String(g.name)} → {JSON.stringify(g.entries).slice(0, 220)}
                  </div>
                ))}
              </CardContent>
            </Card>
            <Card>
              <CardHeader>
                <CardTitle>Colour spaces ({ex.color_spaces.length})</CardTitle>
              </CardHeader>
              <CardContent className="max-h-80 overflow-auto font-mono text-[10px]">
                {ex.color_spaces.length === 0 && <div className="text-muted-foreground">Only device colour spaces used.</div>}
                {ex.color_spaces.map((c, i) => (
                  <div key={i} className="border-t py-1">
                    {JSON.stringify(c)}
                  </div>
                ))}
              </CardContent>
            </Card>
          </div>
        </TabsContent>

        <TabsContent value="limits">
          <Card>
            <CardContent className="pt-3">
              <LimitationList items={ex.limitations} />
            </CardContent>
          </Card>
        </TabsContent>
      </Tabs>
    </>
  )
}
