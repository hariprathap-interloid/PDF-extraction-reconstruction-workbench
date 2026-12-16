import { Braces, Check, FileSearch, FileType, FileUp, GitCompareArrows, Layers, ScanEye, FileText, Bot } from 'lucide-react'
import { useStore, type View } from '@/lib/store'
import { cn, formatBytes } from '@/lib/utils'
import { UploadView } from '@/views/UploadView'
import { ExtractionView } from '@/views/ExtractionView'
import { InspectorView } from '@/views/InspectorView'
import { PreviewView } from '@/views/PreviewView'
import { ComparisonView } from '@/views/ComparisonView'
import { WordView } from '@/views/WordView'
import { MappingView } from '@/views/MappingView'
import { AIView } from '@/views/AIView'

const NAV: { view: View; label: string; icon: typeof FileUp; done: (s: Record<string, boolean | undefined>) => boolean }[] = [
  { view: 'upload', label: 'Upload', icon: FileUp, done: (s) => !!s.uploaded },
  { view: 'extraction', label: 'Extraction', icon: Layers, done: (s) => !!s.extracted },
  { view: 'inspector', label: 'Inspector', icon: FileSearch, done: (s) => !!s.extracted },
  { view: 'preview', label: 'Regenerated Preview', icon: ScanEye, done: (s) => !!s.reconstructed },
  { view: 'comparison', label: 'Comparison', icon: GitCompareArrows, done: (s) => !!s.compared },
  { view: 'word', label: 'Word Export', icon: FileType, done: (s) => !!s.docx },
  { view: 'ai', label: 'AI Conversion', icon: Bot, done: () => false },
  { view: 'mapping', label: 'Template Mapping', icon: Braces, done: () => false },
]

export default function App() {
  const { view, setView, doc } = useStore()
  const status = doc?.status ?? {}
  return (
    <div className="flex h-full flex-col">
      <header className="bg-card flex h-12 shrink-0 items-center gap-3 border-b px-4">
        <div className="bg-primary text-primary-foreground grid size-7 place-items-center rounded-md">
          <FileText className="size-4" />
        </div>
        <div className="leading-tight">
          <div className="text-sm font-semibold">PDF Extraction &amp; Reconstruction Workbench</div>
          <div className="text-muted-foreground text-[11px]">extract → raw store / JSON → rebuild → measure</div>
        </div>
        <div className="ml-auto flex min-w-0 items-center gap-2 text-xs">
          {doc ? (
            <>
              <span className="truncate font-medium" title={doc.file_name}>
                {doc.file_name}
              </span>
              <span className="text-muted-foreground shrink-0">
                {doc.page_count} pp · {formatBytes(doc.size_bytes)}
              </span>
              <span className="text-muted-foreground hidden font-mono text-[10px] lg:inline">{doc.document_id.slice(0, 8)}</span>
            </>
          ) : (
            <span className="text-muted-foreground">No document loaded</span>
          )}
        </div>
      </header>
      <div className="flex min-h-0 flex-1">
        <nav aria-label="Workflow" className="bg-sidebar flex w-14 shrink-0 flex-col gap-1 border-r p-2 md:w-52">
          {NAV.map((n, i) => {
            const active = view === n.view
            const done = n.done(status)
            const disabled = n.view !== 'upload' && !doc
            return (
              <button
                key={n.view}
                type="button"
                disabled={disabled}
                onClick={() => setView(n.view)}
                aria-current={active ? 'page' : undefined}
                className={cn(
                  'group flex items-center gap-2.5 rounded-md px-2 py-2 text-left text-sm transition-colors cursor-pointer',
                  'focus-visible:ring-ring/50 outline-none focus-visible:ring-[3px] disabled:cursor-not-allowed disabled:opacity-40',
                  active ? 'bg-accent text-foreground font-medium' : 'text-muted-foreground hover:bg-accent/60 hover:text-foreground',
                )}
                title={n.label}
              >
                <span
                  className={cn(
                    'grid size-6 shrink-0 place-items-center rounded-full border text-[11px] font-semibold',
                    done ? 'border-emerald-300 bg-emerald-50 text-emerald-700' : active ? 'border-foreground/30 bg-card' : 'bg-card',
                  )}
                >
                  {done ? <Check className="size-3.5" /> : i + 1}
                </span>
                <span className="hidden truncate md:inline">{n.label}</span>
                <n.icon className="ml-auto hidden size-3.5 opacity-60 md:block" />
              </button>
            )
          })}
          <div className="text-muted-foreground mt-auto hidden px-2 text-[10px] leading-relaxed md:block">
            Regenerated PDFs and the Word export are built from the extraction only. The original is used only as the comparison reference.
          </div>
        </nav>
        <main className="min-w-0 flex-1 overflow-hidden">
          {view === 'upload' && <UploadView />}
          {view === 'extraction' && <ExtractionView />}
          {view === 'inspector' && <InspectorView />}
          {view === 'preview' && <PreviewView />}
          {view === 'comparison' && <ComparisonView />}
          {view === 'word' && <WordView />}
          {view === 'ai' && <AIView />}
          {view === 'mapping' && <MappingView />}
        </main>
      </div>
    </div>
  )
}
