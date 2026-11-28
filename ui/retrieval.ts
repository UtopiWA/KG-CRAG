import type { QueryResult, RetrievalStep } from './api.ts'

export function retrievalSteps(result: QueryResult): RetrievalStep[] {
  if (result.retrieval_steps?.length) return result.retrieval_steps
  // 旧历史不能从最终来源列表推测初检，也不能从动作名猜实际工具渠道。
  return result.actions.map(action => ({
    sequence: action.sequence, phase: 'supplemental', action: action.action,
    status: action.status, target_facet_ids: action.target_facet_ids, queries: [],
    reason: action.reason === 'duplicate_query_skipped' ? action.reason : 'legacy_query_record',
  }))
}
