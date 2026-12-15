import type { ReactNode } from 'react'
import { AlertTriangle, Info } from 'lucide-react'
import { Badge } from '@/components/ui/badge'
import type { Limitation, Source } from '@/lib/types'
import { cn } from '@/lib/utils'

export function SourceBadge({ source }: { source: Source }) {
  const label = { extracted: 'EXT', calculated: 'CALC', inferred: 'INF' }[source]
  return (
    <Badge variant={source} className="px-1 py-0 font-mono text-[10px]" title={source}>
      {label}
    </Badge>
  )
}

export function Stat({ label, value, hint, tone }: { label: string; value: ReactNode; hint?: string; tone?: 'good' | 'warn' | 'bad' }) {
  return (
    <div className="bg-card rounded-lg border px-3 py-2.5">
      <div className="text-muted-foreground text-[11px] font-medium tracking-wide uppercase">{label}</div>
      <div
        className={cn(
          'mt-0.5 font-mono text-lg font-semibold tabular-nums',
          tone === 'good' && 'text-emerald-700',
          tone === 'warn' && 'text-amber-700',
          tone === 'bad' && 'text-red-700',
        )}
      >
        {value}
      </div>
      {hint && <div className="text-muted-foreground mt-0.5 text-[11px]">{hint}</div>}
    </div>
  )
}

export function ErrorNote({ children }: { children: ReactNode }) {
  return (
    <div role="alert" className="flex items-start gap-2 rounded-md border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-800">
      <AlertTriangle className="mt-0.5 size-3.5 shrink-0" />
      <div>{children}</div>
    </div>
  )
}

export function InfoNote({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <div className={cn('flex items-start gap-2 rounded-md border bg-sky-50/60 border-sky-200 px-3 py-2 text-xs text-sky-900', className)}>
      <Info className="mt-0.5 size-3.5 shrink-0" />
      <div>{children}</div>
    </div>
  )
}

export function LimitationList({ items, max = 200 }: { items: Limitation[]; max?: number }) {
  if (!items.length) return <div className="text-muted-foreground text-xs">No limitations reported.</div>
  return (
    <ul className="divide-y text-xs">
      {items.slice(0, max).map((l, i) => (
        <li key={i} className="flex gap-2 py-1.5">
          <Badge variant="outline" className="h-fit font-mono text-[10px]">
            {l.category}
          </Badge>
          <span className="text-muted-foreground shrink-0 font-mono text-[11px]">{l.scope}</span>
          <span className="min-w-0">{l.message}</span>
        </li>
      ))}
      {items.length > max && <li className="text-muted-foreground py-1.5">… {items.length - max} more</li>}
    </ul>
  )
}

export function EmptyState({ icon, title, children, compact }: { icon: ReactNode; title: string; children?: ReactNode; compact?: boolean }) {
  return (
    <div className={cn('flex flex-col items-center justify-center gap-3 p-8 text-center', compact ? 'pb-2' : 'h-full min-h-64')}>
      <div className="text-muted-foreground bg-muted grid size-12 place-items-center rounded-full">{icon}</div>
      <div className="font-medium">{title}</div>
      {children && <div className="text-muted-foreground max-w-md text-xs">{children}</div>}
    </div>
  )
}

export function Swatch({ hex }: { hex?: string | null }) {
  if (!hex) return null
  return <span className="inline-block size-3 rounded-sm align-middle ring-1 ring-black/20" style={{ background: hex }} />
}
