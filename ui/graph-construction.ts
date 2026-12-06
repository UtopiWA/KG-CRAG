import { apiRequest } from './api.ts'
import type { BuildReport } from './knowledge.ts'

export interface ConstructionOptions {
  paper_ids: string[] | null
  windows_per_paper: number | null
  paper_limits: Record<string, number>
  window_tokens: number
  sections: string[]
  include_appendix: boolean
  focus: string
  extra_passes: number
  review: 'standard' | 'full'
}
export interface ConstructionEstimate {
  preview_id: string
  estimate: { low: number; high: number }
  windows: number
  papers: { paper_id: string; title: string; windows: number }[]
  hard_limit: number
  test_target: number
}
export interface ConstructionDraft extends BuildReport {
  remaining_estimate?: { low: number; high: number }
  revision: number
  phase: string
  feedback: string
  approved: boolean
  error: string
  options: ConstructionOptions
  estimate: { low: number; high: number }
  schema?: {
    entities: { kind: string; description: string }[]
    relations: { relation: string; description: string; sources: string[]; targets: string[] }[]
  } | null
  samples: { paper_id: string; title: string; page: number | null; claims: {
    subject: { name: string; kind: string }; object: { name: string; kind: string }
    relation: string; quote: string; page: number | null; qualifiers: Record<string, string>
  }[] }[]
}
export function constructionSamplesReady(draft: ConstructionDraft | undefined, busy: boolean): boolean {
  return !!draft?.schema && !busy && !draft.budget.running && (draft.approved || draft.phase === 'review')
}
export function constructionSpent(draft: ConstructionDraft | undefined): number {
  return draft ? (draft.budget.settled_tokens ?? draft.budget.accounted_tokens) + (draft.budget.uncertain_tokens ?? 0) : 0
}
export const sectionLabels: Record<string, string> = { overview: '摘要与引言', method: '方法', experiment: '实验与结果', limitation: '讨论与局限', table: '表格与图注', other: '其他正文' }
export const kindLabels: Record<string, string> = { Paper: '论文', Author: '作者', Method: '方法', Model: '模型', Dataset: '数据集', Task: '任务', Metric: '指标', Component: '组件', Benchmark: '基准', Experiment: '实验', Result: '结果', Limitation: '局限', Property: '特征' }
export const constructionPhases: Record<string, string> = { draft: '待试抽取', sampling: '正在试抽取', review: '待确认样本', building: '正在构建', paused: '已暂停', completed: '构建完成', completed_with_errors: '部分未完成' }
export function defaultConstructionOptions(): ConstructionOptions {
  return { paper_ids: null, windows_per_paper: 8, paper_limits: {}, window_tokens: 1000, sections: Object.keys(sectionLabels), include_appendix: false, focus: '', extra_passes: 0, review: 'full' }
}
const root = '/v1/knowledge/construction'
function post<T>(path: string, body: unknown) { return apiRequest<T>(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }, 30000) }
export const constructionOptions = () => apiRequest<{ papers: { paper_id: string; title: string }[]; hard_limit: number; test_target: number }>(`${root}/options`)
export const estimateConstruction = (options: ConstructionOptions) => post<ConstructionEstimate>(`${root}/estimate`, options)
export const createConstruction = (options: ConstructionOptions, previewId: string) => post<ConstructionDraft>(root, { options, preview_id: previewId })
export const constructionDetail = (id: string) => apiRequest<ConstructionDraft>(`${root}/${encodeURIComponent(id)}`)
export const sampleConstruction = (id: string, feedback: string | null) => post<ConstructionDraft>(`${root}/${encodeURIComponent(id)}/sample`, { feedback })
export const approveConstruction = (id: string, revision: number) => post<ConstructionDraft>(`${root}/${encodeURIComponent(id)}/approve`, { revision })
