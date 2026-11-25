import type { Citation, Mode } from './api'

export interface ReaderTarget {
  paperId: string
  page?: number | null
  citation?: boolean
}

const readerPrefix = '#pdf?'

export function readerHref({ paperId, page, citation }: ReaderTarget): string {
  const query = new URLSearchParams({ paper_id: paperId })
  if (page && Number.isSafeInteger(page) && page > 0) query.set('page', String(page))
  if (citation) query.set('citation', '1')
  return readerPrefix + query
}

export function readerTarget(hash: string): ReaderTarget | undefined {
  if (!hash.startsWith(readerPrefix)) return
  const query = new URLSearchParams(hash.slice(readerPrefix.length))
  const paperId = query.get('paper_id')
  if (!paperId || paperId.length > 160) return
  const rawPage = query.get('page') ?? ''
  const page = /^[1-9][0-9]*$/.test(rawPage) ? Number(rawPage) : NaN
  return { paperId, page: Number.isSafeInteger(page) ? page : null, citation: query.get('citation') === '1' }
}

export function citationHref(mode: Mode, citation: Citation): string | undefined {
  if (mode !== 'live') return
  if (!citation.external) {
    if (citation.paper_id) return readerHref({ paperId: citation.paper_id, page: citation.page, citation: true })
    return
  }
  if (!citation.url) return
  try {
    const url = new URL(citation.url)
    if (url.protocol === 'https:' || url.protocol === 'http:') return url.href
  } catch {
    return
  }
}

export function answerParts(answer: string, citations: Citation[]) {
  const byId = new Map(citations.map(citation => [citation.citation_id, citation]))
  return answer.split(/(\[[^\[\]\n]+\])/u).filter(Boolean).map(text => ({
    text,
    citation: text.startsWith('[') ? byId.get(text.slice(1, -1)) : undefined,
  }))
}
