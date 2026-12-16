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
  template_controls: Record<string, number> // tag -> content controls written (mapping applied)
  mapping_updated_at: string | null
  engine: DocxEngine // who decided the page structure
  ai_pages: number[] // pages laid out from AI layout regions
  ai_reviewed_pages: number[] // ... of which the user corrected the regions
  ai_models: string[]
}

export type DocxEngine = 'rules' | 'ai'

// AI conversion (mirrors the /api/ai and /api/pdf/{id}/ai routes in main.py)
export interface AiModel {
  name: string
  size_bytes: number
  parameters: string
  family: string
  vision: boolean // can read images
  thinking: boolean // writes thinking tokens first (slow on CPU)
  loaded: boolean
}

export interface AiModels {
  reachable: boolean
  url: string
  version: string | null
  error: string | null
  models: AiModel[]
  recommended: string | null
}

export type AiPageStatus = 'none' | 'done' | 'reviewed'
export type AiPhase = 'queued' | 'preparing' | 'reading' | 'writing' | 'done' | 'cached' | 'failed' | 'cancelled'

export interface AiJobPage {
  number: number
  phase: AiPhase
  tokens: number
  seconds: number
  error: string | null
  regions: number | null
}

export interface AiJob {
  document_id: string
  model: string
  state: 'running' | 'done' | 'failed' | 'cancelled'
  error: string | null
  elapsed: number
  eta_seconds: number
  seconds_per_page: number
  pages: AiJobPage[]
}

export interface AiState {
  pages: { number: number; status: AiPageStatus; model: string | null; regions: number; seconds: number | null }[]
  job: AiJob | null
  busy_elsewhere: string | null // another document's analysis is running
  docx_engine: DocxEngine | null
  docx_ai_pages: number[]
}

export type AiLabel = 'title' | 'heading' | 'text' | 'list' | 'table' | 'chart' | 'figure' | 'card' | 'tile' | 'header' | 'footer'
export const AI_LABELS: AiLabel[] = ['title', 'heading', 'text', 'list', 'table', 'chart', 'figure', 'card', 'tile', 'header', 'footer']

export interface AiRegion {
  label: AiLabel
  box: [number, number, number, number] // page points, y down
  source: 'model' | 'user'
}

export interface AiOutlineBlock {
  type: 'text' | 'table' | 'figure' | 'columns'
  box: [number, number, number, number] | null
  ids?: string[]
  rows?: number
  cols?: number
  header_rows?: number
  columns?: AiOutlineBlock[][]
}

export interface AiPageReview {
  number: number
  width: number
  height: number
  units: { id: string; box: [number, number, number, number]; text: string; size: number; bold: boolean }[]
  running_pieces: number
  regions: AiRegion[]
  model_regions: AiRegion[]
  regions_source: 'model' | 'user' | 'none'
  outline: AiOutlineBlock[]
  warnings: { message: string; ids: string[] }[]
  model: string | null
  created_at: string | null
  stats: Record<string, number | string>
  answer: string | null
  status: AiPageStatus
}

// Template mapping (mirrors schemas.Mapping*, TemplateField, TemplateApi)
export type ValueFormat =
  | 'text' | 'number' | 'number1' | 'number2' | 'currency' | 'currency2'
  | 'percent' | 'percent1' | 'percent2' | 'date' | 'date_short' | 'date_us'

export const VALUE_FORMATS: ValueFormat[] = [
  'text', 'number', 'number1', 'number2', 'currency', 'currency2', 'percent', 'percent1', 'percent2', 'date', 'date_short', 'date_us',
]

export interface MappingColumn {
  key: string
  label: string
  element_ids: string[]
  path: string // in one array item of the API data
  format: ValueFormat
}

export interface MappingField {
  key: string
  label: string
  type: 'text' | 'table_row'
  element_ids: string[]
  columns: MappingColumn[]
  path: string // text: a path or "{path|format} ..." pattern; table_row: an array of objects
  format: ValueFormat
  drop_element_ids: string[] // table_row: the PDF's other sample rows (removed when filling)
}

export interface Mapping {
  document_id: string
  source: string | null // mock API source the paths come from
  fields: MappingField[]
  updated_at: string | null
}

export interface TemplateField {
  key: string
  label: string
  type: 'text' | 'table_row'
  tag: string
  path: string
  format: ValueFormat
  pages: number[]
  bbox: BBox | null
  element_ids: string[]
  example: unknown
  columns: { key: string; label: string; tag: string; path: string; format: ValueFormat; example: string }[]
  missing_element_ids: string[]
  controls: number | null
}

export interface TemplateApi {
  document_id: string
  source_file: string
  template_file: string
  template_current: boolean
  fields: TemplateField[]
  example_payload: Record<string, unknown>
  json_schema: Record<string, unknown>
  fill_notes: string[]
}

// Mock API data, suggestions and filling (mirrors mock_sources, binding.suggest, schemas.Fill*)
export interface MockSource {
  id: string
  title: string
  description: string
  has_schema: boolean
}

export interface TextSuggestion {
  key: string
  path: string
  format: ValueFormat
  element_ids: string[]
  example: string
  pages: number[]
  alternatives: string[]
}

export interface RowSuggestion {
  key: string
  path: string
  columns: { key: string; path: string; format: ValueFormat; element_ids: string[]; example: string }[]
  drop_element_ids: string[]
  items: number
  rows_in_pdf: number
  notes: string[]
}

export interface Suggestions {
  text: TextSuggestion[]
  rows: RowSuggestion[]
}

export interface FillField {
  tag: string
  path: string
  status: 'filled' | 'missing' | 'rows'
  value: string | null
  rows: number | null
  uncovered: string
}

export interface FillReport {
  document_id: string
  source: string | null
  output_file: string
  duration_ms: number
  fields: FillField[]
  controls_filled: number
  rows_written: number
  rows_removed: number
  notes: string[]
}

export interface FillRender {
  word_pages: number
  pdf_pages: number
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
