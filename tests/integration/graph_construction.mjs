// 静态预览上的独立浏览器验收；全部API替身，无真实付费调用。
export default async function graphConstructionRegression(page) {
  const check = (value, message) => { if (!value) throw new Error(message) }
  const papers = ['Alpha', 'Beta', 'Gamma'].map((title, i) => ({ paper_id: `p${i}`, title: `${title} paper`, in_graph: i === 0 }))
  const cost = { expected: 60000, low: 45000, high: 75000, safety_high: 120000, stages: { schema: 10000, extract: 30000, review: 15000, publication: 5000 } }
  let draft, estimated, sampleRequests = [], created = 0, approvals = 0, stops = 0, failNextSample = false, rejectedSamples = 0
  const schema = { entities: [{ kind: 'Method', description: '原文定义的方法' }, { kind: 'Model', description: '具有独立身份的计算模型' }], relations: [{ relation: 'USES_MODEL', description: '方法实际使用模型', sources: ['Method'], targets: ['Model'] }] }
  const sample = { paper_id: 'p1', title: 'Beta paper', page: 3, claims: [{ subject: { name: 'Beta', kind: 'Method' }, object: { name: 'Gamma', kind: 'Model' }, relation: 'USES_MODEL', quote: 'Beta explicitly uses Gamma as its language model.', page: 3, qualifiers: {} }] }
  await page.route('**/v1/**', async route => {
    const path = new URL(route.request().url()).pathname, method = route.request().method()
    let data = {}
    if (path.endsWith('/construction/options')) data = { papers, hard_limit: 2000000, test_target: 1000000 }
    else if (path.endsWith('/construction/estimate')) {
      estimated = route.request().postDataJSON()
      data = { preview_id: 'plan-current', estimate: cost, papers: papers.filter(p => estimated.paper_ids?.includes(p.paper_id)), windows: 2, hard_limit: 2000000, test_target: 1000000 }
    } else if (path.endsWith('/construction') && method === 'POST') {
      const request = route.request().postDataJSON(); created++
      check(request.preview_id === 'plan-current', 'Start did not use estimate identity')
      draft = { id: 'graph-test', kind: 'user-graph-v2', created: 1700000000, state: 'awaiting_sample', phase: 'draft', revision: 0, feedback: '', approved: false, error: '', schema: null, samples: [], options: request.options, estimate: cost, remaining_estimate: { expected: 50000, low: 30000, high: 60000, sample_windows: 1 }, planned_papers: 1, planned_windows: 2, budget: { running: false, settled_tokens: 0, uncertain_tokens: 0, reserved_tokens: 500, accounted_tokens: 500, limit_tokens: 2000000, stop_requested: false, remaining_tokens: 1999500 }, report: [{ paper_id: 'p1', title: 'Beta paper', windows: 2, completed_windows: 0, reused_windows: 0, claims: 0, status: 'pending', reason: '' }] }
      data = draft
    } else if (path.endsWith('/sample')) {
      if (failNextSample) {
        failNextSample = false; rejectedSamples++
        await route.fulfill({ status: 503, contentType: 'application/json', body: JSON.stringify({ error: { code: 'dependency_unavailable', message: 'Service unavailable' } }) })
        return
      }
      const body = route.request().postDataJSON(); sampleRequests.push(body)
      draft.revision += body.feedback === null ? 0 : 1
      draft.feedback = body.feedback ?? draft.feedback
      draft.budget.accounted_tokens += 300
      draft.budget.settled_tokens += 300
      draft.budget.uncertain_tokens = sampleRequests.length > 1 ? 700 : 0
      draft.budget.accounted_tokens = draft.budget.settled_tokens + draft.budget.uncertain_tokens + draft.budget.reserved_tokens
      if (sampleRequests.length === 1) { draft.phase = 'sampling'; draft.state = 'running'; draft.budget.running = true }
      else { draft.phase = 'review'; draft.state = 'awaiting_approval'; draft.schema = schema; draft.samples = sampleRequests.length === 2 ? [{ ...sample, claims: [], reason: 'contract_rejected', section: 'Methods' }] : [sample]; draft.can_approve = sampleRequests.length > 2; draft.sampling_summary = { selected_papers: 1, sampled_papers: 1, successful_papers: draft.can_approve ? 1 : 0, attempted_windows: 1, required_successful_papers: 1, can_approve: draft.can_approve, reason: draft.can_approve ? '' : '有效样本覆盖不足，请调整抽取要求后重新试抽取。' }; draft.budget.running = false; draft.budget.stop_requested = false }
      data = draft
    } else if (path.endsWith('/approve')) {
      approvals++; check(route.request().postDataJSON().revision === draft.revision, 'Approved stale revision')
      draft.approved = true; draft.phase = 'completed'; draft.state = 'completed'; draft.report[0] = { ...draft.report[0], completed_windows: 2, reused_windows: 1, claims: 2, status: 'completed' }; data = draft
    } else if (path.endsWith('/stop')) { stops++; draft.phase = 'paused'; draft.state = 'paused'; draft.budget.running = false; data = draft }
    else if (path.includes('/construction/graph-')) data = draft
    else if (path.endsWith('/overview')) data = { revision: 'v1', papers: [], campaigns: [] }
    else if (path.endsWith('/neighborhood')) data = { nodes: [], relations: [], truncated: false }
    else if (path.endsWith('/builds')) data = { items: draft ? [draft] : [], total: draft ? 1 : 0 }
    else data = { items: [], total: 0 }
    await route.fulfill({ contentType: 'application/json', body: JSON.stringify(data) })
  })
  await page.route('**/ready', route => route.fulfill({ contentType: 'application/json', body: JSON.stringify({ available_modes: ['live'], components: [] }) }))
  await page.setViewportSize({ width: 1440, height: 1000 })
  await page.goto('http://127.0.0.1:8765')
  await page.evaluate(() => { window.confirm = () => true })
  await page.getByRole('button', { name: '科研图谱', exact: true }).click()
  await page.getByRole('button', { name: '更新图谱', exact: true }).click()
  await page.getByRole('heading', { name: '更新图谱', exact: true }).waitFor()
  await page.waitForFunction(() => document.querySelectorAll('.graph-source-choice').length === 3)
  check(await page.locator('.graph-source-choice input:checked').count() === 3, 'Indexed papers not selected by default')
  await page.getByRole('searchbox', { name: '搜索构建论文', exact: true }).fill('Alpha')
  await page.getByRole('button', { name: '勾选未入图', exact: true }).click()
  check(await page.locator('.graph-source-choice input:checked').count() === 0, 'Covered visible paper was selected')
  await page.getByRole('searchbox', { name: '搜索构建论文', exact: true }).fill('')
  check(await page.locator('.graph-source-choice input:checked').count() === 2, 'Incremental selection was limited by search')
  await page.getByRole('button', { name: '清空', exact: true }).click()
  check(await page.getByRole('button', { name: '估算成本', exact: true }).isDisabled(), 'Empty source can be estimated')
  await page.getByRole('searchbox', { name: '搜索构建论文', exact: true }).fill('Beta')
  await page.getByRole('checkbox', { name: 'Beta paper', exact: true }).check()
  await page.getByRole('spinbutton', { name: '每篇片段上限', exact: true }).fill('2')
  await page.getByLabel('抽取重点', { exact: true }).fill('关注模型使用关系')
  await page.getByRole('button', { name: '估算成本', exact: true }).click()
  await page.getByText('预计约 60,000 Token', { exact: true }).waitFor()
  check(await page.getByText('估算明细', { exact: true }).count() === 0, 'Estimate exposes developer breakdown')
  check(sampleRequests.length === 0 && created === 0 && estimated.paper_ids.join() === 'p1', 'Free estimate called model or selected wrong source')
  await page.getByRole('spinbutton', { name: '每篇片段上限', exact: true }).fill('3')
  await page.waitForFunction(() => !document.querySelector('.graph-estimate-card > strong'))
  await page.getByRole('button', { name: '估算成本', exact: true }).click()
  await page.getByRole('button', { name: '生成试抽取样本', exact: true }).click()
  await page.getByRole('heading', { name: '正在试抽取', exact: true }).waitFor()
  await page.getByText('300 Token 已使用', { exact: true }).waitFor()
  check(!await page.locator('.graph-construction-status').textContent().then(t => t.includes('调用预留')), 'Normal in-flight reservation is visible')
  const stop = page.getByRole('button', { name: '停止', exact: true })
  await stop.click()
  await page.getByRole('button', { name: '继续处理', exact: true }).click()
  await page.getByRole('heading', { name: '待确认样本', exact: true }).waitFor()
  await page.getByText('预计约 60,000 Token', { exact: true }).waitFor()
  check(!await page.locator('.graph-estimate-card').textContent().then(t => t.includes('校准') || t.includes('已使用')), 'Estimate includes usage or calibration')
  await page.getByText('部分调用未返回用量，至少600 Token已使用', { exact: true }).waitFor()
  check(!await page.locator('.graph-construction-status').textContent().then(t => t.includes('调用预留') || t.includes('700')), 'UI exposes accounting reservations as usage')
  check(sampleRequests[1].feedback === null && approvals === 0 && stops === 1, 'Resume changed revision or sample auto-published')
  check(await page.getByRole('button', { name: '确认样本并正式构建', exact: true }).isDisabled(), 'Insufficient samples allowed approval')
  await page.getByText('候选关系不符合本次抽取规则', { exact: true }).waitFor()
  check(await page.locator('.graph-sample-list section > a').getAttribute('href').then(href => href.startsWith('#pdf?') && href.includes('page=3')), 'Empty sample has no source page')
  await page.getByLabel('补充要求', { exact: true }).fill('只保留身份明确的实体')
  check(await page.getByRole('button', { name: '确认样本并正式构建', exact: true }).isDisabled(), 'Edited feedback could approve old sample')
  await page.getByRole('button', { name: '调整后重新试抽取', exact: true }).click()
  await page.getByText('部分调用未返回用量，至少900 Token已使用', { exact: true }).waitFor()
  await page.getByText('预计约 60,000 Token', { exact: true }).waitFor()
  const feedback = page.getByLabel('补充要求', { exact: true })
  const approve = page.getByRole('button', { name: '确认样本并正式构建', exact: true })
  check(await feedback.inputValue() === '', 'Submitted feedback remains in editor')
  check(await approve.isEnabled(), 'Applied feedback blocks current sample approval')
  check(draft.feedback === '只保留身份明确的实体', 'Clearing editor removed applied backend feedback')
  await feedback.fill('另一个尚未提交的要求')
  check(await approve.isDisabled(), 'Unsubmitted feedback can approve stale sample')
  await feedback.fill('')
  check(await approve.isEnabled(), 'Discarding pending feedback invalidated current sample')
  failNextSample = true
  await feedback.fill('失败时保留这条新要求')
  await page.getByRole('button', { name: '调整后重新试抽取', exact: true }).click()
  await page.getByRole('alert').first().waitFor()
  check(await feedback.inputValue() === '失败时保留这条新要求', 'Rejected request lost pending feedback')
  check(await approve.isDisabled() && draft.revision === 2, 'Rejected feedback changed approval revision')
  await feedback.fill('')
  check(await approve.isEnabled(), 'Discarding rejected feedback cannot approve saved sample')
  await page.getByRole('button', { name: '调整后重新试抽取', exact: true }).click()
  await page.getByText('部分调用未返回用量，至少1,200 Token已使用', { exact: true }).waitFor()
  check(sampleRequests.at(-1).feedback === '只保留身份明确的实体', 'Empty retry discarded applied feedback')
  check(await feedback.inputValue() === '' && await approve.isEnabled(), 'Empty retry blocked latest sample')
  await page.reload()
  await page.getByRole('heading', { name: '待确认样本', exact: true }).waitFor()
  check(await feedback.inputValue() === '' && await approve.isEnabled(), 'Restored applied feedback became pending input')
  check(draft.feedback === '只保留身份明确的实体', 'Record restore changed applied feedback')
  await page.getByRole('button', { name: '确认样本并正式构建', exact: true }).click()
  await page.getByRole('heading', { name: '构建完成', exact: true }).waitFor()
  check(await page.locator('.graph-estimate-card').count() === 0, 'Completed build still shows cost estimate')
  check(!await page.locator('.graph-construction-status').textContent().then(t => t.includes('剩余预计')), 'Build still shows a moving forecast')
  check(created === 1 && approvals === 1 && draft.revision === 3 && sampleRequests.length === 4 && rejectedSamples === 1, 'Review workflow created duplicate budgets or skipped approval')
  await page.getByRole('button', { name: '查看科研图谱', exact: true }).click()
  await page.getByRole('button', { name: '构建记录', exact: true }).click()
  await page.locator('.graph-history-open').first().click()
  await page.getByRole('heading', { name: '构建完成', exact: true }).waitFor()
  check(await page.getByRole('spinbutton', { name: '每篇片段上限', exact: true }).inputValue() === '3', 'Saved plan did not restore options')
  check(await page.locator('.graph-estimate-card').count() === 0, 'Restored completed build shows cost estimate')
  await page.setViewportSize({ width: 820, height: 900 })
  check(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'Construction page overflows narrow viewport')
  return { indexedSelection: true, ungraphedSelection: true, fixedEstimate: true, actualUsageSeparate: true, estimateHiddenAfterBuild: true, estimateFree: true, estimateInvalidated: true, stoppedAndResumed: true, feedbackBudgetShared: true, submittedFeedbackCleared: true, discardedFeedbackRestoresApproval: true, failedFeedbackPreserved: true, appliedFeedbackRetained: true, reviewRestored: true, explicitApproval: true, historyRestored: true, narrowLayout: true }
}
