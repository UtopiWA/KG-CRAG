<script setup lang="ts">
import { computed, onActivated, onBeforeUnmount, onDeactivated, ref, watch } from 'vue'
import { ArrowRight, ExternalLink, RefreshCw, Search } from 'lucide-vue-next'
import { controlGraph, graphProgress, listGraphRelations, loadGraphOverview, relationLabels } from './knowledge'
import type { GraphOverview, GraphRelation } from './knowledge'

const overview = ref<GraphOverview>()
const relations = ref<GraphRelation[]>([])
const query = ref('')
const paper = ref('')
const error = ref('')
const loading = ref(true)
const busy = ref(false)
const campaign = computed(() => overview.value?.campaigns[0])
const qualifierLabels: Record<string, string> = { dataset: '数据集', split: '划分', value: '数值', metric: '指标', unit: '单位', conditions: '条件', version: '版本', scope: '范围', polarity: '结论方向' }
const qualifierValues: Record<string, string> = { authors_claim: '论文陈述', experiment: '实验结果', cited_work: '引用工作', positive: '正向', negative: '否定' }
let polling: ReturnType<typeof setTimeout> | undefined
let debounce: ReturnType<typeof setTimeout> | undefined
let controller: AbortController | undefined
let visible = false

async function search() {
  controller?.abort()
  const current = new AbortController()
  controller = current
  try {
    const result = await listGraphRelations(query.value, paper.value, current.signal)
    if (!current.signal.aborted) relations.value = result.relations
  } catch (e) { if (!current.signal.aborted) error.value = e instanceof Error ? e.message : '关系加载失败。' }
}
async function refresh() {
  clearTimeout(polling)
  try {
    overview.value = await loadGraphOverview()
    error.value = ''
    await search()
  } catch (e) { error.value = e instanceof Error ? e.message : '图谱加载失败。' }
  finally {
    loading.value = false
    if (visible) polling = setTimeout(refresh, campaign.value?.running ? 4000 : 12000)
  }
}
async function control(action: 'stop' | 'resume') {
  if (!campaign.value) return
  busy.value = true
  try { await controlGraph(campaign.value.campaign_id, action); await refresh() }
  catch (e) { error.value = e instanceof Error ? e.message : '操作未完成。' }
  finally { busy.value = false }
}
function leave() { visible = false; clearTimeout(polling); clearTimeout(debounce); controller?.abort() }
onActivated(() => { visible = true; void refresh() })
onDeactivated(leave)
onBeforeUnmount(leave)
watch([query, paper], () => { clearTimeout(debounce); debounce = setTimeout(search, 250) })
</script>

<template>
  <section class="knowledge-view" aria-label="科研图谱">
    <div class="graph-heading"><div><h2>科研图谱</h2><p class="muted">从论文原文建立关系，帮助发现相关证据。</p></div><button class="secondary-button" :disabled="busy" @click="refresh"><RefreshCw :size="16" /> 刷新</button></div>
    <p v-if="error" class="error-message" role="alert">{{ error }}</p>
    <p v-if="loading" class="muted" role="status">正在读取图谱…</p>
    <template v-if="overview">
      <div class="graph-stats"><div><strong>{{ overview.covered_papers }} / {{ overview.indexed_papers }}</strong><span>已覆盖 / 已索引论文</span></div><div><strong>{{ overview.claims.toLocaleString() }}</strong><span>有效来源关系</span></div><div><strong>{{ overview.windows }}</strong><span>已发布原文窗口</span></div></div>
      <div v-if="campaign" class="graph-campaign">
        <div class="graph-heading"><h3>{{ campaign.running ? '正在抽取' : campaign.stop_requested ? '抽取已停止' : campaign.published_papers >= campaign.planned_papers ? '抽取已完成' : '抽取已暂停' }}</h3><button v-if="campaign.running && !campaign.stop_requested" class="danger-button" :disabled="busy" @click="control('stop')">停止抽取</button><button v-else-if="!campaign.running && campaign.published_papers < campaign.planned_papers" class="secondary-button" :disabled="busy || campaign.remaining_tokens < 6000" @click="control('resume')">继续抽取</button></div>
        <progress :value="graphProgress(campaign)" max="100" aria-label="图谱抽取进度"></progress>
        <div class="graph-progress-label"><span>{{ campaign.completed_windows }} / {{ campaign.planned_windows }} 窗口 · {{ campaign.published_papers }} / {{ campaign.planned_papers }} 篇已发布</span><span>{{ graphProgress(campaign) }}%</span></div>
        <p class="muted">累计用量 {{ campaign.accounted_tokens.toLocaleString() }} / {{ campaign.limit_tokens.toLocaleString() }} Token</p>
        <p v-if="overview.message" class="muted" role="status">{{ overview.message }}</p>
      </div>
      <div class="graph-filters"><label class="search-input"><Search :size="17" /><input v-model="query" type="search" maxlength="200" placeholder="查找实体或关系" aria-label="查找图谱关系" /></label><select v-model="paper" aria-label="选择图谱论文"><option value="">全部已覆盖论文</option><option v-for="p in overview.papers.filter(p => p.active)" :key="p.paper_id" :value="p.paper_id">{{ p.title }}</option></select></div>
      <p v-if="!relations.length && !loading" class="muted">暂无匹配的已生效关系。抽取结果会随对应文献索引生效。</p>
      <div class="graph-relations">
        <article v-for="relation in relations" :key="relation.claim_id" class="graph-relation">
          <div class="graph-path"><strong>{{ relation.subject }}</strong><span>{{ relationLabels[relation.relation] ?? relation.relation }} <ArrowRight :size="16" /></span><strong>{{ relation.object }}</strong></div>
          <dl v-if="Object.keys(relation.qualifiers).length" class="graph-qualifiers"><template v-for="(value, key) in relation.qualifiers" :key="key"><dt>{{ qualifierLabels[key] ?? key }}</dt><dd>{{ key === 'scope' || key === 'polarity' ? qualifierValues[value] ?? value : value }}</dd></template></dl>
          <blockquote>{{ relation.quote }}</blockquote>
          <div class="graph-source"><span>{{ relation.verified ? '已做语义复核' : '已核对原文' }}</span><a :href="relation.url" target="_blank" rel="noopener">{{ relation.title }}{{ relation.page ? ` · 第 ${relation.page} 页` : '' }} <ExternalLink :size="13" /></a></div>
        </article>
      </div>
      <p v-if="relations.length >= 30" class="muted">展示前 30 条关系，可缩小搜索范围。</p>
    </template>
  </section>
</template>
