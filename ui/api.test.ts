import assert from 'node:assert/strict'
import { test } from 'node:test'
import { apiRequest, postQuery, RequestError } from './api.ts'

test('查询仅提交当前问题，回放忽略 Web，界面查询不请求 Trace', async (context) => {
  const bodies: unknown[] = []
  context.mock.method(globalThis, 'fetch', async (path: string, options: RequestInit) => {
    assert.equal(path, '/v1/queries')
    assert.equal(options.method, 'POST')
    bodies.push(JSON.parse(String(options.body)))
    return Response.json({ mode: 'replay' })
  })
  const base = { question: '  问题一 ', allow_web: true, replay_case_id: 'sufficient' } as const
  const signal = new AbortController().signal
  await postQuery({ ...base, mode: 'replay' }, signal)
  await postQuery({ ...base, mode: 'live', question: '问题二' }, signal)
  assert.deepEqual(bodies, [
    { question: '问题一', mode: 'replay', replay_case_id: 'sufficient', allow_web: false, include_trace: false },
    { question: '问题二', mode: 'live', allow_web: true, include_trace: false },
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
