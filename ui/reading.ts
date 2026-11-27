import type { Citation } from './api'

export interface ReaderTarget {
  paperId: string
  page?: number | null
  citation?: boolean
  quote?: string
}

const readerPrefix = '#pdf?'

export function readerHref({ paperId, page, citation, quote }: ReaderTarget): string {
  const query = new URLSearchParams({ paper_id: paperId })
  if (page && Number.isSafeInteger(page) && page > 0) query.set('page', String(page))
  if (citation) query.set('citation', '1')
  if (quote) query.set('quote', quote.slice(0, 300))
  return readerPrefix + query
}

export function readerTarget(hash: string): ReaderTarget | undefined {
  if (!hash.startsWith(readerPrefix)) return
  const query = new URLSearchParams(hash.slice(readerPrefix.length))
  const paperId = query.get('paper_id')
  if (!paperId || paperId.length > 160) return
  const rawPage = query.get('page') ?? ''
  const page = /^[1-9][0-9]*$/.test(rawPage) ? Number(rawPage) : NaN
  const target: ReaderTarget = { paperId, page: Number.isSafeInteger(page) ? page : null, citation: query.get('citation') === '1' }
  if (query.get('quote')) target.quote = query.get('quote')!.slice(0, 300)
  return target
}

export function citationHref(citation: Citation): string | undefined {
  if (!citation.external) {
    if (citation.paper_id) return readerHref({ paperId: citation.paper_id, page: citation.page, citation: true, quote: citation.excerpt ?? undefined })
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

export function matchingTextSpans(texts: string[], quote: string): number[] {
  const normalize = (text: string) => text.normalize('NFKC').toLowerCase().replace(/[\s\u00ad\-‐‑–]/g, '')
  const needle = normalize(quote.replace(/(?:…|\.{3})\s*$/, ''))
  if (needle.length < 8) return []
  const pieces = texts.slice(0, 20000).map(normalize)
  const start = pieces.join('').indexOf(needle)
  if (start < 0) return []
  let offset = 0
  const matches: number[] = []
  pieces.forEach((piece, index) => {
    if (piece.length && offset < start + needle.length && offset + piece.length > start) matches.push(index)
    offset += piece.length
  })
  return matches
}

export function citationGroups(citations: Citation[]) {
  const groups = new Map<string, { key: string; title: string; citations: Citation[] }>()
  for (const citation of citations) {
    const key = !citation.external && citation.paper_id
      ? `paper:${citation.paper_id}`
      : `citation:${citation.citation_id}`
    const group = groups.get(key)
    if (group) group.citations.push(citation)
    else groups.set(key, { key, title: citation.title, citations: [citation] })
  }
  return [...groups.values()]
}

export function citationPosition(citation: Citation): string {
  return [citation.page ? `第 ${citation.page} 页` : null, citation.section].filter(Boolean).join(' · ')
}

export function answerParts(answer: string, citations: Citation[]) {
  const byId = new Map(citations.map(citation => [citation.citation_id, citation]))
  return answer.split(/(\[[^\[\]\n]+\])/u).filter(Boolean).map(text => ({
    text,
    citation: text.startsWith('[') ? byId.get(text.slice(1, -1)) : undefined,
  }))
}
