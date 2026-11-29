<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ArrowUpRight, BookOpenText, FileText, Globe2, X } from 'lucide-vue-next'
import type { QueryResult } from './api'
import { actionLabel, budgetLimitLabel, endingLabel, failureLabel, reasonLabel, sourceLabel, statusLabel, validationLabel } from './diagnostics'
import { citationGroups, citationHref, citationPosition } from './reading'
import { retrievalSteps } from './retrieval'

const props = defineProps<{
  result: QueryResult
  selectedCitation?: string
}>()
const emit = defineEmits<{ close: [] }>()
const tab = ref<'citations' | 'details'>('citations')
const facetState = { covered: '有证据', missing: '缺少证据', conflicting: '证据冲突' }
const facetLabels = computed(() => new Map(props.result.facets.map(facet => [facet.facet_id, facet.label])))
const stages = computed(() => {
  const steps = retrievalSteps(props.result)
  return [
    { title: '首次查询', phase: 'initial', steps: steps.filter(step => step.phase === 'initial') },
    { title: '补查', phase: 'supplemental', steps: steps.filter(step => step.phase === 'supplemental') },
  ]
})
const groups = computed(() => citationGroups(props.result.citations))
const invalidPapers = ref(new Set<string>())
watch(() => props.result.citations, async (citations, _, onCleanup) => {
  const controller = new AbortController()
  onCleanup(() => controller.abort())
  invalidPapers.value = new Set()
  const ids = [...new Set(citations.filter(item => !item.external && item.paper_id).map(item => item.paper_id!))]
  await Promise.all(ids.map(async paperId => {
    try {
      const query = new URLSearchParams({ paper_id: paperId, citation: 'true' })
      const result = await fetch(`/v1/library/documents/by-id?${query}`, { signal: AbortSignal.any([controller.signal, AbortSignal.timeout(5000)]) })
      if (!controller.signal.aborted && result.status === 410) invalidPapers.value = new Set([...invalidPapers.value, paperId])
    } catch { /* 网络故障不等同于引用失效。 */ }
  }))
}, { immediate: true })
watch(() => props.selectedCitation, () => { tab.value = 'citations' })

function targets(ids: string[]) {
  return ids.map(id => facetLabels.value.get(id)).filter(Boolean).join('、')
}
</script>

<template>
  <aside class="evidence-panel" tabindex="-1" aria-label="问答证据" @keydown.esc="emit('close')">
    <header class="evidence-header">
      <div><BookOpenText :size="19" /> <h2>证据与过程</h2></div>
      <button class="icon-button" type="button" aria-label="关闭证据侧栏" @click="emit('close')"><X :size="19" /></button>
    </header>
    <div class="evidence-tabs" role="group" aria-label="证据视图">
      <button :aria-pressed="tab === 'citations'" @click="tab = 'citations'">引用 <span>{{ result.citations.length }}</span></button>
      <button :aria-pressed="tab === 'details'" @click="tab = 'details'">检索过程</button>
    </div>
    <section v-if="tab === 'citations'" class="evidence-body">
      <p v-if="!result.citations.length" class="muted">本轮没有可引用的证据。</p>
      <section v-for="group in groups" :key="group.key" class="evidence-citation-group">
        <h3>{{ group.title }}</h3>
        <article v-for="item in group.citations" :key="item.citation_id" class="citation-card" :class="{ selected: selectedCitation === item.citation_id }">
          <div class="citation-heading">
            <span class="citation-icon"><component :is="item.external ? Globe2 : FileText" :size="16" /></span>
            <strong>{{ item.display_id }}</strong>
            <span v-if="citationPosition(item)" class="muted">{{ citationPosition(item) }}</span>
          </div>
          <blockquote v-if="item.excerpt" class="citation-excerpt">{{ item.excerpt }}</blockquote>
          <div class="tags"><span v-for="channel in item.source_channels" :key="channel">{{ sourceLabel(channel) }}</span></div>
          <span v-if="item.paper_id && invalidPapers.has(item.paper_id)" class="citation-invalid">引用失效 · 文献或索引已删除</span>
          <a v-else-if="citationHref(item)" :href="citationHref(item)" target="_blank" rel="noopener noreferrer">
            {{ item.external ? '在新标签页打开网页' : '在新标签页打开 PDF' }} <ArrowUpRight :size="14" />
          </a>
          <p v-else class="muted">此引用没有可打开的原文链接。</p>
        </article>
      </section>
    </section>
    <section v-else class="evidence-body diagnostic">
      <section v-for="stage in stages" :key="stage.phase" class="process-stage">
        <h3>{{ stage.title }}</h3>
        <ol v-if="stage.steps.length" class="action-list">
          <li v-for="step in stage.steps" :key="step.sequence">
            <strong>{{ step.phase === 'initial' ? '本地查询' : actionLabel(step.action) }}</strong> · {{ statusLabel(step.status) }}
            <p v-if="targets(step.target_facet_ids)" class="muted">查询目标 · {{ targets(step.target_facet_ids) }}</p>
            <div v-for="(query, index) in step.queries" :key="index" class="executed-query">
              <p><strong>{{ sourceLabel(query.channel) }}</strong> · {{ statusLabel(query.status) }}<template v-if="query.result_count != null"> · 候选 {{ query.result_count }} 项</template></p>
              <p v-if="query.query" class="query-text">{{ query.query }}</p>
              <p v-else class="muted">未记录实际查询输入。</p>
              <p v-if="query.truncated" class="muted">查询内容已截断，最多记录 2000 字符。</p>
            </div>
            <p v-if="!step.queries.length && !step.reason" class="muted">此记录没有实际渠道与查询内容。</p>
            <p v-if="step.reason && reasonLabel(step.reason)" class="muted">{{ reasonLabel(step.reason) }}</p>
          </li>
        </ol>
        <p v-else class="muted">{{ stage.phase === 'initial' ? '此记录未保存首次查询的实际输入；新版新提问会记录。' : '本轮没有记录补查动作。' }}</p>
      </section>
      <section class="process-stage">
      <h3>结果</h3>
      <p class="diagnostic-ending">{{ endingLabel(result.stop_reason) }}</p>
      <p v-if="result.failure_category && failureLabel(result.failure_category)" class="muted">{{ failureLabel(result.failure_category) }}</p>
      <template v-for="code in result.validation_codes ?? []" :key="code">
        <p v-if="validationLabel(code)" class="muted">{{ validationLabel(code) }}</p>
      </template>
      <p v-for="dimension in result.budget.exhausted_dimensions" :key="dimension" class="muted">{{ budgetLimitLabel(dimension) }}</p>
      <h4>回答要点覆盖</h4>
      <p class="muted">以下是回答需要覆盖的要点及最终证据状态，不是检索输入。</p>
      <p v-if="!result.facets.length" class="muted">暂无回答要点的覆盖记录。</p>
      <ul class="facet-list">
        <li v-for="facet in result.facets" :key="facet.facet_id">
          <span>{{ facet.label }}</span>
          <small :data-status="facet.status">{{ facetState[facet.status] }}</small>
          <p v-if="facet.reason && reasonLabel(facet.reason)" class="muted">{{ reasonLabel(facet.reason) }}</p>
        </li>
      </ul>
      <p class="muted">
        {{ (result.budget.elapsed_ms / 1000).toFixed(1) }} 秒 · 模型调用 {{ result.budget.model_calls }} 次
        <template v-if="result.budget.token_usage_source !== 'none'">
          · {{ result.budget.token_usage_source === 'actual' ? '' : '约 ' }}{{ result.budget.input_tokens + result.budget.output_tokens }} Token
        </template>
      </p>
      </section>
    </section>
  </aside>
</template>
