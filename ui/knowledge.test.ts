import test from 'node:test'
import assert from 'node:assert/strict'
import { deleteGraphBuild, graphBuildHistory, graphPositions, graphProgress, matchPapers, previewGraphBuild, relationLabels, startGraphBuild } from './knowledge.ts'
import type { GraphCampaign, GraphNode, GraphRelation, Neighborhood } from './knowledge.ts'
import { collapseBranch, expandedGraph, graphBudgetError, graphLabelVisibility, zoomCamera } from './graph-exploration.ts'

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

test('build history keeps ten per page and deletes only the specified report', async () => {
  const original = globalThis.fetch
  const calls: { path: string; method: string }[] = []
  globalThis.fetch = async (input, init) => {
    calls.push({ path: String(input), method: init?.method ?? 'GET' })
    return init?.method === 'DELETE' ? new Response(null, { status: 204 }) : new Response(JSON.stringify({ items: [], total: 31 }))
  }
  try {
    assert.equal((await graphBuildHistory(4)).total, 31)
    await deleteGraphBuild('graph-one')
    assert.deepEqual(calls, [{ path: '/v1/knowledge/builds?limit=10&offset=30', method: 'GET' }, { path: '/v1/knowledge/builds/graph-one', method: 'DELETE' }])
  } finally { globalThis.fetch = original }
})

function neighborhood(pairs: string[][], initial: string[] = []): Neighborhood {
  const ids = new Set([...initial, ...pairs.flat()])
  return { nodes: [...ids].map(id => ({ id, name: id, kind: 'Method' })), relations: pairs.map(([a, b]) => ({ claim_id: `${a}-${b}`, subject_id: a, object_id: b, subject: a, object: b, relation: 'USES_COMPONENT' } as GraphRelation)), truncated: false }
}

test('collapse recursively removes private descendants and disconnected cycles', () => {
  const base = neighborhood([], ['A'])
  const layers = { A: neighborhood([['A', 'B']]), B: neighborhood([['B', 'C']]), C: neighborhood([['C', 'B']]) }
  assert.equal(expandedGraph(base, layers).nodes.length, 3)
  const next = collapseBranch(base, layers, 'A')
  assert.deepEqual(next, {})
  assert.deepEqual(expandedGraph(base, next).nodes.map(n => n.id), ['A'])
  assert.equal(Object.keys(layers).length, 3)
})

test('collapse preserves initial nodes and descendants still reachable through another branch', () => {
  const base = neighborhood([['A', 'D']])
  const layers = { A: neighborhood([['A', 'B']]), D: neighborhood([['D', 'B']]), B: neighborhood([['B', 'C']]) }
  const shared = collapseBranch(base, layers, 'A')
  assert.deepEqual(new Set(expandedGraph(base, shared).nodes.map(n => n.id)), new Set(['A', 'D', 'B', 'C']))
  assert.ok(shared.B && shared.D)
  const last = collapseBranch(base, shared, 'D')
  assert.deepEqual(Object.keys(last), [])
  assert.deepEqual(expandedGraph(base, last).nodes.map(n => n.id), ['A', 'D'])
})

test('expansion obeys global bounds and never leaves dangling source edges', () => {
  const base = neighborhood([], ['A'])
  const graph = expandedGraph(base, { A: neighborhood(Array.from({ length: 100 }, (_, i) => ['A', String(i)])) })
  assert.equal(graph.nodes.length, 60)
  assert.ok(graph.truncated)
  const ids = new Set(graph.nodes.map(n => n.id))
  assert.ok(graph.relations.every(r => ids.has(r.subject_id) && ids.has(r.object_id)))
})

test('expansion and collapse keep existing node coordinates even when the centrality changes', () => {
  const base = neighborhood([['A', 'B'], ['A', 'C']])
  const old = graphPositions(base.nodes, base.relations)
  const expanded = expandedGraph(base, { B: neighborhood([['B', 'D'], ['B', 'E'], ['B', 'F']]) })
  const positioned = graphPositions(expanded.nodes, expanded.relations, '', new Map(old.map(p => [p.id, p])))
  for (const p of old) assert.deepEqual(positioned.find(n => n.id === p.id), p)
  const collapsed = graphPositions(base.nodes, base.relations, '', new Map(positioned.map(p => [p.id, p])))
  assert.deepEqual(new Map(collapsed.map(p => [p.id, [p.x, p.y]])), new Map(old.map(p => [p.id, [p.x, p.y]])))
})

test('zoom preserves the pointer anchor and limits camera extent', () => {
  const initial = { x: -400, y: -300, size: 800 }, anchor = { x: 100, y: 20 }
  const zoomed = zoomCamera(initial, 2, anchor, 800)
  assert.equal((anchor.x - initial.x) / initial.size, (anchor.x - zoomed.x) / zoomed.size)
  assert.equal((anchor.y - initial.y) / initial.size, (anchor.y - zoomed.y) / zoomed.size)
  assert.ok(zoomed.size < initial.size)
  assert.equal(zoomCamera(initial, 1000, anchor, 800).size, 800 / 6)
  assert.equal(zoomCamera(initial, .0001, anchor, 800).size, 1600)
})

test('budget rejects blank, non-finite and out-of-range values without silently clamping', () => {
  for (const value of ['', NaN, Infinity, undefined]) assert.match(graphBudgetError(value, 1, 200), /有效/)
  for (const value of [.9, 201, -1]) assert.match(graphBudgetError(value, 1, 200), /1～200/)
  for (const value of [1, 1.5, 200]) assert.equal(graphBudgetError(value, 1, 200), '')
})

test('dense node labels avoid overlap while keeping the focused entity readable', () => {
  const points = [{ id: 'A', name: 'Long paper method A', kind: 'Method', x: 0, y: 0 }, { id: 'B', name: 'Long paper method B', kind: 'Method', x: 5, y: 0 }]
  assert.deepEqual([...graphLabelVisibility(points, 13)], ['A'])
  assert.deepEqual([...graphLabelVisibility(points, 13, 'B')], ['B'])
  assert.equal(graphLabelVisibility([{ ...points[0] }, { ...points[1], y: 100 }], 13).size, 2)
})


test('partial samples stay hidden until settled, editable review', async () => {
  const { constructionSamplesReady, constructionSpent } = await import('./graph-construction.ts')
  const draft = { schema: { entities: [], relations: [] }, phase: 'sampling', approved: false,
    budget: { running: true, accounted_tokens: 9000, settled_tokens: 1000, uncertain_tokens: 500 } } as unknown as import('./graph-construction.ts').ConstructionDraft
  assert.equal(constructionSamplesReady(draft, false), false)
  draft.budget.running = false
  assert.equal(constructionSamplesReady(draft, false), false)
  draft.phase = 'review'
  assert.equal(constructionSamplesReady(draft, true), false)
  assert.equal(constructionSamplesReady(draft, false), true)
  assert.equal(constructionSpent(draft), 1000)
  draft.budget.accounted_tokens = 1500
  assert.equal(constructionSpent(draft), 1000)
  delete draft.budget.settled_tokens
  draft.budget.accounted_tokens = 3000
  draft.budget.reserved_tokens = 1500
  assert.equal(constructionSpent(draft), 1000)
})


test('workbench routes restore selected records and coexist with PDF links', async () => {
  const { routeHash, readRoute } = await import('./navigation.ts')
  for (const route of [{ view: 'chat', conversationId: 'abc-123' }, { view: 'knowledge' }, { view: 'library', paperId: 'arxiv:2005.11401' }, { view: 'graph-build', constructionId: 'graph-123' }] as const) {
    assert.deepEqual(readRoute(routeHash(route)), route)
  }
  assert.deepEqual(readRoute('#/unknown'), { view: 'chat', conversationId: undefined })
  assert.deepEqual(readRoute('#/chat?conversation=%3Cbad%3E'), { view: 'chat', conversationId: undefined })
})

test('graph approval requires explicit backend quality acceptance', async () => {
  const { constructionCanApprove, sampleReasons } = await import('./graph-construction.ts')
  const draft = { phase: 'review', can_approve: false } as import('./graph-construction.ts').ConstructionDraft
  assert.equal(constructionCanApprove(draft), false)
  assert.equal(constructionCanApprove({ ...draft, can_approve: undefined }), false)
  assert.equal(constructionCanApprove({ ...draft, can_approve: true }), true)
  assert.equal(constructionCanApprove({ ...draft, phase: 'sampling', can_approve: true }), false)
  assert.match(sampleReasons.quote_rejected, /原文/)
  assert.match(sampleReasons.contract_rejected, /规则/)
})

test('ungraphed selection spans all papers and removes deselected limits', async () => {
  const { selectUngraphed, defaultConstructionOptions, constructionSafety } = await import('./graph-construction.ts')
  const options = { ...defaultConstructionOptions(), paper_ids: ['a'], paper_limits: { a: 2, b: 3 } }
  const papers = [{ paper_id: 'a', title: 'Alpha', in_graph: true }, { paper_id: 'b', title: 'Beta', in_graph: false }, { paper_id: 'c', title: 'Gamma', in_graph: false }]
  assert.deepEqual(selectUngraphed(options, papers).paper_ids, ['b', 'c'])
  assert.deepEqual(selectUngraphed(options, papers).paper_limits, { b: 3 })
  assert.deepEqual(selectUngraphed(options, papers.map(p => ({ ...p, in_graph: true }))).paper_ids, [])
  assert.deepEqual(selectUngraphed(options, [{ paper_id: 'old', title: 'Unknown coverage' }]).paper_ids, [])
  assert.deepEqual(options.paper_ids, ['a'])
  assert.equal(constructionSafety({ low: 10, high: 20, safety_high: 50 }), 50)
  assert.equal(constructionSafety({ low: 10, high: 20 }), 20)
})
