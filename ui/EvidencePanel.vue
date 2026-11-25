<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ArrowUpRight, BookOpenText, FileText, Globe2, X } from 'lucide-vue-next'
import type { Citation, QueryResult, Trace } from './api'
import type { ReaderTarget } from './library'

const props = defineProps<{
  result: QueryResult
  trace?: Trace
  traceState: 'off' | 'loading' | 'ready' | 'unavailable'
  selectedCitation?: string
}>()
const emit = defineEmits<{ close: []; preview: [target: ReaderTarget] }>()
const tab = ref<'citations' | 'details'>('citations')
const source = { internal: '内部', dense: '向量', sparse: '关键词', graph: '图谱', web: 'Web' }
const facetState = { covered: '已覆盖', missing: '缺少证据', conflicting: '证据冲突' }
const facetLabels = computed(() => new Map(props.result.facets.map(facet => [facet.facet_id, facet.label])))
watch(() => props.selectedCitation, () => { tab.value = 'citations' })

function safeLink(citation: Citation) {
  if (citation.external && citation.url && /^https?:\/\//i.test(citation.url)) return citation.url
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
      <article v-for="(item, index) in result.citations" :key="item.citation_id" class="citation-card" :class="{ selected: selectedCitation === item.citation_id }">
        <div class="citation-heading">
          <span class="citation-icon"><component :is="item.external ? Globe2 : FileText" :size="16" /></span>
          <span class="muted">引用 {{ index + 1 }}</span>
        </div>
        <a v-if="safeLink(item)" :href="safeLink(item)" target="_blank" rel="noopener noreferrer">{{ item.title }} <ArrowUpRight :size="14" /></a>
        <strong v-else>{{ item.title }}</strong>
        <p v-if="item.section || item.page" class="muted">{{ [item.section, item.page ? `第 ${item.page} 页` : null].filter(Boolean).join(' · ') }}</p>
        <div class="tags"><span v-for="channel in item.source_channels" :key="channel">{{ source[channel] }}</span></div>
        <button v-if="result.mode === 'live' && !item.external && item.paper_id" class="secondary-button" type="button"
          @click="emit('preview', { paperId: item.paper_id, title: item.title, page: item.page, citation: true })">打开 PDF 原文</button>
      </article>
    </section>
    <section v-else class="evidence-body diagnostic">
      <h3>证据需求</h3>
      <p v-if="!result.facets.length" class="muted">暂无覆盖诊断。</p>
      <ul class="facet-list">
        <li v-for="facet in result.facets" :key="facet.facet_id">
          <span>{{ facet.label }}</span>
          <small :data-status="facet.status">{{ facetState[facet.status] }}</small>
          <p v-if="facet.reason" class="muted">{{ facet.reason }}</p>
        </li>
      </ul>
      <h3>检索与纠错</h3>
      <p v-if="result.retrieval_path.length" class="muted">{{ result.retrieval_path.join(' → ') }}</p>
      <ol v-if="result.actions.length" class="action-list">
        <li v-for="action in result.actions" :key="action.sequence">
          <strong>{{ action.action }}</strong> · {{ action.status }}
          <p v-if="action.target_facet_ids.length" class="muted">{{ action.target_facet_ids.map(id => facetLabels.get(id) ?? id).join('、') }}</p>
          <p class="muted">{{ action.reason }}</p>
        </li>
      </ol>
      <dl class="budget-grid">
        <div><dt>停止原因</dt><dd>{{ result.stop_reason }}</dd></div>
        <div><dt>耗时</dt><dd>{{ (result.budget.elapsed_ms / 1000).toFixed(2) }} 秒</dd></div>
        <div><dt>工具 / 模型 / Web</dt><dd>{{ result.budget.tool_calls }} / {{ result.budget.model_calls }} / {{ result.budget.web_calls }}</dd></div>
        <div>
          <dt>输入 / 输出 Token</dt><dd>{{ result.budget.input_tokens }} / {{ result.budget.output_tokens }}</dd>
          <div v-if="result.budget.token_usage_source !== 'none'" class="muted">{{ { actual: '实际用量', estimated: '估算', mixed: '实际与估算' }[result.budget.token_usage_source] }}</div>
        </div>
      </dl>
      <details class="trace-details">
        <summary>Trace</summary>
        <p class="muted">{{ result.trace_id }}</p>
        <p v-if="traceState !== 'ready'" class="muted">{{ { off: '本轮未请求 Trace。', loading: '正在读取 Trace…', unavailable: 'Trace 暂不可用。' }[traceState] }}</p>
        <ol v-if="trace" class="action-list">
          <li v-for="event in trace.events" :key="event.sequence">
            <strong>{{ event.phase }} · {{ event.event }}</strong>
            <p v-for="(value, key) in event.details" :key="key" class="muted">{{ key }} · {{ value }}</p>
          </li>
        </ol>
        <p v-if="trace?.truncated" class="muted">此处仅显示部分事件。</p>
      </details>
    </section>
  </aside>
</template>
