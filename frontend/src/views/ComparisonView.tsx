import { useMemo, useState } from 'react'
import { Columns2, Flame, GitCompareArrows, Layers2, Loader2, Play, RefreshCw, ZoomIn, ZoomOut } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Slider } from '@/components/ui/slider'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { ScrollArea } from '@/components/ui/scroll-area'
import { Separator } from '@/components/ui/separator'
import { EmptyState, ErrorNote, InfoNote, Stat } from '@/components/common'
import { api } from '@/lib/api'
import { useStore } from '@/lib/store'
import type { PageComparison } from '@/lib/types'
import { cn } from '@/lib/utils'

type Mode = 'side' | 'overlay' | 'heatmap'

function ssimTone(v: number): 'good' | 'warn' | 'bad' {
  return v >= 0.98 ? 'good' : v >= 0.9 ? 'warn' : 'bad'
}

export function ComparisonView() {
  const { doc, docId, comparison, setComparison, refreshDoc, setView, report } = useStore()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [dpi, setDpi] = useState(110)
  const [threshold, setThreshold] = useState(32)
  const [page, setPage] = useState(1)
  const [mode, setMode] = useState<Mode>('side')
  const [opacity, setOpacity] = useState(50)
  const [zoom, setZoom] = useState(1)
  const [stamp, setStamp] = useState(() => Date.now())

  const pc = useMemo(() => comparison?.pages.find((p) => p.page === page) ?? comparison?.pages[0], [comparison, page])

  if (!doc || !docId) return <EmptyState icon={<GitCompareArrows />} title="No document" />
  if (!doc.status.reconstructed)
    return (
      <EmptyState icon={<GitCompareArrows />} title="Generate the regenerated PDF first">
        <Button size="sm" className="mt-2" onClick={() => setView('preview')}>
          Go to regenerated preview
        </Button>
      </EmptyState>
    )

  const run = async () => {
    setBusy(true)
    setError(null)
    try {
      const c = await api.compare(docId, dpi, threshold)
      setComparison(c)
      setStamp(Date.now())
      await refreshDoc()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  const controls = (
    <div className="flex flex-wrap items-center gap-2 text-xs">
      <label className="flex items-center gap-1">
        DPI
        <select className="bg-background h-8 rounded-md border px-1" value={dpi} onChange={(e) => setDpi(+e.target.value)} aria-label="Render DPI">
          {[72, 96, 110, 150, 200].map((d) => (
            <option key={d}>{d}</option>
          ))}
        </select>
      </label>
      <label className="flex items-center gap-1" title="A pixel counts as differing when its largest RGB channel difference exceeds this value (0-255).">
        Threshold
        <select className="bg-background h-8 rounded-md border px-1" value={threshold} onChange={(e) => setThreshold(+e.target.value)} aria-label="Pixel difference threshold">
          {[8, 16, 32, 64].map((d) => (
            <option key={d}>{d}</option>
          ))}
        </select>
      </label>
      <Button onClick={run} disabled={busy} size="sm">
        {busy ? <Loader2 className="animate-spin" /> : comparison ? <RefreshCw /> : <Play />}
        {comparison ? 'Re-run comparison' : 'Run comparison'}
      </Button>
    </div>
  )

  if (!comparison || !pc)
    return (
      <div className="flex h-full flex-col items-center justify-center gap-3 p-6">
        <EmptyState compact icon={<GitCompareArrows />} title="Not compared yet">
          Both PDFs are rendered with the same renderer at identical DPI; pixel difference, SSIM and dimension differences are measured per page.
        </EmptyState>
        {controls}
        {error && <ErrorNote>{error}</ErrorNote>}
      </div>
    )

  const src = (kind: 'original' | 'regenerated' | 'heatmap') => `${pc.images[kind]}?t=${stamp}`
  const w = pc.render_px[0] * zoom
  const s = comparison.summary

  return (
    <div className="grid h-full grid-rows-[auto_minmax(0,1fr)]">
      <div className="bg-card space-y-3 border-b p-3">
        <div className="flex flex-wrap items-center gap-3">
          <div className="mr-auto">
            <h1 className="text-base font-semibold">Visual comparison</h1>
            <p className="text-muted-foreground text-[11px]">
              {report ? `${report.engine} engine · ` : ''}{comparison.dpi} DPI · threshold {comparison.threshold}/255 · {comparison.ssim_method}
            </p>
          </div>
          {controls}
        </div>
        {error && <ErrorNote>{error}</ErrorNote>}
        <div className="grid grid-cols-2 gap-2 md:grid-cols-5">
          <Stat label="Mean SSIM" value={s.mean_ssim?.toFixed(4)} tone={ssimTone(s.mean_ssim)} hint={`min ${s.min_ssim?.toFixed(4)}`} />
          <Stat label="Differing pixels (mean)" value={`${s.mean_differing_pixels_pct?.toFixed(3)}%`} hint={`max ${s.max_differing_pixels_pct?.toFixed(3)}%`} />
          <Stat label="Mean abs. difference" value={s.mean_abs_diff?.toFixed(3)} hint="0-255 per channel" />
          <Stat
            label="Pages compared"
            value={`${comparison.pages.length}`}
            hint={`original ${comparison.page_count_original} · regenerated ${comparison.page_count_regenerated}`}
            tone={comparison.page_count_original === comparison.page_count_regenerated ? undefined : 'bad'}
          />
          <Stat label="Dimension mismatches" value={comparison.pages.filter((p) => !p.dimensions_match).length} tone={comparison.pages.every((p) => p.dimensions_match) ? 'good' : 'bad'} />
        </div>
        {comparison.notes.map((n, i) => (
          <ErrorNote key={i}>{n}</ErrorNote>
        ))}
      </div>

      <div className="grid min-h-0 grid-cols-[minmax(0,1fr)_330px] xl:grid-cols-[minmax(0,1fr)_400px]">
        <section className="flex min-h-0 flex-col" aria-label="Comparison viewer">
          <div className="bg-card flex flex-wrap items-center gap-2 border-b px-2 py-1.5">
            <Tabs value={mode} onValueChange={(v) => setMode(v as Mode)}>
              <TabsList>
                <TabsTrigger value="side">
                  <Columns2 /> Side-by-side
                </TabsTrigger>
                <TabsTrigger value="overlay">
                  <Layers2 /> Overlay
                </TabsTrigger>
                <TabsTrigger value="heatmap">
                  <Flame /> Difference heatmap
                </TabsTrigger>
              </TabsList>
            </Tabs>
            {mode === 'overlay' && (
              <div className="flex w-64 items-center gap-2 text-[11px]">
                <span>Original</span>
                <Slider value={[opacity]} onValueChange={(v) => setOpacity(v[0])} min={0} max={100} step={1} aria-label="Regenerated opacity" />
                <span>Regen. {opacity}%</span>
              </div>
            )}
            <Separator orientation="vertical" className="!h-5" />
            <Button size="icon" variant="ghost" aria-label="Zoom out" onClick={() => setZoom((z) => Math.max(0.2, +(z / 1.25).toFixed(3)))}>
              <ZoomOut />
            </Button>
            <span className="w-10 text-center font-mono text-xs">{Math.round(zoom * 100)}%</span>
            <Button size="icon" variant="ghost" aria-label="Zoom in" onClick={() => setZoom((z) => Math.min(4, +(z * 1.25).toFixed(3)))}>
              <ZoomIn />
            </Button>
            <span className="text-muted-foreground ml-auto font-mono text-[11px]">
              page {pc.page} · {pc.render_px[0]}×{pc.render_px[1]} px
            </span>
          </div>
          <div className="bg-muted/60 min-h-0 flex-1 overflow-auto p-4">
            {mode === 'side' && (
              <div className="flex w-fit gap-4">
                {(['original', 'regenerated'] as const).map((k) => (
                  <figure key={k} className="space-y-1">
                    <figcaption className="text-muted-foreground text-[11px] font-medium uppercase">{k}</figcaption>
                    <img src={src(k)} alt={`${k} page ${pc.page}`} style={{ width: w }} className="bg-white shadow-sm ring-1 ring-black/10" />
                  </figure>
                ))}
              </div>
            )}
            {mode === 'overlay' && (
              <div className="relative mx-auto w-fit bg-white shadow-sm ring-1 ring-black/10">
                <img src={src('original')} alt={`original page ${pc.page}`} style={{ width: w }} className="block" />
                <img
                  src={src('regenerated')}
                  alt={`regenerated page ${pc.page}`}
                  style={{ width: w, opacity: opacity / 100 }}
                  className="absolute inset-0 block"
                />
              </div>
            )}
            {mode === 'heatmap' && (
              <div className="mx-auto w-fit space-y-2">
                <img src={src('heatmap')} alt={`difference heatmap page ${pc.page}`} style={{ width: w }} className="bg-white shadow-sm ring-1 ring-black/10" />
                <div className="text-muted-foreground flex items-center gap-2 text-[11px]">
                  <span>none</span>
                  <span className="h-2 w-40 rounded" style={{ background: 'linear-gradient(90deg,#000004,#57106e,#bc3754,#f98e09,#fcffa4)' }} />
                  <span>large difference (×3 amplified, pixels with diff ≤ 4 shown faded)</span>
                </div>
              </div>
            )}
          </div>
        </section>

        <aside className="bg-card min-h-0 border-l" aria-label="Per-page metrics">
          <ScrollArea className="h-full">
            <div className="space-y-3 p-3">
              <PageMetrics pc={pc} />
              <div>
                <div className="mb-1 text-[11px] font-semibold uppercase">All pages</div>
                <table className="w-full text-[11px]">
                  <thead className="text-muted-foreground">
                    <tr className="text-left">
                      <th className="py-1 font-medium">Page</th>
                      <th className="py-1 text-right font-medium">SSIM</th>
                      <th className="py-1 text-right font-medium">Diff px %</th>
                      <th className="py-1 text-right font-medium">MAD</th>
                      <th className="py-1 text-right font-medium">Dims</th>
                    </tr>
                  </thead>
                  <tbody className="font-mono">
                    {comparison.pages.map((p) => (
                      <tr
                        key={p.page}
                        onClick={() => setPage(p.page)}
                        className={cn('cursor-pointer border-t', p.page === pc.page ? 'bg-sky-50' : 'hover:bg-accent')}
                      >
                        <td className="py-1">
                          <button type="button" className="cursor-pointer" onClick={() => setPage(p.page)}>
                            {p.page}
                          </button>
                        </td>
                        <td className={cn('py-1 text-right', { good: 'text-emerald-700', warn: 'text-amber-700', bad: 'text-red-700' }[ssimTone(p.ssim)])}>
                          {p.ssim.toFixed(4)}
                        </td>
                        <td className="py-1 text-right">{p.differing_pixels_pct.toFixed(3)}</td>
                        <td className="py-1 text-right">{p.mean_abs_diff.toFixed(2)}</td>
                        <td className={cn('py-1 text-right', !p.dimensions_match && 'text-red-700')}>{p.dimensions_match ? '=' : '≠'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <InfoNote>
                Metrics are measured, not estimated: both PDFs are rasterised by PyMuPDF at the same DPI, then compared with NumPy/OpenCV. SSIM 1.0 only
                when renders are pixel-identical.
              </InfoNote>
            </div>
          </ScrollArea>
        </aside>
      </div>
    </div>
  )
}

function PageMetrics({ pc }: { pc: PageComparison }) {
  const rows: [string, string, boolean?][] = [
    ['SSIM', pc.ssim.toFixed(5)],
    ['Differing pixels', `${pc.differing_pixels.toLocaleString()} (${pc.differing_pixels_pct.toFixed(4)}%)`],
    ['Mean abs. diff', `${pc.mean_abs_diff.toFixed(4)} (${pc.mean_abs_diff_pct.toFixed(3)}%)`],
    ['Max abs. diff', String(pc.max_abs_diff)],
    ['Original size', `${pc.original_size_pt[0]} × ${pc.original_size_pt[1]} pt`],
    ['Regenerated size', `${pc.regenerated_size_pt[0]} × ${pc.regenerated_size_pt[1]} pt`],
    ['Dimension diff', `${pc.dimension_diff_pt[0]} × ${pc.dimension_diff_pt[1]} pt`, pc.dimension_diff_pt.some((d) => d !== 0)],
    ['Rotation', `${pc.rotation_original}° / ${pc.rotation_regenerated}°`, pc.rotation_original !== pc.rotation_regenerated],
    ['Render size', `${pc.render_px.join('×')} / ${pc.regenerated_render_px.join('×')} px`, !pc.dimensions_match],
  ]
  return (
    <div className="rounded-md border">
      <div className="bg-muted/50 px-2 py-1 text-[11px] font-semibold uppercase">Page {pc.page}</div>
      {rows.map(([k, v, bad]) => (
        <div key={k} className="flex justify-between gap-2 border-t px-2 py-1 text-[11px]">
          <span className="text-muted-foreground">{k}</span>
          <span className={cn('font-mono', bad && 'text-red-700')}>{v}</span>
        </div>
      ))}
    </div>
  )
}
