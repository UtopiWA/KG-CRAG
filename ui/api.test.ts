import assert from 'node:assert/strict'
import { test } from 'node:test'
import { apiRequest, postQuery, RequestError } from './api.ts'

test('工作台只发实时查询，提交当前问题、会话和网页补查许可', async (context) => {
  const bodies: unknown[] = []
  context.mock.method(globalThis, 'fetch', async (path: string, options: RequestInit) => {
    assert.equal(path, '/v1/queries')
    assert.equal(options.method, 'POST')
    bodies.push(JSON.parse(String(options.body)))
    return Response.json({ mode: 'live' })
  })
  const signal = new AbortController().signal
  await postQuery({ question: '  问题一 ', allow_web: false }, signal)
  await postQuery({ question: '它的局限呢', conversation_id: 'a'.repeat(32), allow_web: true }, signal)
  assert.deepEqual(bodies, [
    { question: '问题一', mode: 'live', allow_web: false, research_depth: 'standard', include_trace: false },
    { question: '它的局限呢', mode: 'live', conversation_id: 'a'.repeat(32), allow_web: true, research_depth: 'standard', include_trace: false },
  ])
})

test('错误只展示固定提示，忽略响应中的原始内容和请求标识', async (context) => {
  context.mock.method(globalThis, 'fetch', async () => Response.json({
    schema_version: 'v1', request_id: 'request-one',
    error: { code: 'dependency_unavailable', message: 'private worker detail', retryable: true },
  }, { status: 503 }))
  await assert.rejects(apiRequest('/ready'), (error: unknown) =>
    error instanceof RequestError && !('requestId' in error) && error.retryable
    && error.code === 'dependency_unavailable' && error.message === '所需服务暂未就绪，请稍后重试。'
  )
})

test('忽略旧服务草稿，只渐进交付最终核查正文', async (context) => {
  const encoder = new TextEncoder()
  const segments = [
    '{"type":"stage","stage":"ret',
    'rieving"}\n{"type":"delta","text":"论',
    '文"}\n{"type":"result","result":{"answer":"论文"}}\n',
  ]
  context.mock.method(globalThis, 'fetch', async (path: string) => {
    assert.equal(path, '/v1/queries/stream')
    return new Response(new ReadableStream({
      start(controller) {
        for (const segment of segments) controller.enqueue(encoder.encode(segment))
        controller.close()
      },
    }))
  })
  const events: unknown[] = []
  const result = await postQuery(
    { question: '问题', allow_web: false },
    new AbortController().signal,
    event => events.push(event),
  )
  assert.deepEqual(events, [{ type: 'stage', stage: 'retrieving' }, { type: 'answer', result: {answer:'论文'}, text: '论文' }])
  assert.equal(result.answer, '论文')
  segments.pop()
  await assert.rejects(
    postQuery({ question: '问题', allow_web: false }, new AbortController().signal, () => {}),
    { code: 'invalid_response' },
  )
})

test('未识别的错误码与文件大小限制使用固定提示', async (context) => {
  context.mock.method(globalThis, 'fetch', async (_path: string, _options: RequestInit) => Response.json({
    schema_version: 'v1', error: { code: '__proto__', message: 'untrusted detail' },
  }, { status: 500 }))
  await assert.rejects(apiRequest('/ready'), { message: '操作未完成，请稍后重试。' })
  context.mock.restoreAll()
  context.mock.method(globalThis, 'fetch', async () => new Response(null, { status: 413 }))
  await assert.rejects(apiRequest('/v1/library/documents'), { message: '提交的内容超过大小限制。' })
})

test('超时与用户主动取消保持不同的结果', async (context) => {
  context.mock.method(globalThis, 'fetch', (_path: string, options: RequestInit) =>
    new Promise((_, reject) => {
      const signal = options.signal!
      if (signal.aborted) reject(signal.reason)
      else signal.addEventListener('abort', () => reject(signal.reason), { once: true })
    })
  )
  const controller = new AbortController()
  const stopped = apiRequest('/ready', { signal: controller.signal })
  controller.abort()
  await assert.rejects(stopped, { name: 'AbortError' })
  const keepAlive = setTimeout(() => {}, 100)
  try {
    await assert.rejects(apiRequest('/ready', {}, 5), { code: 'timeout' })
  } finally {
    clearTimeout(keepAlive)
  }
})


test('长定位文本与渠道查询仍可作为有界最终结果读取，超限行拒绝', async context => {
  let text = JSON.stringify({ type: 'result', result: {
    answer: '回答',
    citations: Array.from({length: 20}, () => ({highlight_text: '原'.repeat(8000)})),
    actions: Array.from({length: 20}, () => ({dense_query:'D'.repeat(2000), sparse_query:'S'.repeat(2000)})),
    facets: Array.from({length: 40}, () => ({label:'要'.repeat(300)})),
  }}) + '\n'
  assert.ok(text.length > 250_000)
  context.mock.method(globalThis, 'fetch', async () => new Response(text))
  const result = await postQuery({question:'问题', allow_web:false}, new AbortController().signal, () => {})
  assert.equal(result.citations[0].highlight_text?.length, 8000)
  text = 'x'.repeat(512_001)
  await assert.rejects(postQuery({question:'问题', allow_web:false}, new AbortController().signal, () => {}), {code:'invalid_response'})
})
