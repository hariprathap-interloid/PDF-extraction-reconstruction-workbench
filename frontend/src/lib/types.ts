export type Source = 'extracted' | 'calculated' | 'inferred'
export type ElementType = 'text' | 'path' | 'image' | 'clip' | 'group' | 'shading' | 'unsupported'
export type Status = 'ok' | 'partial' | 'unsupported'
export type BBox = [number, number, number, number]
export type Mat = [number, number, number, number, number, number]

export interface Prop {
  value: unknown
  source: Source
  note?: string | null
}

export interface Element {
  id: string
  type: ElementType
  page: number
  seqno: number | null
  bbox: BBox
  clip_ids: string[]
  properties: Record<string, Prop>
  resources: string[]
  extraction: { method: string; status: Status; notes: string[] }
}

export interface PageInfo {
  number: number
  width: number
  height: number
  rotation: number
  mediabox: BBox
  cropbox: BBox
  boxes: Record<string, BBox | null>
  pdf_boxes: Record<string, BBox>
  to_pdf_matrix: Mat
  rotation_matrix: Mat
  background: Prop
  element_counts: Record<string, number>
  image_only: boolean
  raw_content_file?: string | null
  raw_resources_file?: string | null
}

export interface FontResource {
  id: string
  xref: number
  name: string
  base_name: string
  subtype: string
  encoding: string
  embedded: boolean
  file_ext?: string | null
  asset?: string | null
  subset: boolean
  properties: Record<string, Prop>
  reusable: boolean
  strategy: string
  notes: string[]
}

export interface ImageResource {
  id: string
  xref: number
  width: number
  height: number
  colorspace: string
  bpc: number
  ext: string
  asset: string
  mask_asset?: string | null
  properties: Record<string, Prop>
}

export interface Limitation {
  scope: string
  category: string
  message: string
}

export interface Extraction {
  document_id: string
  schema_version: string
  source_file: string
  page_count: number
  metadata: Record<string, unknown>
  pages: PageInfo[]
  elements: Element[]
  fonts: FontResource[]
  images: ImageResource[]
  graphics_states: Array<Record<string, unknown>>
  color_spaces: Array<Record<string, unknown>>
  limitations: Limitation[]
  stats: {
    element_counts: Record<string, number>
    duration_ms: number
    pdf_version?: string
    raw_store?: { manifest: string; objects: number; stream_objects: number; content_bytes: number }
    raw_pages?: Array<{ page: number; content_bytes: number; content_file: string; resources_file: string; operator_histogram: Record<string, number>; resource_refs: Record<string, string[]> }>
  }
}

export interface PageSummary {
  number: number
  width: number
  height: number
  rotation: number
  has_text: boolean
  image_only: boolean
}

export interface DocumentInfo {
  document_id: string
  file_name: string
  size_bytes: number
  page_count: number
  pdf_version?: string | null
  encrypted: boolean
  pages: PageSummary[]
  supported: boolean
  warnings: string[]
  status: { uploaded?: boolean; extracted?: boolean; reconstructed?: boolean; compared?: boolean; docx?: boolean; docx_compared?: boolean }
}

export interface ExtractionSummary {
  document_id: string
  page_count: number
  element_counts: Record<string, number>
  font_count: number
  image_count: number
  limitations: Limitation[]
  duration_ms: number
}

export type Engine = 'raw' | 'json'

export interface ReconstructionReport {
  document_id: string
  engine: Engine
  page_count: number
  output_file: string
  size_bytes: number
  duration_ms: number
  font_strategies: Record<string, string>
  elements_written: Record<string, number>
  elements_skipped: Record<string, number>
  limitations: Limitation[]
  inputs_used: string[]
}

export interface DocxFont {
  font_id: string
  pdf_name: string
  family: string
  bold: boolean
  italic: boolean
  strategy: 'embedded' | 'substitute'
  embedded_file: string | null
  subset: boolean
  cmap_entries: number
  notes: string[]
}

export interface DocxReport {
  document_id: string
  output_file: string
  size_bytes: number
  duration_ms: number
  page_count: number
  counts: Record<string, number>
  skipped: Record<string, number>
  fonts: DocxFont[]
  limitations: Limitation[]
  inputs_used: string[]
}

export interface PageComparison {
  page: number
  original_size_pt: [number, number]
  regenerated_size_pt: [number, number]
  dimension_diff_pt: [number, number]
  rotation_original: number
  rotation_regenerated: number
  render_px: [number, number]
  regenerated_render_px: [number, number]
  dimensions_match: boolean
  mean_abs_diff: number
  mean_abs_diff_pct: number
  max_abs_diff: number
  differing_pixels: number
  differing_pixels_pct: number
  ssim: number
  images: Record<'original' | 'regenerated' | 'heatmap', string>
}

export interface ComparisonResult {
  document_id: string
  dpi: number
  threshold: number
  ssim_method: string
  pages: PageComparison[]
  page_count_original: number
  page_count_regenerated: number
  summary: Record<string, number>
  notes: string[]
}
