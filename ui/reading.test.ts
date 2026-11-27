import assert from 'node:assert/strict'
import { test } from 'node:test'
import type { Citation } from './api.ts'
import { endingLabel, sourceLabel, statusLabel } from './diagnostics.ts'
import { answerParts, citationGroups, citationHref, citationPosition, readerHref, readerTarget, matchingTextSpans } from './reading.ts'

const paper: Citation = {
  citation_id: 'E1', evidence_id: 'evidence-one', title: 'Local paper', source_channels: ['dense'],
  paper_id: 'doi:10.123/paper+name&part', section: 'Methods', page: 3, url: null, external: false,
}

test('独立阅读链接保留论文编号和引用页码，非法页码交由阅读器回退', () => {
  const href = citationHref(paper)
  assert.ok(href)
  assert.deepEqual(readerTarget(href), { paperId: paper.paper_id, page: 3, citation: true })
  assert.deepEqual(readerTarget(readerHref({ paperId: 'paper-x' })), { paperId: 'paper-x', page: null, citation: false })
  for (const invalid of ['0', '-1', '1.5', '1e2', '9007199254740992']) {
    assert.equal(readerTarget(`#pdf?paper_id=paper-x&page=${invalid}&citation=1`)?.page, null)
  }
  assert.equal(readerTarget('#pdf?page=1'), undefined)
  assert.equal(readerTarget('#other'), undefined)
})

test('外部引用仅接受 HTTP(S)，内部引用需要论文编号', () => {
  const web = { ...paper, external: true, url: 'https://example.com/paper' }
  assert.equal(citationHref(web), web.url)
  assert.equal(citationHref({ ...web, url: 'javascript:alert(1)' }), undefined)
  assert.equal(citationHref({ ...paper, paper_id: null }), undefined)
})

test('答案只为匹配的引用编号建立链接，保留其余方括号文本', () => {
  const parts = answerParts('方法 [E1]\n其他 [补充] [E2]', [paper])
  assert.deepEqual(parts.map(item => item.citation?.citation_id).filter(Boolean), ['E1'])
  assert.equal(parts.map(item => item.text).join(''), '方法 [E1]\n其他 [补充] [E2]')
})

test('按论文聚合同页引用，保留各自编号、摘录和同名的其他论文', () => {
  const otherFragment = { ...paper, citation_id: 'E3', excerpt: 'A different passage.' }
  const sameTitle = { ...paper, citation_id: 'E5', paper_id: 'another-paper' }
  const groups = citationGroups([paper, sameTitle, otherFragment])
  assert.equal(groups.length, 2)
  assert.deepEqual(groups.map(group => group.citations.map(item => item.citation_id)), [['E1', 'E3'], ['E5']])
  assert.equal(groups[0].citations[1].excerpt, 'A different passage.')
  assert.equal(citationPosition(otherFragment), '第 3 页 · Methods')
  assert.equal(readerTarget(citationHref(otherFragment)!)?.quote, otherFragment.excerpt)
  assert.equal(readerTarget(citationHref(otherFragment)!)?.paperId, paper.paper_id)
  assert.equal(citationPosition({ ...paper, page: null, section: null }), '')
})

test('引用摘录跨 PDF 文本片段匹配，旧链接与无法匹配的摘录安全回退', () => {
  assert.deepEqual(matchingTextSpans(['The method ', 'uses a skill ', 'library.', ' unrelated'], 'uses a skill library.…'), [1, 2])
  assert.deepEqual(matchingTextSpans(['not the evidence'], 'absent quotation'), [])
  assert.deepEqual(matchingTextSpans(['evidence-aware ', 'reasoning'], 'evidence aware reasoning'), [0, 1])
  assert.deepEqual(matchingTextSpans(['123'], '123'), [])
  assert.equal(readerTarget(readerHref({ paperId: 'p', quote: 'A'.repeat(400) }))?.quote?.length, 300)
})

test('检索路径、失败与保守停止用中文显示，未知代码有通用提示', () => {
  assert.equal(sourceLabel('sparse'), '关键词检索')
  assert.equal(statusLabel('failed'), '执行失败')
  assert.equal(endingLabel('conservative'), '证据或验证结果不足，给出有限答复。')
  assert.equal(endingLabel('budget_exhausted'), '本轮剩余预算不足以继续处理。')
  assert.equal(sourceLabel('toString'), '其他来源')
  assert.equal(endingLabel('new_reason'), '本轮已结束。')
})
