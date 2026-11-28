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
  attempted: '已发起，结果未完整记录',
}
const reasons = {
  duplicate_query_skipped: '查询已执行过，本轮跳过重复检索。',
  legacy_query_record: '旧记录只有补查摘要，没有保存完整的实际查询渠道与输入。',
  graph_entity_missing: '没有唯一匹配的已知图实体，未执行图查询。',
  retrieval_failed: '检索服务未能完成本次查询。',
  no_results: '本次查询未返回可用证据。',
  blocking_conflict: '已有证据相互冲突。', threshold_met: '已找到足够的内部来源。',
  insufficient_internal_sources: '符合要求的内部来源不足。', external_coverage: '外部来源提供了补充证据。',
  internal_knowledge_missing: '文献库缺少回答此要点所需的证据。',
  web_supported: '网页来源为所问要点提供了补充证据。',
  web_no_support: '未找到能支持所问要点的网页证据。',
  web_search_failed: '网页搜索未能完成。',
  web_evidence_assessment_failed: '网页已返回，但来源评估未能完成。',
  answer_validation_failed: '检索找到了候选材料，但对应回答尚未通过最终核查。',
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

export function failureLabel(code: string): string {
  const labels: Record<string, string> = {
    provider_request: '回答模型服务调用未完成。',
    invalid_json: '模型返回的回答格式无法解析。',
    invalid_schema: '模型返回的字段未符合回答格式。',
    duplicate_identifier: '回答中出现重复标识。',
    unknown_citation: '回答引用了本轮不存在的来源。',
    unknown_facet: '回答绑定了本轮不存在的要点。',
    unsupported_facet_binding: '引用未能支持回答所绑定的要点。',
    response_too_large: '模型返回的回答超过长度上限。',
    too_many_claims: '模型返回的结论数量超过上限。',
    internal_validation: '回答未通过内部校验。',
  }
  return label(labels, code, '')
}

export function validationLabel(code: string): string {
  const labels: Record<string, string> = {
    source_mismatch: '回答引用的来源与所问对象或内容不匹配。',
    unsupported: '引用原文未能充分支持生成的结论。',
    wrong_attribution: '回答中的结论存在归因问题。',
    facet_mismatch: '回答偏离了所问的对象或方面。',
    incomplete: '回答尚未覆盖全部必需要点。',
    critic_failed: '最终核查未能完成。',
    abstention: '回答未从已有证据中形成所需结论。',
    blocking_conflict: '引用证据存在尚未解决的冲突。',
    uncited_number: '回答中的数值缺少有效引用。',
  }
  return label(labels, code, '')
}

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
