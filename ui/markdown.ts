import MarkdownIt from 'markdown-it'
import { katex } from '@mdit/plugin-katex'
import type { Citation } from './api.ts'
import { citationGroups, citationHref, citationPosition } from './reading.ts'

type DisplayCitation = ReturnType<typeof citationGroups>[number]['citations'][number]

interface AnswerEnvironment extends Record<PropertyKey, unknown> {
  citations: Map<string, DisplayCitation>
}

// 不启用原始 HTML、图片或自动链接；所有额外 HTML 只来自受控渲染器。
const markdown = new MarkdownIt({ html: false, linkify: false, typographer: false })
  .disable('image')
  .use(katex, {
    delimiters: 'all', trust: false, throwOnError: false,
    maxExpand: 100, maxSize: 20, logger: () => 'ignore' as const,
  })

markdown.validateLink = (value: string) => {
  try {
    return ['https:', 'http:'].includes(new URL(value).protocol)
  } catch {
    return false
  }
}

markdown.renderer.rules.link_open = (tokens, index, options, _env, renderer) => {
  tokens[index].attrSet('target', '_blank')
  tokens[index].attrSet('rel', 'noopener noreferrer')
  return renderer.renderToken(tokens, index, options)
}

// 在 Markdown token 层识别引用，避免误改代码、数学、链接地址或生成嵌套链接。
markdown.inline.ruler.before('link', 'evidence_citation', (state, silent) => {
  if (state.linkLevel > 0 || state.src[state.pos] !== '[') return false
  const match = /^\[(E[1-9][0-9]*)\]/u.exec(state.src.slice(state.pos))
  const citation = match && (state.env as AnswerEnvironment).citations.get(match[1])
  if (!match || !citation) return false
  if (!silent) {
    const token = state.push('evidence_citation', '', 0)
    token.meta = { citation }
  }
  state.pos += match[0].length
  return true
})

markdown.renderer.rules.evidence_citation = (tokens, index) => {
  const citation = tokens[index].meta?.citation as DisplayCitation
  const escape = markdown.utils.escapeHtml
  const label = escape(`[${citation.display_id}]`)
  const description = escape([citation.display_id, citation.title, citationPosition(citation), '在新标签页打开原文'].filter(Boolean).join('，'))
  const href = citationHref(citation)
  if (href) return `<a class="inline-citation" href="${escape(href)}" target="_blank" rel="noopener noreferrer" aria-label="${description}">${label}</a>`
  return `<button class="inline-citation" type="button" data-evidence-id="${escape(citation.citation_id)}" aria-label="${escape(`${citation.display_id}，查看证据`)}">${label}</button>`
}

export function renderAnswer(answer: string, citations: Citation[]): string {
  const environment: AnswerEnvironment = {
    citations: new Map(citationGroups(citations).flatMap(group =>
      group.citations.map(citation => [citation.citation_id, citation] as const),
    )),
  }
  return markdown.render(answer, environment)
}
