// 使用静态预览和假API测试真实浏览器历史，不触及用户数据库。
export default async function workbenchNavigation(page) {
  const check = (value, message) => { if (!value) throw new Error(message) }
  let cleared = 0
  const papers = [{ paper_id: 'p', title: 'Alpha Paper', indexed: true, pdf_available: true, source: 'corpus', page_count: 3 }]
  await page.route('**/v1/**', async route => {
    const url = new URL(route.request().url()), path = url.pathname
    let data = { items: [], total: 0 }
    if (path.endsWith('/conversations')) data = { items: ['abc', 'def'].map((id, i) => ({ conversation_id: id, title: i ? 'Second chat' : 'First chat', running: false })), running_conversation_id: null }
    else if (path.includes('/conversations/')) data = { conversation_id: path.split('/').at(-1), turns: [] }
    else if (path.endsWith('/overview')) data = { revision: `v${cleared}`, papers: [], campaigns: [] }
    else if (path.endsWith('/neighborhood')) data = { nodes: [], relations: [], truncated: false }
    else if (path.endsWith('/construction/options')) data = { papers, hard_limit: 2000000, test_target: 1000000 }
    else if (path.endsWith('/documents')) data = { items: papers, total: 1, build_enabled: false, index_status: 'available' }
    else if (path.endsWith('/documents/by-id')) data = papers[0]
    else if (path.endsWith('/graph') && route.request().method() === 'DELETE') { cleared++; data = { cleared: true } }
    await route.fulfill({ contentType: 'application/json', body: JSON.stringify(data) })
  })
  await page.route('**/ready', route => route.fulfill({ contentType: 'application/json', body: JSON.stringify({ available_modes: ['live'], components: [] }) }))
  await page.goto('http://127.0.0.1:8765')
  await page.getByRole('button', { name: '科研图谱', exact: true }).click()
  await page.waitForURL('**/#/knowledge')
  await page.getByRole('button', { name: '更新图谱', exact: true }).click()
  await page.waitForURL('**/#/knowledge/build')
  await page.getByLabel('抽取重点', { exact: true }).fill('保留草稿')
  await page.goBack(); await page.getByRole('heading', { name: '科研图谱', level: 2, exact: true }).waitFor()
  await page.goForward(); await page.getByRole('heading', { name: '更新图谱', exact: true }).waitFor()
  check(await page.getByLabel('抽取重点', { exact: true }).inputValue() === '保留草稿', 'Internal history remounted form')
  await page.reload(); await page.getByRole('heading', { name: '更新图谱', exact: true }).waitFor()
  await page.getByRole('button', { name: '文献库', exact: true }).click()
  await page.getByText('Alpha Paper', { exact: true }).first().click()
  await page.waitForURL('**/#/library?paper=p')
  await page.reload(); await page.getByRole('link', { name: '打开PDF', exact: true }).waitFor()
  await page.getByRole('button', { name: 'First chat', exact: true }).click()
  await page.waitForURL('**/#/chat?conversation=abc')
  await page.getByRole('button', { name: 'Second chat', exact: true }).click()
  await page.waitForURL('**/#/chat?conversation=def')
  await page.goBack()
  await page.waitForFunction(() => document.querySelector('.history-item .nav-item[aria-current="page"]')?.textContent?.includes('First chat'))
  await page.reload()
  await page.waitForFunction(() => document.querySelector('.history-item .nav-item[aria-current="page"]')?.textContent?.includes('First chat'))
  await page.getByRole('button', { name: '科研图谱', exact: true }).click()
  const order = await page.locator('.graph-actions > button').evaluateAll(buttons => buttons.map(b => b.getAttribute('aria-label') || b.textContent.trim()))
  check(order.join('|') === '刷新图谱|构建记录|更新图谱|清除图谱', 'Unsafe graph action order')
  await page.evaluate(() => { window.confirm = () => false })
  await page.getByRole('button', { name: '清除图谱', exact: true }).click()
  check(cleared === 0, 'Cancel cleared graph')
  await page.evaluate(() => { window.confirm = () => true })
  const clearedResponse = page.waitForResponse(response => response.url().endsWith('/knowledge/graph'))
  await page.getByRole('button', { name: '清除图谱', exact: true }).click()
  await clearedResponse
  check(cleared === 1, 'Clear did not run exactly once')
  return { pages: true, backForward: true, reload: true, paperAndChatIds: true, keptForm: true, clearConfirmation: true, actionOrder: true }
}
