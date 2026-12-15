import type { ComparisonResult, DocumentInfo, DocxReport, Element, Engine, Extraction, ExtractionSummary, ReconstructionReport } from './types'

export class ApiError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

async function req<T>(url: string, init?: RequestInit): Promise<T> {
  const r = await fetch(url, init)
  if (!r.ok) {
    let msg = `${r.status} ${r.statusText}`
    try {
      const j = await r.json()
      if (j?.detail) msg = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail)
    } catch {
      /* not json */
    }
    throw new ApiError(r.status, msg)
  }
  return (await r.json()) as T
}

const base = '/api/pdf'

export const api = {
  list: () => req<DocumentInfo[]>(base),
  get: (id: string) => req<DocumentInfo>(`${base}/${id}`),
  remove: (id: string) => req<{ deleted: string }>(`${base}/${id}`, { method: 'DELETE' }),
  upload: (file: File) => {
    const fd = new FormData()
    fd.append('file', file)
    return req<DocumentInfo>(`${base}/upload`, { method: 'POST', body: fd })
  },
  extract: (id: string) => req<ExtractionSummary>(`${base}/${id}/extract`, { method: 'POST' }),
  extraction: (id: string) => req<Extraction>(`${base}/${id}/extraction`),
  pageElements: (id: string, page: number) => req<Element[]>(`${base}/${id}/pages/${page}/elements`),
  reconstruct: (id: string, engine: Engine = 'raw') =>
    req<ReconstructionReport>(`${base}/${id}/reconstruct?engine=${engine}`, { method: 'POST' }),
  reconstruction: (id: string) => req<ReconstructionReport>(`${base}/${id}/reconstruction`),
  compare: (id: string, dpi = 110, threshold = 32) =>
    req<ComparisonResult>(`${base}/${id}/compare?dpi=${dpi}&threshold=${threshold}`, { method: 'POST' }),
  comparison: (id: string) => req<ComparisonResult>(`${base}/${id}/comparison`),
  docx: (id: string) => req<DocxReport>(`${base}/${id}/docx`, { method: 'POST' }),
  docxReport: (id: string) => req<DocxReport>(`${base}/${id}/docx/report`),
  docxCompare: (id: string, dpi = 110, threshold = 32) =>
    req<ComparisonResult>(`${base}/${id}/docx/compare?dpi=${dpi}&threshold=${threshold}`, { method: 'POST' }),
  docxComparison: (id: string) => req<ComparisonResult>(`${base}/${id}/docx/comparison`),
  docxDownloadUrl: (id: string) => `${base}/${id}/docx/download`,
  docxRenderedUrl: (id: string, bust?: string | number) => `${base}/${id}/docx/rendered${bust ? `?v=${bust}` : ''}`,
  originalUrl: (id: string) => `${base}/${id}/original`,
  previewUrl: (id: string, bust?: string | number) => `${base}/${id}/preview${bust ? `?v=${bust}` : ''}`,
  downloadUrl: (id: string) => `${base}/${id}/preview?download=true`,
  extractionUrl: (id: string) => `${base}/${id}/extraction`,
  assetUrl: (id: string, asset: string) => `${base}/${id}/assets/${asset}`,
  rawUrl: (id: string, file: string) => `${base}/${id}/raw/${file.replace(/^raw\//, '')}`,
}
