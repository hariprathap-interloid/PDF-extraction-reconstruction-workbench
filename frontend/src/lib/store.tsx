import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from 'react'
import { api } from './api'
import type { ComparisonResult, DocumentInfo, Extraction, ReconstructionReport } from './types'

export type View = 'upload' | 'extraction' | 'inspector' | 'preview' | 'comparison' | 'word' | 'ai' | 'mapping'
export const VIEWS: View[] = ['upload', 'extraction', 'inspector', 'preview', 'comparison', 'word', 'ai', 'mapping']

function readHash(): { view: View; doc: string | null } {
  const h = window.location.hash.replace(/^#\/?/, '')
  const [v, q] = h.split('?')
  const params = new URLSearchParams(q ?? '')
  const view = (VIEWS as string[]).includes(v) ? (v as View) : 'upload'
  return { view, doc: params.get('doc') }
}

interface Ctx {
  view: View
  setView: (v: View) => void
  docId: string | null
  setDocId: (id: string | null) => void
  doc: DocumentInfo | null
  refreshDoc: () => Promise<void>
  extraction: Extraction | null
  loadExtraction: (force?: boolean) => Promise<Extraction | null>
  report: ReconstructionReport | null
  setReport: (r: ReconstructionReport | null) => void
  comparison: ComparisonResult | null
  setComparison: (c: ComparisonResult | null) => void
  version: number
  bump: () => void
  /** text elements the Inspector sent to the mapping step (added to the selection there) */
  pendingMap: { ids: string[]; page: number } | null
  setPendingMap: (p: { ids: string[]; page: number } | null) => void
}

const StoreCtx = createContext<Ctx | null>(null)

export function StoreProvider({ children }: { children: ReactNode }) {
  const init = readHash()
  const [view, setViewState] = useState<View>(init.view)
  const [docId, setDocIdState] = useState<string | null>(init.doc)
  const [doc, setDoc] = useState<DocumentInfo | null>(null)
  const [extraction, setExtraction] = useState<Extraction | null>(null)
  const [report, setReport] = useState<ReconstructionReport | null>(null)
  const [comparison, setComparison] = useState<ComparisonResult | null>(null)
  const [version, setVersion] = useState(() => Date.now())
  const [pendingMap, setPendingMap] = useState<{ ids: string[]; page: number } | null>(null)

  useEffect(() => {
    const next = `#/${view}${docId ? `?doc=${docId}` : ''}`
    if (window.location.hash !== next) window.history.replaceState(null, '', next)
  }, [view, docId])

  useEffect(() => {
    const onHash = () => {
      const h = readHash()
      setViewState(h.view)
      setDocIdState(h.doc)
    }
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [])

  const refreshDoc = useCallback(async () => {
    if (!docId) {
      setDoc(null)
      return
    }
    try {
      const d = await api.get(docId)
      setDoc(d)
      if (d.status.reconstructed) api.reconstruction(docId).then(setReport, () => setReport(null))
      else setReport(null)
      if (d.status.compared) api.comparison(docId).then(setComparison, () => setComparison(null))
      else setComparison(null)
    } catch {
      setDoc(null)
      setDocIdState(null)
    }
  }, [docId])

  useEffect(() => {
    setExtraction(null)
    setReport(null)
    setComparison(null)
    refreshDoc()
  }, [docId, refreshDoc])

  const loadExtraction = useCallback(
    async (force = false) => {
      if (!docId) return null
      if (extraction && extraction.document_id === docId && !force) return extraction
      try {
        const e = await api.extraction(docId)
        setExtraction(e)
        return e
      } catch {
        setExtraction(null)
        return null
      }
    },
    [docId, extraction],
  )

  const value = useMemo<Ctx>(
    () => ({
      view,
      setView: setViewState,
      docId,
      setDocId: setDocIdState,
      doc,
      refreshDoc,
      extraction,
      loadExtraction,
      report,
      setReport,
      comparison,
      setComparison,
      version,
      bump: () => setVersion(Date.now()),
      pendingMap,
      setPendingMap,
    }),
    [view, docId, doc, refreshDoc, extraction, loadExtraction, report, comparison, version, pendingMap],
  )
  return <StoreCtx.Provider value={value}>{children}</StoreCtx.Provider>
}

export function useStore() {
  const c = useContext(StoreCtx)
  if (!c) throw new Error('StoreProvider missing')
  return c
}
