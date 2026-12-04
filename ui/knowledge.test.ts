import test from 'node:test'
import assert from 'node:assert/strict'
import { graphPositions, graphProgress, matchPapers, previewGraphBuild, relationLabels, startGraphBuild } from './knowledge.ts'
import type { GraphCampaign } from './knowledge.ts'

test('graph progress is bounded and handles unplanned state', () => {
  const campaign = { completed_windows: 50, planned_windows: 100 } as GraphCampaign
  assert.equal(graphProgress(campaign), 50)
  assert.equal(graphProgress({ ...campaign, completed_windows: 120 }), 100)
  assert.equal(graphProgress({ ...campaign, completed_windows: 0, planned_windows: 0 }), 0)
  assert.equal(relationLabels.HAS_LIMITATION, '存在局限')
})

test('paper matching supports case, full width input and separated title terms', () => {
  const papers = [{ title: 'HippoRAG: Long Term Memory' }, { title: 'GAIA Benchmark' }]
  assert.equal(matchPapers(papers, 'ｈｉｐｐｏ memory')[0].title, papers[0].title)
  assert.equal(matchPapers(papers, 'missing').length, 0)
  assert.equal(matchPapers(papers, '').length, 2)
})

test('graph positions remain finite and distinct for bounded large neighborhoods', () => {
  const nodes = Array.from({ length: 60 }, (_, i) => ({ id: String(i), name: `Node ${i}`, kind: 'Method' }))
  const positions = graphPositions(nodes, [], '4')
  assert.equal(positions[0].id, '4')
  assert.ok(positions.every(p => Number.isFinite(p.x) && Number.isFinite(p.y)))
  assert.equal(new Set(positions.map(p => `${p.x},${p.y}`)).size, 60)
  assert.deepEqual(graphPositions([], []), [])
})

test('build preview and start send JSON with the preview identity and original budget', async () => {
  const original = globalThis.fetch
  const calls: { path: string; init?: RequestInit }[] = []
  globalThis.fetch = async (input, init) => { calls.push({ path: String(input), init }); return new Response(JSON.stringify({ no_work: true }), { headers: { 'Content-Type': 'application/json' } }) }
  try {
    await previewGraphBuild('deep', 500000)
    await startGraphBuild('deep', 500000, 'preview-frozen')
    assert.equal(new Headers(calls[0].init?.headers).get('Content-Type'), 'application/json')
    assert.equal(new Headers(calls[1].init?.headers).get('Content-Type'), 'application/json')
    assert.deepEqual(JSON.parse(String(calls[1].init?.body)), { depth: 'deep', budget_tokens: 500000, preview_id: 'preview-frozen' })
  } finally { globalThis.fetch = original }
})
