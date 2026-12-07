// 独立浏览器回归：只访问本机8765静态预览，全部API使用内存替身。
export default async function graphHistoryRegression(page) {
  const check = (value, message) => { if (!value) throw new Error(message) }
  let items = Array.from({ length: 21 }, (_, i) => ({
    id: `graph-${i}`, created: 1700000000 - i * 3600, state: i === 0 ? 'running' : 'completed',
    depth: 'standard', planned_windows: 1, planned_papers: 1, report: [],
    budget: { running: i === 0, limit_tokens: 50000, accounted_tokens: 1000, remaining_tokens: 49000 },
  }))
  let deletes = 0, rejectNext = true
  await page.route('**/v1/**', async route => {
    const url = new URL(route.request().url()), path = url.pathname
    let status = 200, data = {}
    if (path.endsWith('/overview')) data = { revision: 'v1', papers: [], campaigns: [] }
    else if (path.endsWith('/neighborhood')) data = { nodes: [], relations: [], truncated: false }
    else if (path.endsWith('/builds')) {
      const offset = Number(url.searchParams.get('offset') || 0), limit = Number(url.searchParams.get('limit') || 10)
      data = { items: items.slice(offset, offset + limit), total: items.length }
    } else if (path.includes('/knowledge/builds/')) {
      const id = path.split('/').at(-1)
      if (route.request().method() === 'DELETE') {
        deletes++
        if (rejectNext) { rejectNext = false; status = 503; data = { schema_version: 'v1', error: { code: 'dependency_unavailable', retryable: true } } }
        else { items = items.filter(r => r.id !== id); status = 204 }
      } else data = items.find(r => r.id === id)
    } else data = { items: [], total: 0 }
    await route.fulfill({ status, contentType: 'application/json', ...(status === 204 ? {} : { body: JSON.stringify(data) }) })
  })
  await page.route('**/ready', route => route.fulfill({ contentType: 'application/json', body: JSON.stringify({ available_modes: ['live'], components: [] }) }))
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto('http://127.0.0.1:8765')
  await page.getByRole('button', { name: '科研图谱', exact: true }).click()
  await page.getByRole('button', { name: '构建记录', exact: true }).click()
  const history = page.getByRole('dialog', { name: '构建记录', exact: true })
  await history.waitFor(); await page.waitForFunction(() => document.querySelectorAll('.graph-history-row').length === 10)
  check(await history.locator('.graph-history-row').count() === 10, 'First page must show ten records')
  for (const viewport of [{ width: 1440, height: 900 }, { width: 1366, height: 768 }]) {
    await page.setViewportSize(viewport)
    const layout = await history.evaluate(dialog => {
      const bounds = dialog.getBoundingClientRect(), footer = dialog.querySelector('.pagination').getBoundingClientRect()
      return { fits: dialog.scrollHeight <= dialog.clientHeight + 1, inside: bounds.top >= 0 && bounds.bottom <= innerHeight, footerVisible: footer.bottom <= bounds.bottom }
    })
    check(layout.fits && layout.inside && layout.footerVisible, `Ten records need scrolling at ${viewport.width}x${viewport.height}`)
  }
  await page.setViewportSize({ width: 1440, height: 900 })
  check(await history.locator('.danger-button').first().isDisabled(), 'Running build must stop before deletion')
  const second = history.locator('.danger-button').nth(1)
  await page.evaluate(() => { window.confirm = () => false }); await second.click()
  check(deletes === 0 && items.length === 21, 'Cancel confirmation changed records')
  await page.evaluate(() => { window.confirm = () => true }); await second.click()
  await history.getByRole('alert').waitFor()
  check(items.length === 21 && await history.locator('.graph-history-row').count() === 10, 'Failed deletion removed records')
  await history.getByRole('button', { name: '下一页构建记录', exact: true }).click()
  await page.waitForFunction(() => document.querySelector('dialog[aria-labelledby="graph-history-heading"] .pagination span')?.textContent?.includes('2 / 3'))
  await history.getByRole('button', { name: '下一页构建记录', exact: true }).click()
  await page.waitForFunction(() => document.querySelectorAll('.graph-history-row').length === 1)
  await history.locator('.danger-button').click()
  await page.waitForFunction(() => document.querySelector('dialog[aria-labelledby="graph-history-heading"] .pagination span')?.textContent?.includes('2 / 2') && document.querySelectorAll('.graph-history-row').length === 10)
  check(items.length === 20 && !items.some(r => r.id === 'graph-20'), 'Last-page deletion targeted wrong record')
  await history.locator('.graph-history-open').first().click()
  const detail = page.getByRole('dialog', { name: '构建详情', exact: true })
  await detail.getByRole('button', { name: '删除记录', exact: true }).click()
  await detail.waitFor({ state: 'hidden' })
  await page.waitForFunction(() => document.querySelectorAll('.graph-history-row').length === 9)
  check(items.length === 19 && deletes === 3 && !items.some(r => r.id === 'graph-10'), 'Detail deletion did not refresh history')
  await page.setViewportSize({ width: 820, height: 900 })
  check(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'History overflows narrow window')
  await page.setViewportSize({ width: 375, height: 600 })
  check(await history.evaluate(dialog => dialog.getBoundingClientRect().bottom <= innerHeight && getComputedStyle(dialog).overflowY === 'auto'), 'Small-screen history must remain bounded and scrollable')
  return { paginationOver20: true, desktopTenWithoutScroll: true, shortDesktopTenWithoutScroll: true, smallScreenScrollAccessible: true, confirmation: true, runningProtected: true, failurePreserved: true, lastPageClamped: true, detailDeletion: true, narrowLayout: true }
}
