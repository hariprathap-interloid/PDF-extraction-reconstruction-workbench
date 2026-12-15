import { useState } from 'react'
import { ArrowRight, Download, Hammer, Loader2, RefreshCw, ScanEye } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { ScrollArea } from '@/components/ui/scroll-area'
import { EmptyState, ErrorNote, InfoNote, LimitationList, Stat } from '@/components/common'
import { PdfViewer } from '@/components/PdfViewer'
import { api } from '@/lib/api'
import { useStore } from '@/lib/store'
import { formatBytes } from '@/lib/utils'

export function PreviewView() {
  const { doc, docId, report, setReport, refreshDoc, setView, version, bump } = useStore()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  if (!doc || !docId) return <EmptyState icon={<ScanEye />} title="No document" />

  const run = async () => {
    setBusy(true)
    setError(null)
    try {
      const r = await api.reconstruct(docId)
      setReport(r)
      bump()
      await refreshDoc()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  if (!doc.status.extracted)
    return (
      <EmptyState icon={<ScanEye />} title="Extract the document first">
        <Button size="sm" className="mt-2" onClick={() => setView('extraction')}>
          Go to extraction
        </Button>
      </EmptyState>
    )

  if (!doc.status.reconstructed)
    return (
      <div className="flex h-full flex-col items-center justify-center gap-3 p-6">
        <EmptyState icon={<Hammer />} title="No regenerated PDF yet">
          The reconstruction engine reads <span className="font-mono">extraction.json</span> and the extracted assets only, and writes a new PDF with
          pikepdf. The original file is not passed to it.
        </EmptyState>
        <Button onClick={run} disabled={busy}>
          {busy ? <Loader2 className="animate-spin" /> : <Hammer />} Generate PDF
        </Button>
        {error && <ErrorNote>{error}</ErrorNote>}
      </div>
    )

  return (
    <div className="grid h-full grid-cols-[minmax(0,1fr)_340px] xl:grid-cols-[minmax(0,1fr)_400px]">
      <PdfViewer
        title="Regenerated PDF"
        url={api.previewUrl(docId, version)}
        toolbar={
          <>
            <Button size="sm" variant="outline" onClick={run} disabled={busy}>
              {busy ? <Loader2 className="animate-spin" /> : <RefreshCw />} Regenerate
            </Button>
            <Button size="sm" asChild>
              <a href={api.downloadUrl(docId)} download>
                <Download /> Download
              </a>
            </Button>
          </>
        }
      />
      <aside className="bg-card min-h-0 border-l" aria-label="Reconstruction report">
        <ScrollArea className="h-full">
          <div className="space-y-3 p-3">
            <div className="flex items-center justify-between">
              <div className="text-sm font-semibold">Reconstruction report</div>
              <Button size="xs" variant="outline" onClick={() => setView('comparison')}>
                Compare <ArrowRight />
              </Button>
            </div>
            {error && <ErrorNote>{error}</ErrorNote>}
            {report ? (
              <>
                <div className="grid grid-cols-2 gap-2">
                  <Stat label="Pages" value={report.page_count} />
                  <Stat label="Output size" value={formatBytes(report.size_bytes)} />
                  <Stat label="Build time" value={`${report.duration_ms} ms`} />
                  <Stat
                    label="Skipped"
                    value={Object.values(report.elements_skipped).reduce((a, b) => a + b, 0)}
                    tone={Object.values(report.elements_skipped).some(Boolean) ? 'warn' : 'good'}
                  />
                </div>
                <div className="rounded-md border text-xs">
                  <div className="bg-muted/50 px-2 py-1 text-[11px] font-semibold uppercase">Elements written / skipped</div>
                  {[...new Set([...Object.keys(report.elements_written), ...Object.keys(report.elements_skipped)])].map((k) => (
                    <div key={k} className="flex justify-between border-t px-2 py-1 font-mono">
                      <span>{k}</span>
                      <span>
                        {report.elements_written[k] ?? 0}
                        {report.elements_skipped[k] ? <span className="text-amber-700"> / {report.elements_skipped[k]} skipped</span> : null}
                      </span>
                    </div>
                  ))}
                </div>
                <div className="rounded-md border text-xs">
                  <div className="bg-muted/50 px-2 py-1 text-[11px] font-semibold uppercase">Font strategies</div>
                  {Object.entries(report.font_strategies).map(([k, v]) => (
                    <div key={k} className="flex items-center justify-between gap-2 border-t px-2 py-1">
                      <span className="truncate font-mono text-[11px]" title={k}>
                        {k}
                      </span>
                      <Badge variant={v.startsWith('substitute') ? 'unsupported' : v === 'reference' ? 'partial' : 'ok'}>{v}</Badge>
                    </div>
                  ))}
                </div>
                <div className="rounded-md border text-xs">
                  <div className="bg-muted/50 px-2 py-1 text-[11px] font-semibold uppercase">Inputs read by the engine</div>
                  <div className="max-h-40 overflow-auto px-2 py-1 font-mono text-[10px]">
                    {report.inputs_used.map((u) => (
                      <div key={u}>{u}</div>
                    ))}
                  </div>
                </div>
                <InfoNote>
                  Text is written glyph-by-glyph with the extracted font programs and glyph ids; paths, clips and images are written as native PDF
                  operators. No page raster of the original is used.
                </InfoNote>
                <div>
                  <div className="mb-1 text-[11px] font-semibold uppercase">Limitations</div>
                  <LimitationList items={report.limitations} />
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
