import assert from 'node:assert/strict'
import { test } from 'node:test'
import type { Citation } from './api.ts'
import { endingLabel, failureLabel, reasonLabel, sourceLabel, statusLabel, validationLabel } from './diagnostics.ts'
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
  assert.equal(readerTarget(readerHref({ paperId: 'p', quote: 'A'.repeat(9000) }))?.quote?.length, 8000)
})

test('展示编号跟随论文分组，正文引用与来源绑定一致且不修改历史输入', () => {
  const citations: Citation[] = [
    { ...paper, citation_id: 'E2', evidence_id: 'source-a' },
    { ...paper, citation_id: 'E1', paper_id: 'paper-b', evidence_id: 'source-b1' },
    { ...paper, citation_id: 'E3', evidence_id: 'source-a2', page: 7, excerpt: 'Second passage.' },
    { ...paper, citation_id: 'E4', paper_id: 'paper-b', evidence_id: 'source-b2' },
  ]
  const original = structuredClone(citations)
  const displayed = citationGroups(citations).flatMap(group => group.citations)
  assert.deepEqual(displayed.map(item => item.display_id), ['E1', 'E2', 'E3', 'E4'])
  assert.deepEqual(displayed.map(item => item.citation_id), ['E2', 'E3', 'E1', 'E4'])
  assert.deepEqual(displayed.map(item => item.evidence_id), ['source-a', 'source-a2', 'source-b1', 'source-b2'])
  const parts = answerParts('B [E1] A [E2] A2 [E3] B2 [E4]', citations)
  assert.equal(parts.map(part => part.text).join(''), 'B [E3] A [E1] A2 [E2] B2 [E4]')
  const secondPassage = parts.find(part => part.citation?.citation_id === 'E3')!.citation!
  assert.equal(secondPassage.display_id, 'E2')
  assert.deepEqual(readerTarget(citationHref(secondPassage)!), {
    paperId: paper.paper_id, page: 7, citation: true, quote: 'Second passage.',
  })
  assert.deepEqual(citations, original)
})

test('跳号、同名论文和独立外部引用连续显示，未知编号不被展示编号误绑定', () => {
  const citations: Citation[] = [
    { ...paper, citation_id: 'E5', paper_id: 'paper-a' },
    { ...paper, citation_id: 'E8', paper_id: 'paper-b' },
    { ...paper, citation_id: 'E10', external: true, url: 'https://example.com/' },
    { ...paper, citation_id: 'E11', paper_id: null },
  ]
  const groups = citationGroups(citations)
  assert.equal(groups.length, 4)
  assert.deepEqual(groups.flatMap(group => group.citations.map(item => item.display_id)), ['E1', 'E2', 'E3', 'E4'])
  const parts = answerParts('未知 [E1] [说明]；本地 [E5]；外部 [E10]；无链接 [E11]', citations)
  assert.equal(parts[1].text, '[E1]')
  assert.equal(parts[1].citation, undefined)
  assert.deepEqual(parts.filter(part => part.citation).map(part => part.citation?.citation_id), ['E5', 'E10', 'E11'])
  assert.equal(citationHref(groups[2].citations[0]), 'https://example.com/')
  assert.equal(citationHref(groups[3].citations[0]), undefined)
  assert.deepEqual(citationGroups([]), [])
  assert.deepEqual(answerParts('', []), [])
  assert.equal(answerParts('[E5]', [])[0].citation, undefined)
})

test('检索路径、失败与保守停止用中文显示，未知代码有通用提示', () => {
  assert.equal(sourceLabel('sparse'), '关键词检索')
  assert.equal(statusLabel('failed'), '执行失败')
  assert.equal(endingLabel('conservative'), '证据或验证结果不足，给出有限答复。')
  assert.equal(endingLabel('budget_exhausted'), '本轮剩余预算不足以继续处理。')
  assert.equal(sourceLabel('toString'), '其他来源')
  assert.equal(endingLabel('new_reason'), '本轮已结束。')
})


test('完整定位文本独立于短预览，来源和链接往返不丢失长片段', () => {
  const citation = { ...paper, excerpt: 'Short preview', highlight_text: 'Full original passage. '.repeat(150) }
  assert.equal(readerTarget(citationHref(citation)!)?.quote, citation.highlight_text)
  assert.equal(citation.excerpt, 'Short preview')
  assert.deepEqual(matchingTextSpans(['shared preface ', 'actual conclusion'], 'shared preface wrong conclusion'), [])
})

test('网页补证与生成错误使用安全中文分类，未知信息不展示', () => {
  assert.ok(reasonLabel('web_no_support').includes('支持'))
  assert.ok(reasonLabel('web_evidence_assessment_failed').includes('评估'))
  assert.ok(failureLabel('provider_request').includes('服务'))
  assert.ok(failureLabel('unsupported_facet_binding').includes('要点'))
  assert.equal(failureLabel('<private response>'), '')
  assert.ok(validationLabel('source_mismatch').includes('不匹配'))
  assert.ok(reasonLabel('answer_validation_failed').includes('最终核查'))
  assert.equal(validationLabel('<private critic reason>'), '')
})
