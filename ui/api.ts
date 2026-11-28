import { presentAnswer } from './presentation.ts'

export interface QueryInput {
  question: string
  conversation_id?: string
  research_depth?: 'quick' | 'standard' | 'deep'
  allow_web: boolean
}

export interface Citation {
  citation_id: string
  evidence_id: string
  title: string
  source_channels: ('internal' | 'dense' | 'sparse' | 'graph' | 'web')[]
  paper_id: string | null
  section: string | null
  page: number | null
  excerpt?: string | null
  highlight_text?: string | null
  url: string | null
  external: boolean
}

export interface RetrievalQuery {
  channel: string
  query: string | null
  status: string
  result_count?: number | null
  truncated?: boolean
}

export interface RetrievalStep {
  sequence: number
  phase: 'initial' | 'supplemental'
  action: string
  status: string
  queries: RetrievalQuery[]
  target_facet_ids: string[]
  reason?: string | null
}

export interface QueryResult {
  answer: string
  citations: Citation[]
  retrieval_path: string[]
  retrieval_steps?: RetrievalStep[]
  facets: {
    facet_id: string
    label: string
    status: 'covered' | 'missing' | 'conflicting'
    reason: string | null
  }[]
  actions: {
    sequence: number
    action: string
    reason: string
    status: string
    target_facet_ids: string[]
    dense_query?: string | null
    sparse_query?: string | null
    web_query?: string | null
    result_count?: number | null
    matched_facet_count?: number | null
  }[]
  budget: {
    elapsed_ms: number
    model_calls: number
    input_tokens: number
    output_tokens: number
    token_usage_source: 'none' | 'actual' | 'estimated' | 'mixed'
    exhausted_dimensions?: string[]
  }
  stop_reason: string
  failure_category?: string | null
  validation_codes?: string[]
}

export interface Readiness {
  available_modes: string[]
  components: { component: string; status: 'ready' | 'warming' | 'degraded' | 'disabled' }[]
}

export interface ConversationSummary {
  conversation_id: string
  title: string
  updated_at: string
  running?: boolean
}

export interface ConversationDetail extends ConversationSummary {
  turns: {
    turn_id: string
    question: string
    started_at?: string | null
    status: 'running' | 'completed' | 'clarification' | 'failed' | 'cancelled'
    result: QueryResult | null
    error_code: string | null
    retryable: boolean
  }[]
}

export class RequestError extends Error {
  readonly code: string
  readonly retryable: boolean

  constructor(
    message: string,
    code: string,
    retryable = false,
  ) {
    super(message)
    this.code = code
    this.retryable = retryable
  }
}

const errorMessages = {
  validation_error: '提交的内容未通过校验，请检查后重试。',
  not_found: '找不到所需内容。',
  conflict: '当前状态无法完成此操作，请刷新后重试。',
  dependency_unavailable: '所需服务暂未就绪，请稍后重试。',
  budget_stopped: '已达到本次操作的资源上限。',
  timeout: '请求超时，请稍后重试。',
  cancelled: '本次请求已取消。',
}

export function describeError(code: string): string {
  return Object.hasOwn(errorMessages, code)
    ? errorMessages[code as keyof typeof errorMessages]
    : '操作未完成，请稍后重试。'
}

export async function apiRequest<T>(
  path: string,
  init: RequestInit = {},
  timeout = 125_000,
): Promise<T> {
  const deadline = AbortSignal.timeout(timeout)
  const signal = init.signal ? AbortSignal.any([init.signal, deadline]) : deadline
  try {
    const response = await fetch(path, { ...init, signal })
    if (response.status === 204) return undefined as T
    const payload = await response.json().catch(() => null)
    if (response.ok && payload && typeof payload === 'object' && !Array.isArray(payload)) {
      return payload as T
    }
    const error = payload?.schema_version === 'v1' ? payload.error : null
    const code = typeof error?.code === 'string' ? error.code : 'invalid_response'
    throw new RequestError(
      response.status === 413 ? '提交的内容超过大小限制。' : describeError(code),
      code,
      typeof error?.retryable === 'boolean' ? error.retryable : response.status >= 500,
    )
  } catch (error) {
    if (init.signal?.aborted || error instanceof RequestError) throw error
    if (deadline.aborted) throw new RequestError(errorMessages.timeout, 'timeout', true)
    throw new RequestError('暂时无法连接服务。', 'unavailable', true)
  }
}

export type QueryUpdate =
  | { type: 'stage'; stage: 'preparing' | 'retrieving' | 'answering' | 'checking' }
  | { type: 'answer'; result: QueryResult; text: string }

async function readQueryStream(
  init: RequestInit, signal: AbortSignal, update: (event: QueryUpdate) => void,
): Promise<QueryResult> {
  const deadline = AbortSignal.timeout(125_000)
  const invalid = () => new RequestError('问答连接提前结束，请稍后重试。', 'invalid_response', true)
  try {
    const response = await fetch('/v1/queries/stream', {
      ...init, signal: AbortSignal.any([signal, deadline]),
    })
    if (!response.ok) {
      const payload = await response.json().catch(() => null)
      const error = payload?.schema_version === 'v1' ? payload.error : null
      const code = typeof error?.code === 'string' ? error.code : 'invalid_response'
      throw new RequestError(describeError(code), code, error?.retryable === true || response.status >= 500)
    }
    if (!response.body) throw invalid()
    const reader = response.body.pipeThrough(new TextDecoderStream()).getReader()
    let pending = ''
    try {
      while (true) {
        const { done, value } = await reader.read()
        if (done) break
        const lines = (pending + value).split('\n')
        pending = lines.pop() ?? ''
        if (pending.length > 512_000) throw invalid()
        for (const line of lines) {
          if (!line) continue
          if (line.length > 512_000) throw invalid()
          const event = JSON.parse(line)
          if (!event || typeof event !== 'object') throw invalid()
          if (event.type === 'result' && typeof event.result?.answer === 'string') return event.result
          if (event.type === 'error' && typeof event.code === 'string') {
            throw new RequestError(describeError(event.code), event.code, event.retryable === true)
          }
          if (event.type === 'stage' && ['preparing', 'retrieving', 'answering', 'checking'].includes(event.stage)) update(event)
        }
      }
      throw invalid()
    } finally {
      await reader.cancel().catch(() => {})
      reader.releaseLock()
    }
  } catch (error) {
    if (signal.aborted || error instanceof RequestError) throw error
    if (deadline.aborted) throw new RequestError(errorMessages.timeout, 'timeout', true)
    if (error instanceof SyntaxError) throw invalid()
    throw new RequestError('暂时无法连接服务。', 'unavailable', true)
  }
}

export function postQuery(
  input: QueryInput, signal: AbortSignal, update?: (event: QueryUpdate) => void,
) {
  const body = {
    question: input.question.trim(),
    mode: 'live',
    allow_web: input.allow_web,
    research_depth: input.research_depth ?? 'standard',
    include_trace: false,
    conversation_id: input.conversation_id,
  }
  const init = {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
    signal,
  }
  if (!update) return apiRequest<QueryResult>('/v1/queries', init)
  return readQueryStream(init, signal, update).then(async result => {
    await presentAnswer(result.answer, signal, text => update({ type: 'answer', result, text }))
    return result
  })
}

export function fetchReadiness() {
  return apiRequest<Readiness>('/ready', {}, 5000)
}

const conversationPath = '/v1/conversations'

export function listConversations(query = '') {
  const suffix = query.trim() ? `?${new URLSearchParams({ q: query.trim() })}` : ''
  return apiRequest<{ items: ConversationSummary[]; running_conversation_id?: string | null }>(conversationPath + suffix, {}, 8000)
}

export function renameConversation(id: string, title: string) {
  return apiRequest<ConversationSummary>(`${conversationPath}/${encodeURIComponent(id)}`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ title }),
  }, 8000)
}

export function createConversation(signal: AbortSignal) {
  return apiRequest<ConversationSummary>(conversationPath, { method: 'POST', signal }, 8000)
}

export function getConversation(id: string) {
  return apiRequest<ConversationDetail>(`${conversationPath}/${encodeURIComponent(id)}`, {}, 8000)
}

export function deleteConversation(id: string) {
  return apiRequest<void>(`${conversationPath}/${encodeURIComponent(id)}`, { method: 'DELETE' }, 8000)
}
