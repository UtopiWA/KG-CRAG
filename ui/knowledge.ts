import { apiRequest } from './api.ts'

export interface GraphCampaign {
  campaign_id: string
  running: boolean
  stop_requested: boolean
  limit_tokens: number
  accounted_tokens: number
  remaining_tokens: number
  calls: number
  planned_papers: number
  planned_windows: number
  completed_windows: number
  published_papers: number
  tasks: Record<string, number>
}
export interface GraphOverview {
  indexed_papers: number
  covered_papers: number
  claims: number
  windows: number
  message: string
  papers: { paper_id: string; title: string; active: boolean; claims: number; windows: number; overview: string }[]
  campaigns: GraphCampaign[]
}
export interface GraphRelation {
  claim_id: string
  paper_id: string
  title: string
  subject: string
  object: string
  relation: string
  quote: string
  qualifiers: Record<string, string>
  verified: boolean
  page: number | null
  url: string
}
export const relationLabels: Record<string, string> = {
  PROPOSES: '提出', USES_MODEL: '使用模型', USES_COMPONENT: '使用组件', EVALUATED_ON: '评估于',
  ADDRESSES_TASK: '面向任务', REPORTS_RESULT: '报告结果', HAS_LIMITATION: '存在局限',
  HAS_PROPERTY: '具有特征', EXTENDS: '扩展', COMPARES_WITH: '比较', CITES: '引用',
}
export function graphProgress(campaign: GraphCampaign): number {
  return Math.min(100, Math.round(campaign.completed_windows / Math.max(1, campaign.planned_windows) * 100))
}
export function listGraphRelations(q: string, paperId: string, signal?: AbortSignal) {
  const params = new URLSearchParams({ q: q.trim(), paper_id: paperId, limit: '30' })
  return apiRequest<{ relations: GraphRelation[]; limit: number }>(`/v1/knowledge/relations?${params}`, { signal })
}
export const loadGraphOverview = (signal?: AbortSignal) => apiRequest<GraphOverview>('/v1/knowledge/overview', { signal })
export const controlGraph = (id: string, action: 'stop' | 'resume') => apiRequest<GraphCampaign>(`/v1/knowledge/campaigns/${encodeURIComponent(id)}/${action}`, { method: 'POST' })
