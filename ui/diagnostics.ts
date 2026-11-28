const sources = {
  internal: '本地文献', dense: '语义检索', sparse: '关键词检索', hybrid: '语义与关键词联合检索',
  graph: '知识图谱检索', web: '外部网页',
}
const actions = {
  dense: '用语义补查', sparse: '用关键词补查', hybrid: '结合语义和关键词补查', graph: '用知识图谱补查',
  rewrite: '改写问题后补查', decompose: '拆分问题后补查', adjust: '调整检索范围',
  reretrieve: '重新检索', web_search: '补查外部网页',
}
const statuses = {
  succeeded: '已完成', skipped: '已跳过', empty: '未找到证据', failed: '执行失败', cache_hit: '复用已有结果',
}
const reasons = {
  duplicate_query_skipped: '查询已执行过，本轮跳过重复检索。',
  blocking_conflict: '已有证据相互冲突。', threshold_met: '已找到足够的内部来源。',
  insufficient_internal_sources: '符合要求的内部来源不足。', external_coverage: '外部来源提供了补充证据。',
  internal_knowledge_missing: '文献库缺少回答此要点所需的证据。',
  '工作流选择的有界纠错动作': '针对证据缺口进行补查。',
}
const endings = {
  accepted: '证据通过检查，给出回答。',
  conservative: '证据或验证结果不足，给出有限答复。',
  generation_failed: '回答生成失败。', critic_failed: '回答验证失败。', search_failed: '补查失败。',
  budget_exhausted: '本轮剩余预算不足以继续处理。',
  execution_failed: '处理过程中发生错误。',
}

function label(labels: Record<string, string>, code: string, fallback: string): string {
  return Object.hasOwn(labels, code) ? labels[code] : fallback
}

export const sourceLabel = (code: string) => label(sources, code, '其他来源')
export const actionLabel = (code: string) => label(actions, code, '其他补查操作')
export const statusLabel = (code: string) => label(statuses, code, '状态待确认')
export const reasonLabel = (code: string) => label(reasons, code, '')
export const endingLabel = (code: string) => label(endings, code, '本轮已结束。')

export function budgetLimitLabel(dimension: string): string {
  const labels: Record<string, string> = {
    combined_tokens: '本轮输入与输出的合计额度不足',
    input_tokens: '本轮输入额度不足', output_tokens: '本轮输出额度不足',
    context_chars: '回答上下文容量不足', latency_ms: '本轮处理时限已到',
    answer_calls: '已达到回答重试次数上限', critic_calls: '已达到核查次数上限',
    web_calls: '已达到联网补查次数上限', reflection_rounds: '已达到补救次数上限',
    external_context_chars: '外部证据容量不足', web_results: '已达到网页结果数量上限',
  }
  return label(labels, dimension, '本轮可用额度不足')
}
