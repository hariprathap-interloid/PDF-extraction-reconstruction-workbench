import * as pdfjs from 'pdfjs-dist'
import workerUrl from 'pdfjs-dist/build/pdf.worker.min.mjs?url'
import type { PDFDocumentProxy } from 'pdfjs-dist'

pdfjs.GlobalWorkerOptions.workerSrc = workerUrl

const cache = new Map<string, Promise<PDFDocumentProxy>>()

export function loadPdf(url: string): Promise<PDFDocumentProxy> {
  let p = cache.get(url)
  if (!p) {
    p = pdfjs.getDocument({ url }).promise
    p.catch(() => cache.delete(url))
    cache.set(url, p)
  }
  return p
}

export function forgetPdf(prefix: string) {
  for (const k of [...cache.keys()]) if (k.startsWith(prefix)) cache.delete(k)
}

export type { PDFDocumentProxy }
export type { PageViewport } from 'pdfjs-dist'
