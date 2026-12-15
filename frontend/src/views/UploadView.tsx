import { useCallback, useEffect, useRef, useState } from 'react'
import { ArrowRight, FileUp, Loader2, Trash2, Upload } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { ScrollArea } from '@/components/ui/scroll-area'
import { ErrorNote, Stat } from '@/components/common'
import { api } from '@/lib/api'
import { useStore } from '@/lib/store'
import type { DocumentInfo } from '@/lib/types'
import { cn, formatBytes } from '@/lib/utils'

export function UploadView() {
  const { doc, docId, setDocId, setView } = useStore()
  const [drag, setDrag] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [recent, setRecent] = useState<DocumentInfo[]>([])
  const input = useRef<HTMLInputElement>(null)

  const refreshList = useCallback(() => {
    api.list().then(setRecent, () => setRecent([]))
  }, [])
  useEffect(refreshList, [refreshList, docId])

  const onFile = async (f: File | undefined) => {
    if (!f) return
    setError(null)
    if (!/\.pdf$/i.test(f.name) && f.type !== 'application/pdf') {
      setError('Please choose a PDF file (.pdf).')
      return
    }
    setBusy(true)
    try {
      const info = await api.upload(f)
      setDocId(info.document_id)
      refreshList()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <ScrollArea className="h-full">
      <div className="mx-auto grid max-w-6xl gap-4 p-5 lg:grid-cols-[1fr_340px]">
        <div className="flex min-w-0 flex-col gap-4">
          <div>
            <h1 className="text-lg font-semibold">Upload a digital PDF</h1>
            <p className="text-muted-foreground text-xs">
              Digitally generated PDFs only. Scanned / image-only documents are detected and flagged as unsupported (no OCR).
            </p>
          </div>
          <div
            role="button"
            tabIndex={0}
            aria-label="Drop a PDF here or press Enter to choose a file"
            onKeyDown={(e) => (e.key === 'Enter' || e.key === ' ') && input.current?.click()}
            onClick={() => input.current?.click()}
            onDragOver={(e) => {
              e.preventDefault()
              setDrag(true)
            }}
            onDragLeave={() => setDrag(false)}
            onDrop={(e) => {
              e.preventDefault()
              setDrag(false)
              onFile(e.dataTransfer.files?.[0])
            }}
            className={cn(
              'bg-card flex cursor-pointer flex-col items-center justify-center gap-2 rounded-lg border-2 border-dashed px-6 py-10 transition-colors',
              'focus-visible:ring-ring/50 outline-none focus-visible:ring-[3px]',
              drag ? 'border-sky-400 bg-sky-50' : 'hover:bg-accent/40',
            )}
          >
            {busy ? <Loader2 className="text-muted-foreground size-7 animate-spin" /> : <FileUp className="text-muted-foreground size-7" />}
            <div className="text-sm font-medium">{busy ? 'Uploading and inspecting…' : 'Drop a PDF here, or click to browse'}</div>
            <div className="text-muted-foreground text-xs">Validated server-side (header, page tree, encryption, text layer). Max 100 MB.</div>
            <input ref={input} type="file" accept="application/pdf,.pdf" className="hidden" onChange={(e) => onFile(e.target.files?.[0])} />
          </div>
          {error && <ErrorNote>{error}</ErrorNote>}

          {doc && (
            <Card>
              <CardHeader className="flex-row items-start justify-between gap-3">
                <div className="min-w-0">
                  <CardTitle className="truncate">{doc.file_name}</CardTitle>
                  <CardDescription className="font-mono">{doc.document_id}</CardDescription>
                </div>
                {doc.supported ? <Badge variant="ok">Supported</Badge> : <Badge variant="unsupported">Unsupported (scanned)</Badge>}
              </CardHeader>
              <CardContent className="flex flex-col gap-3">
                <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
                  <Stat label="File size" value={formatBytes(doc.size_bytes)} />
                  <Stat label="Pages" value={doc.page_count} />
                  <Stat label="PDF version" value={doc.pdf_version?.replace('PDF ', '') ?? '—'} />
                  <Stat label="Encrypted" value={doc.encrypted ? 'yes' : 'no'} />
                </div>
                {doc.warnings.map((w, i) => (
                  <ErrorNote key={i}>{w}</ErrorNote>
                ))}
                <div className="overflow-hidden rounded-md border">
                  <table className="w-full text-xs">
                    <thead className="bg-muted text-muted-foreground">
                      <tr className="text-left">
                        <th className="px-2 py-1.5 font-medium">Page</th>
                        <th className="px-2 py-1.5 font-medium">Width × height (pt)</th>
                        <th className="px-2 py-1.5 font-medium">mm</th>
                        <th className="px-2 py-1.5 font-medium">Rotation</th>
                        <th className="px-2 py-1.5 font-medium">Text layer</th>
                        <th className="px-2 py-1.5 font-medium">Image-only</th>
                      </tr>
                    </thead>
                    <tbody className="font-mono">
                      {doc.pages.map((p) => (
                        <tr key={p.number} className="border-t">
                          <td className="px-2 py-1">{p.number}</td>
                          <td className="px-2 py-1">
                            {p.width.toFixed(2)} × {p.height.toFixed(2)}
                          </td>
                          <td className="px-2 py-1">
                            {((p.width / 72) * 25.4).toFixed(1)} × {((p.height / 72) * 25.4).toFixed(1)}
                          </td>
                          <td className="px-2 py-1">{p.rotation}°</td>
                          <td className="px-2 py-1">{p.has_text ? 'yes' : 'no'}</td>
                          <td className={cn('px-2 py-1', p.image_only && 'text-red-700')}>{p.image_only ? 'yes' : 'no'}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                <div className="flex justify-end">
                  <Button disabled={!doc.supported} onClick={() => setView('extraction')}>
                    Continue to extraction <ArrowRight />
                  </Button>
                </div>
              </CardContent>
            </Card>
          )}
        </div>

        <Card className="h-fit">
          <CardHeader>
            <CardTitle>Recent documents</CardTitle>
            <CardDescription>Stored locally in backend/data</CardDescription>
          </CardHeader>
          <CardContent className="flex flex-col gap-1">
            {recent.length === 0 && <div className="text-muted-foreground text-xs">Nothing uploaded yet.</div>}
            {recent.map((r) => (
              <div
                key={r.document_id}
                className={cn('group flex items-center gap-2 rounded-md px-2 py-1.5 text-xs', r.document_id === docId ? 'bg-accent' : 'hover:bg-accent/50')}
              >
                <button type="button" className="min-w-0 flex-1 cursor-pointer text-left" onClick={() => setDocId(r.document_id)}>
                  <div className="truncate font-medium">{r.file_name}</div>
                  <div className="text-muted-foreground">
                    {r.page_count} pp · {formatBytes(r.size_bytes)} ·{' '}
                    {r.status.compared ? 'compared' : r.status.reconstructed ? 'reconstructed' : r.status.extracted ? 'extracted' : 'uploaded'}
                  </div>
                </button>
                <Button
                  size="icon"
                  variant="ghost"
                  className="size-7 opacity-0 group-hover:opacity-100 focus-visible:opacity-100"
                  aria-label={`Delete ${r.file_name}`}
                  onClick={async () => {
                    await api.remove(r.document_id)
                    if (r.document_id === docId) setDocId(null)
                    refreshList()
                  }}
                >
                  <Trash2 className="size-3.5" />
                </Button>
              </div>
            ))}
            {!doc && recent.length > 0 && (
              <div className="text-muted-foreground mt-2 flex items-center gap-1 text-[11px]">
                <Upload className="size-3" /> Select a document to continue.
              </div>
            )}
          </CardContent>
        </Card>
      </div>
    </ScrollArea>
  )
}
