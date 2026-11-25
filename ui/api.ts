export type Mode = 'live' | 'replay'
export type ReplayCase = 'sufficient' | 'corrected-gap' | 'conservative-stop'

export interface QueryInput {
  question: string
  mode: Mode
  replay_case_id?: ReplayCase
  allow_web: boolean
  include_trace: boolean
}

export interface Citation {
  citation_id: string
  evidence_id: string
  title: string
  source_channels: ('internal' | 'dense' | 'sparse' | 'graph' | 'web')[]
  paper_id: string | null
  section: string | null
  page: number | null
  url: string | null
  external: boolean
}

export interface QueryResult {
  mode: Mode
  request_id: string
  trace_id: string
  answer: string
  citations: Citation[]
  retrieval_path: string[]
  facets: {
    facet_id: string
    label: string
    status: 'covered' | 'missing' | 'conflicting'
    reason: string | null
    evidence_ids: string[]
  }[]
  actions: {
    sequence: number
    action: string
    reason: string
    status: string
    target_facet_ids: string[]
  }[]
  budget: {
    elapsed_ms: number
    tool_calls: number
    model_calls: number
    web_calls: number
    input_tokens: number
    output_tokens: number
    token_usage_source: 'none' | 'actual' | 'estimated' | 'mixed'
  }
  stop_reason: string
  replay_fixture_version: string | null
  replay_notice: string | null
}

export interface Readiness {
  available_modes: Mode[]
  components: { component: string; status: 'ready' | 'warming' | 'degraded' | 'disabled' }[]
}

export interface Trace {
  trace_id: string
  truncated: boolean
  events: {
    sequence: number
    phase: string
    event: string
    details: Record<string, string | number | boolean | null>
  }[]
}

export class RequestError extends Error {
  readonly code: string
  readonly requestId?: string
  readonly retryable: boolean

  constructor(
    message: string,
    code: string,
    requestId?: string,
    retryable = false,
  ) {
    super(message)
    this.code = code
    this.requestId = requestId
    this.retryable = retryable
  }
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
    const payload = await response.json().catch(() => null)
    if (response.ok && payload && typeof payload === 'object' && !Array.isArray(payload)) {
      return payload as T
    }
    const error = payload?.schema_version === 'v1' ? payload.error : null
    throw new RequestError(
      typeof error?.message === 'string' ? error.message : '服务返回了无法读取的结果。',
      typeof error?.code === 'string' ? error.code : 'invalid_response',
      typeof payload?.request_id === 'string' ? payload.request_id : undefined,
      typeof error?.retryable === 'boolean' ? error.retryable : response.status >= 500,
    )
  } catch (error) {
    if (init.signal?.aborted || error instanceof RequestError) throw error
    if (deadline.aborted) throw new RequestError('请求超时，请稍后重试。', 'timeout', undefined, true)
    throw new RequestError('暂时无法连接服务。', 'unavailable', undefined, true)
  }
}

export function postQuery(input: QueryInput, signal: AbortSignal) {
  const { question, mode, replay_case_id, allow_web, include_trace } = input
  const body: QueryInput = {
    question: question.trim(),
    mode,
    allow_web: mode === 'live' && allow_web,
    include_trace,
  }
  if (mode === 'replay' && replay_case_id) body.replay_case_id = replay_case_id
  return apiRequest<QueryResult>('/v1/queries', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
    signal,
  })
}

export function fetchReadiness() {
  return apiRequest<Readiness>('/ready', {}, 5000)
}

export function fetchTrace(traceId: string, signal: AbortSignal) {
  return apiRequest<Trace>(`/v1/traces/${encodeURIComponent(traceId)}`, { signal }, 8000)
}
