import type { AiJob, AiModels, AiPageReview, AiRegion, AiState, ComparisonResult, DocumentInfo, DocxEngine, DocxReport, Element, Engine, Extraction, ExtractionSummary, FillRender, FillReport, Mapping, MockSource, ReconstructionReport, Suggestions, TemplateApi } from './types'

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
  docx: (id: string, engine?: DocxEngine) => req<DocxReport>(`${base}/${id}/docx${engine ? `?engine=${engine}` : ''}`, { method: 'POST' }),
  aiModels: () => req<AiModels>('/api/ai/models'),
  aiState: (id: string) => req<AiState>(`${base}/${id}/ai`),
  aiAnalyze: (id: string, model: string, pages: number[], force = false) =>
    req<AiJob>(`${base}/${id}/ai/analyze`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ model, pages, force }) }),
  aiCancel: (id: string) => req<{ cancelled: boolean }>(`${base}/${id}/ai/cancel`, { method: 'POST' }),
  aiPage: (id: string, page: number) => req<AiPageReview>(`${base}/${id}/ai/pages/${page}`),
  aiSaveRegions: (id: string, page: number, regions: AiRegion[]) =>
    req<AiPageReview>(`${base}/${id}/ai/pages/${page}/regions`, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ regions }) }),
  aiResetRegions: (id: string, page: number) => req<AiPageReview>(`${base}/${id}/ai/pages/${page}/regions`, { method: 'DELETE' }),
  aiPageImageUrl: (id: string, page: number, bust?: string | number) => `${base}/${id}/ai/pages/${page}/image.png${bust ? `?v=${bust}` : ''}`,
  docxReport: (id: string) => req<DocxReport>(`${base}/${id}/docx/report`),
  docxCompare: (id: string, dpi = 110, threshold = 32) =>
    req<ComparisonResult>(`${base}/${id}/docx/compare?dpi=${dpi}&threshold=${threshold}`, { method: 'POST' }),
  docxComparison: (id: string) => req<ComparisonResult>(`${base}/${id}/docx/comparison`),
  docxDownloadUrl: (id: string) => `${base}/${id}/docx/download`,
  mapping: (id: string) => req<Mapping>(`${base}/${id}/mapping`),
  saveMapping: (id: string, m: Mapping) =>
    req<Mapping>(`${base}/${id}/mapping`, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(m) }),
  templateApi: (id: string) => req<TemplateApi>(`${base}/${id}/mapping/api-json`),
  templateApiDownloadUrl: (id: string) => `${base}/${id}/mapping/api-json?download=true`,
  mockSources: () => req<{ sources: MockSource[]; dir: string }>('/api/mock/sources'),
  mockData: (source: string) => req<unknown>(`/api/mock/data?source=${encodeURIComponent(source)}`),
  suggest: (id: string, source: string) => req<Suggestions>(`${base}/${id}/mapping/suggest?source=${encodeURIComponent(source)}`),
  fill: (id: string, source: string) =>
    req<FillReport>(`${base}/${id}/docx/fill?source=${encodeURIComponent(source)}`, { method: 'POST' }),
  fillReport: (id: string) => req<FillReport>(`${base}/${id}/docx/fill/report`),
  fillRender: (id: string) => req<FillRender>(`${base}/${id}/docx/fill/render`, { method: 'POST' }),
  fillRenderedUrl: (id: string, bust?: string | number) => `${base}/${id}/docx/fill/rendered${bust ? `?v=${bust}` : ''}`,
  fillDownloadUrl: (id: string) => `${base}/${id}/docx/fill/download`,
  fillOpen: (id: string) => req<{ opened: string }>(`${base}/${id}/docx/fill/open`, { method: 'POST' }),
  docxRenderedUrl: (id: string, bust?: string | number) => `${base}/${id}/docx/rendered${bust ? `?v=${bust}` : ''}`,
  originalUrl: (id: string) => `${base}/${id}/original`,
  previewUrl: (id: string, bust?: string | number) => `${base}/${id}/preview${bust ? `?v=${bust}` : ''}`,
  downloadUrl: (id: string) => `${base}/${id}/preview?download=true`,
  extractionUrl: (id: string) => `${base}/${id}/extraction`,
  assetUrl: (id: string, asset: string) => `${base}/${id}/assets/${asset}`,
  rawUrl: (id: string, file: string) => `${base}/${id}/raw/${file.replace(/^raw\//, '')}`,
}
