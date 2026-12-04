// 独立浏览器回归，传入Playwright page；不依赖真实API、数据库或模型。
export default async function graphLoadingRegression(page) {
  const check = (value, message) => { if (!value) throw new Error(message) }
  const deferred = () => { let release; const promise = new Promise(resolve => { release = resolve }); return { promise, release } }
  const frames = () => page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))))
  const graphGates = new Map(), listGates = new Map(), failures = new Set()
  let overviewGate, graphCalls = 0, previewBudget
  const relation = (name, i = 0) => ({ claim_id: `${name}-${i}`, paper_id: 'demo', title: `Paper ${name}`, subject: name, subject_id: `A-${name}`, subject_kind: 'Method', object: 'Model', object_id: 'B', object_kind: 'Model', relation: 'USES_MODEL', quote: `${name} uses Model.`, qualifiers: {}, verified: true, page: 1, url: '/#pdf?paper_id=demo' })
  await page.route('**/v1/**', async route => {
    const url = new URL(route.request().url()), path = url.pathname, q = url.searchParams.get('q') || 'Original'
    let data = {}, status = 200
    if (path.endsWith('/overview')) {
      const gate = overviewGate; if (gate) await gate.promise
      data = { revision: 'v1', indexed_papers: 1, covered_papers: 1, claims: 12, windows: 10, papers: [{ paper_id: 'demo', title: 'Demo paper', active: true }], campaigns: [] }
    } else if (path.endsWith('/neighborhood')) {
      graphCalls++; const gate = graphGates.get(q); if (gate) await gate.promise
      if (failures.has(q)) { status = 503; data = { schema_version: 'v1', error: { code: 'dependency_unavailable', retryable: true } } }
      else data = { nodes: [{ id: `A-${q}`, name: q, kind: 'Method' }, { id: 'B', name: 'Model', kind: 'Model' }], relations: [relation(q)], truncated: false }
    } else if (path.endsWith('/relations')) {
      const offset = Number(url.searchParams.get('offset') || 0), gate = listGates.get(offset); if (gate) await gate.promise
      data = { relations: Array.from({ length: Math.min(10, 12 - offset) }, (_, i) => relation(q, offset + i)), total: 12 }
    } else if (path.endsWith('/build-options')) data = { default_budget: 500000, min_budget: 10000, max_budget: 2000000 }
    else if (path.endsWith('/builds/preview')) {
      previewBudget = route.request().postDataJSON().budget_tokens
      data = { preview_id: 'preview-demo', papers: 1, windows: 10, reused_windows: 0, new_windows: 10, estimated_tokens: 30000, budget_tokens: previewBudget }
    } else data = { items: [], total: 0 }
    await route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(data) })
  })
  await page.route('**/ready', route => route.fulfill({ contentType: 'application/json', body: JSON.stringify({ available_modes: ['live'], components: [] }) }))
  await page.setViewportSize({ width: 1440, height: 1000 })
  await page.goto('http://127.0.0.1:8765')
  await page.getByRole('button', { name: '科研图谱', exact: true }).click()
  await page.locator('.graph-canvas').waitFor()
  check(await page.locator('.graph-heading').first().innerText().then(text => !text.includes('篇论文') && !text.includes('条关系')), 'Title still shows counts')
  const noOld = async () => { check(await page.locator('.graph-canvas, .graph-relations, .graph-detail, .knowledge-view > .pagination').count() === 0, 'Old results visible while loading') }
  overviewGate = deferred(); const graphGate = deferred(); graphGates.set('Original', graphGate)
  const before = graphCalls
  await page.getByRole('button', { name: '刷新图谱', exact: true }).click()
  await page.locator('.graph-loading').waitFor(); await noOld()
  overviewGate.release(); overviewGate = undefined
  for (let frame = 0; graphCalls === before && frame < 180; frame++) await frames()
  check(graphCalls > before, 'Refresh never requested graph data')
  await frames(); check(await page.locator('.graph-loading').count() === 1, 'Metadata poll prematurely ended graph loading'); await noOld()
  graphGate.release(); graphGates.delete('Original'); await page.locator('.graph-canvas').waitFor()
  const slow = deferred(); graphGates.set('Slow', slow)
  const slowRequest = page.waitForRequest(request => new URL(request.url()).searchParams.get('q') === 'Slow')
  await page.getByRole('searchbox', { name: '搜索图谱', exact: true }).fill('Slow')
  await page.locator('.graph-loading').waitFor(); await noOld(); await slowRequest
  await page.getByRole('searchbox', { name: '搜索图谱', exact: true }).fill('Fast')
  await page.getByRole('button', { name: '查看实体 Fast', exact: true }).waitFor()
  slow.release(); await frames(); check(await page.getByRole('button', { name: '查看实体 Fast', exact: true }).count() === 1, 'Late response replaced current graph')
  failures.add('Fail')
  await page.getByRole('searchbox', { name: '搜索图谱', exact: true }).fill('Fail')
  await page.getByRole('alert').waitFor(); await noOld()
  check(await page.locator('.graph-loading').count() === 0, 'Failure left loading stuck')
  await page.getByRole('searchbox', { name: '搜索图谱', exact: true }).fill('Recovery')
  await page.getByRole('button', { name: '查看实体 Recovery', exact: true }).waitFor()
  await page.getByRole('button', { name: '列表视图', exact: true }).click()
  await page.waitForFunction(() => document.querySelectorAll('.graph-relations > article').length === 10)
  const lastPage = deferred(); listGates.set(10, lastPage)
  await page.getByRole('button', { name: '下一页关系', exact: true }).click()
  await page.locator('.graph-loading').waitFor(); await noOld()
  lastPage.release(); await page.waitForFunction(() => document.querySelectorAll('.graph-relations > article').length === 2)
  await page.getByRole('button', { name: '更新图谱', exact: true }).click()
  await page.getByRole('spinbutton').fill('1')
  await page.getByRole('button', { name: '预览', exact: true }).click(); await page.locator('.graph-preview').waitFor()
  const text = await page.locator('.graph-preview').innerText()
  check(text.includes('全部新增预计 30,000 Token') && text.includes('本次上限 10,000 Token') && previewBudget === 10000, 'Estimate and spending limit were confused')
  return { initial: true, refresh: true, metadataRace: true, debounce: true, staleResponse: true, failure: true, pagination: true, titleCountsRemoved: true, estimateSeparateFromLimit: true }
}
