// Paths into API data, as the backend reads them (docx/binding.py): dots and [n].

export const MISSING = Symbol('missing')

export function resolve(data: unknown, path: string): unknown {
  let cur: unknown = data
  for (const part of path.match(/[^.[\]]+|\[\d+\]/g) ?? []) {
    if (part.startsWith('[')) {
      const i = +part.slice(1, -1)
      if (!Array.isArray(cur) || i >= cur.length) return MISSING
      cur = cur[i]
    } else if (cur && typeof cur === 'object' && !Array.isArray(cur) && part in (cur as Record<string, unknown>)) {
      cur = (cur as Record<string, unknown>)[part]
    } else return MISSING
  }
  return path ? cur : MISSING
}

const isObj = (v: unknown): v is Record<string, unknown> => !!v && typeof v === 'object' && !Array.isArray(v)

/** Scalar leaves (for text fields; array items by index, the first 20 of each array) and arrays of objects (for table rows). */
export function dataPaths(data: unknown): { scalars: string[]; arrays: string[] } {
  const scalars: string[] = []
  const arrays: string[] = []
  const walk = (v: unknown, p: string) => {
    if (scalars.length > 3000) return
    if (Array.isArray(v)) {
      if (v.some(isObj)) arrays.push(p)
      v.slice(0, 20).forEach((x, i) => walk(x, `${p}[${i}]`))
    } else if (isObj(v)) {
      for (const [k, x] of Object.entries(v)) walk(x, p ? `${p}.${k}` : k)
    } else if (p) scalars.push(p)
  }
  walk(data, '')
  return { scalars, arrays }
}

/** Paths inside the items of an array of objects (for table-row columns). */
export function itemPaths(data: unknown, arrayPath: string): string[] {
  const arr = resolve(data, arrayPath)
  if (!Array.isArray(arr)) return []
  const out = new Set<string>()
  const walk = (v: unknown, p: string) => {
    if (isObj(v)) for (const [k, x] of Object.entries(v)) walk(x, p ? `${p}.${k}` : k)
    else if (!Array.isArray(v) && p) out.add(p)
  }
  arr.forEach((x) => walk(x, ''))
  return [...out]
}

export function preview(v: unknown): string {
  if (v === MISSING) return 'not in the data'
  if (v === null) return 'null'
  if (typeof v === 'object') return Array.isArray(v) ? `array of ${v.length}` : 'object'
  return String(v)
}
