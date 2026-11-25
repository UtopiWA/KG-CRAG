import assert from 'node:assert/strict'
import { test } from 'node:test'
import { apiRequest, postQuery, RequestError } from './api.ts'

test('查询仅提交当前问题，回放忽略 Web，实时忽略回放案例', async (context) => {
  const bodies: unknown[] = []
  context.mock.method(globalThis, 'fetch', async (path: string, options: RequestInit) => {
    assert.equal(path, '/v1/queries')
    assert.equal(options.method, 'POST')
    bodies.push(JSON.parse(String(options.body)))
    return Response.json({ mode: 'replay' })
  })
  const base = { question: '  问题一 ', allow_web: true, include_trace: true, replay_case_id: 'sufficient' } as const
  const signal = new AbortController().signal
  await postQuery({ ...base, mode: 'replay' }, signal)
  await postQuery({ ...base, mode: 'live', question: '问题二' }, signal)
  assert.deepEqual(bodies, [
    { question: '问题一', mode: 'replay', replay_case_id: 'sufficient', allow_web: false, include_trace: true },
    { question: '问题二', mode: 'live', allow_web: true, include_trace: true },
  ])
})

test('错误信封映射为可供显示的安全错误', async (context) => {
  context.mock.method(globalThis, 'fetch', async () => Response.json({
    schema_version: 'v1', request_id: 'request-one',
    error: { code: 'dependency_unavailable', message: '依赖未就绪。', retryable: true },
  }, { status: 503 }))
  await assert.rejects(apiRequest('/ready'), (error: unknown) =>
    error instanceof RequestError && error.requestId === 'request-one'
    && error.retryable && error.code === 'dependency_unavailable'
  )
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
