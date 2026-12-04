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
  revision?: string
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
  subject_id: string
  subject_kind: string
  object: string
  object_id: string
  object_kind: string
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
export function listGraphRelations(q: string, paperId: string, page = 1, relation = '', signal?: AbortSignal) {
  const params = new URLSearchParams({ q: q.trim(), paper_id: paperId, limit: '10', offset: String((page - 1) * 10) })
  if (relation) params.set('relation', relation)
  return apiRequest<{ relations: GraphRelation[]; total: number }>(`/v1/knowledge/relations?${params}`, { signal })
}
export const loadGraphOverview = (signal?: AbortSignal) => apiRequest<GraphOverview>('/v1/knowledge/overview', { signal })
export const controlGraph = (id: string, action: 'stop' | 'resume') => apiRequest<GraphCampaign>(`/v1/knowledge/campaigns/${encodeURIComponent(id)}/${action}`, { method: 'POST' })

export interface GraphNode { id: string; name: string; kind: string }
export interface Neighborhood { nodes: GraphNode[]; relations: GraphRelation[]; truncated: boolean }
export interface BuildPreview { preview_id: string; papers: number; windows: number; reused_windows: number; new_windows: number; estimated_tokens: number; budget_tokens: number }
export interface BuildReport {
  id: string; created: number; state: string; depth: string; planned_windows: number; planned_papers: number
  budget: GraphCampaign
  report: { paper_id: string; title: string; status: string; windows: number; completed_windows: number; reused_windows: number; claims: number; reason: string }[]
}
export const buildStateLabels: Record<string, string> = { pending: '等待处理', running: '正在构建', paused: '已暂停', completed: '已完成', completed_with_errors: '部分未完成', empty: '未提取到关系', skipped: '已跳过', failed: '未完成' }
export function graphNeighborhood(q: string, paperId: string, relation = '', nodeId = '', signal?: AbortSignal) {
  const params = new URLSearchParams({ q, paper_id: paperId, node_id: nodeId })
  if (relation) params.set('relation', relation)
  return apiRequest<Neighborhood>(`/v1/knowledge/neighborhood?${params}`, { signal })
}
export function previewGraphBuild(depth: string, budget: number) { return apiRequest<BuildPreview>('/v1/knowledge/builds/preview', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ depth, budget_tokens: budget }) }) }
export function startGraphBuild(depth: string, budget: number, previewId: string) { return apiRequest<BuildReport | { no_work: true }>('/v1/knowledge/builds', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ depth, budget_tokens: budget, preview_id: previewId }) }) }
export const graphBuildHistory = (page = 1) => apiRequest<{ items: BuildReport[]; total: number }>(`/v1/knowledge/builds?limit=10&offset=${(page - 1) * 10}`)
export const graphBuildDetail = (id: string) => apiRequest<BuildReport>(`/v1/knowledge/builds/${encodeURIComponent(id)}`)
export const resumeGraphBuild = (id: string) => apiRequest<BuildReport>(`/v1/knowledge/builds/${encodeURIComponent(id)}/resume`, { method: 'POST' })
export function matchPapers<T extends { title: string }>(papers: T[], input: string): T[] {
  const terms = input.normalize('NFKC').toLocaleLowerCase().trim().split(/\s+/).filter(Boolean)
  return papers.filter(p => terms.every(term => p.title.normalize('NFKC').toLocaleLowerCase().includes(term)))
}
export function graphPositions(nodes: GraphNode[], relations: GraphRelation[], focus = '') {
  const degrees = new Map<string, number>()
  for (const r of relations) for (const id of [r.subject_id, r.object_id]) degrees.set(id, (degrees.get(id) ?? 0) + 1)
  const ordered = [...nodes].sort((a, b) => Number(b.id === focus) - Number(a.id === focus) || (degrees.get(b.id) ?? 0) - (degrees.get(a.id) ?? 0) || a.id.localeCompare(b.id))
  return ordered.map((node, i) => {
    const ring = Math.ceil(i / 12), angle = ((i - 1) % 12) * Math.PI / 6 - Math.PI / 2
    return { ...node, x: i ? Math.cos(angle) * ring * 210 : 0, y: i ? Math.sin(angle) * ring * 210 : 0 }
  })
}
