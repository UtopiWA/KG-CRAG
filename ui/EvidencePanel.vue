<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ArrowUpRight, BookOpenText, FileText, Globe2, X } from 'lucide-vue-next'
import type { QueryResult } from './api'
import { actionLabel, budgetLimitLabel, endingLabel, failureLabel, reasonLabel, sourceLabel, statusLabel, validationLabel } from './diagnostics'
import { citationGroups, citationHref, citationPosition } from './reading'

const props = defineProps<{
  result: QueryResult
  selectedCitation?: string
}>()
const emit = defineEmits<{ close: [] }>()
const tab = ref<'citations' | 'details'>('citations')
const facetState = { covered: '有证据', missing: '缺少证据', conflicting: '证据冲突' }
const facetLabels = computed(() => new Map(props.result.facets.map(facet => [facet.facet_id, facet.label])))
const sources = computed(() => [...new Set(props.result.retrieval_path)])
const groups = computed(() => citationGroups(props.result.citations))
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
          <a v-if="citationHref(item)" :href="citationHref(item)" target="_blank" rel="noopener noreferrer">
            {{ item.external ? '在新标签页打开网页' : '在新标签页打开 PDF' }} <ArrowUpRight :size="14" />
          </a>
          <p v-else class="muted">此引用没有可打开的原文链接。</p>
        </article>
      </section>
    </section>
    <section v-else class="evidence-body diagnostic">
      <h3>查了哪些来源</h3>
      <ol v-if="result.retrieval_path.length" class="retrieval-sources">
        <li v-for="(item, index) in sources" :key="index">{{ sourceLabel(item) }}</li>
      </ol>
      <p v-else class="muted">本轮没有返回检索来源。</p>
      <h3>哪些要点有证据</h3>
      <p v-if="!result.facets.length" class="muted">暂无覆盖诊断。</p>
      <ul class="facet-list">
        <li v-for="facet in result.facets" :key="facet.facet_id">
          <span>{{ facet.label }}</span>
          <small :data-status="facet.status">{{ facetState[facet.status] }}</small>
          <p v-if="facet.reason && reasonLabel(facet.reason)" class="muted">{{ reasonLabel(facet.reason) }}</p>
        </li>
      </ul>
      <h3>怎样补查</h3>
      <ol v-if="result.actions.length" class="action-list">
        <li v-for="action in result.actions" :key="action.sequence">
          <strong>{{ actionLabel(action.action) }}</strong> · {{ statusLabel(action.status) }}
          <p v-if="targets(action.target_facet_ids)" class="muted">补查要点 · {{ targets(action.target_facet_ids) }}</p>
          <p v-if="action.dense_query" class="muted">语义查询 · {{ action.dense_query }}</p>
          <p v-if="action.sparse_query" class="muted">关键词查询 · {{ action.sparse_query }}</p>
          <p v-if="action.web_query" class="muted">网页查询 · {{ action.web_query }}</p>
          <p v-if="action.result_count != null" class="muted">候选来源 {{ action.result_count }} 项<template v-if="action.matched_facet_count != null"> · 支持 {{ action.matched_facet_count }} 个要点</template></p>
          <p v-if="reasonLabel(action.reason)" class="muted">{{ reasonLabel(action.reason) }}</p>
        </li>
      </ol>
      <p v-else class="muted">本轮没有记录补查动作。</p>
      <h3>为何结束</h3>
      <p class="diagnostic-ending">{{ endingLabel(result.stop_reason) }}</p>
      <p v-if="result.failure_category && failureLabel(result.failure_category)" class="muted">{{ failureLabel(result.failure_category) }}</p>
      <template v-for="code in result.validation_codes ?? []" :key="code">
        <p v-if="validationLabel(code)" class="muted">{{ validationLabel(code) }}</p>
      </template>
      <p v-for="dimension in result.budget.exhausted_dimensions" :key="dimension" class="muted">{{ budgetLimitLabel(dimension) }}</p>
      <p class="muted">
        {{ (result.budget.elapsed_ms / 1000).toFixed(1) }} 秒 · 模型调用 {{ result.budget.model_calls }} 次
        <template v-if="result.budget.token_usage_source !== 'none'">
          · {{ result.budget.token_usage_source === 'actual' ? '' : '约 ' }}{{ result.budget.input_tokens + result.budget.output_tokens }} Token
        </template>
      </p>
    </section>
  </aside>
</template>
