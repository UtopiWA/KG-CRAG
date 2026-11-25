import assert from 'node:assert/strict'
import { test } from 'node:test'
import type { Citation } from './api.ts'
import { endingLabel, sourceLabel, statusLabel } from './diagnostics.ts'
import { answerParts, citationHref, readerHref, readerTarget } from './reading.ts'

const paper: Citation = {
  citation_id: 'E1', evidence_id: 'evidence-one', title: 'Local paper', source_channels: ['dense'],
  paper_id: 'doi:10.123/paper+name&part', section: 'Methods', page: 3, url: null, external: false,
}

test('独立阅读链接保留论文编号和引用页码，非法页码交由阅读器回退', () => {
  const href = citationHref('live', paper)
  assert.ok(href)
  assert.deepEqual(readerTarget(href), { paperId: paper.paper_id, page: 3, citation: true })
  assert.deepEqual(readerTarget(readerHref({ paperId: 'paper-x' })), { paperId: 'paper-x', page: null, citation: false })
  for (const invalid of ['0', '-1', '1.5', '1e2', '9007199254740992']) {
    assert.equal(readerTarget(`#pdf?paper_id=paper-x&page=${invalid}&citation=1`)?.page, null)
  }
  assert.equal(readerTarget('#pdf?page=1'), undefined)
  assert.equal(readerTarget('#other'), undefined)
})

test('示例引用仅展示证据，外部引用仅接受 HTTP(S) 链接', () => {
  const web = { ...paper, external: true, url: 'https://example.com/paper' }
  assert.equal(citationHref('replay', paper), undefined)
  assert.equal(citationHref('replay', web), undefined)
  assert.equal(citationHref('live', web), web.url)
  assert.equal(citationHref('live', { ...web, url: 'javascript:alert(1)' }), undefined)
  assert.equal(citationHref('live', { ...paper, paper_id: null }), undefined)
})

test('答案只为匹配的引用编号建立链接，保留其余方括号文本', () => {
  const parts = answerParts('方法 [E1]\n其他 [补充] [E2]', [paper])
  assert.deepEqual(parts.map(item => item.citation?.citation_id).filter(Boolean), ['E1'])
  assert.equal(parts.map(item => item.text).join(''), '方法 [E1]\n其他 [补充] [E2]')
})

test('检索路径、失败与保守停止用中文显示，未知代码有通用提示', () => {
  assert.equal(sourceLabel('sparse'), '关键词检索')
  assert.equal(statusLabel('dependency_unavailable'), '服务不可用')
  assert.equal(endingLabel('conservative_stop'), '缺少必要证据，暂不下结论。')
  assert.equal(endingLabel('budget_exhausted'), '本轮剩余预算不足以继续处理。')
  assert.equal(sourceLabel('toString'), '其他来源')
  assert.equal(endingLabel('new_reason'), '本轮已结束。')
})
