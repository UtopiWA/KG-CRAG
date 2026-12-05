<script setup lang="ts">
import { computed, onActivated, onBeforeUnmount, onDeactivated, ref, watch } from 'vue'
import { Search, RefreshCw, X, Network, List, History, Hammer, ChevronLeft, ChevronRight, LoaderCircle, Trash2 } from 'lucide-vue-next'
import GraphCanvas from './GraphCanvas.vue'
import GraphRelationCard from './GraphRelationCard.vue'
import { buildStateLabels, controlGraph, deleteGraphBuild, graphBuildDetail, graphBuildHistory, graphNeighborhood, listGraphRelations, loadGraphOverview, matchPapers, previewGraphBuild, relationLabels, resumeGraphBuild, startGraphBuild } from './knowledge'
import type { BuildPreview, BuildReport, GraphNode, GraphOverview, GraphRelation, Neighborhood } from './knowledge'
import { libraryPageCount, parseLibraryPage } from './pagination'
import { apiRequest } from './api'
import { collapseBranch, expandedGraph, graphBudgetError } from './graph-exploration'
import type { ExpansionLayers } from './graph-exploration'

const overview = ref<GraphOverview>(), query = ref(''), paper = ref(''), relation = ref('')
const paperInput = ref(''), paperOpen = ref(false), paperCursor = ref(0)
const papers = computed(() => matchPapers(overview.value?.papers.filter(p => p.active) ?? [], paperInput.value).slice(0, 30))
const mode = ref<'graph' | 'list'>('graph'), baseGraph = ref<Neighborhood>({ nodes: [], relations: [], truncated: false })
const expansions = ref<ExpansionLayers>({}), layoutKey = ref(0)
const graph = computed(() => expandedGraph(baseGraph.value, expansions.value))
const rows = ref<GraphRelation[]>([]), total = ref(0), page = ref(1), jump = ref('')
const pages = computed(() => libraryPageCount(total.value))
const selected = ref<GraphRelation>(), selectedNode = ref<GraphNode>()
const selectedRows = computed(() => selected.value ? graph.value.relations.filter(r => r.subject_id === selected.value?.subject_id && r.object_id === selected.value?.object_id && r.relation === selected.value?.relation) : selectedNode.value ? graph.value.relations.filter(r => [r.subject_id, r.object_id].includes(selectedNode.value!.id)) : [])
const error = ref(''), loading = ref(true), loaded = ref(false), busy = ref(false), visible = ref(false)
const buildDialog = ref<HTMLDialogElement>(), historyDialog = ref<HTMLDialogElement>(), reportDialog = ref<HTMLDialogElement>()
const depth = ref('standard'), budget = ref(50), preview = ref<BuildPreview>(), report = ref<BuildReport>(), latest = ref<BuildReport>()
const historyRows = ref<BuildReport[]>([]), historyTotal = ref(0), historyPage = ref(1)
const historyError = ref(''), deleting = ref('')
let historyVersion = 0
const info = ref(''), buildError = ref(''), minBudget = ref(1), maxBudget = ref(200)
const budgetTouched = ref(false), buildPhase = ref<'idle' | 'preview' | 'starting'>('idle')
const budgetError = computed(() => graphBudgetError(budget.value, minBudget.value, maxBudget.value))
let previewVersion = 0
let timer: ReturnType<typeof setTimeout> | undefined, debounce: ReturnType<typeof setTimeout> | undefined, controller: AbortController | undefined
let generation = 0, refreshVersion = 0

function invalidateView() {
  clearTimeout(debounce); controller?.abort(); generation++
  loading.value = true; loaded.value = false; error.value = ''
  baseGraph.value = { nodes: [], relations: [], truncated: false }; expansions.value = {}
  rows.value = []; total.value = 0; selected.value = undefined; selectedNode.value = undefined
  return generation
}
function scheduleSearch(delay: number) { invalidateView(); debounce = setTimeout(search, delay) }

function choosePaper(value?: { paper_id: string; title: string }) { paper.value = value?.paper_id ?? ''; paperInput.value = value?.title ?? ''; paperOpen.value = false }
function paperKeys(event: KeyboardEvent) {
  if (event.key === 'Escape') paperOpen.value = false
  if (event.key === 'ArrowDown' || event.key === 'ArrowUp') { event.preventDefault(); paperOpen.value = true; paperCursor.value = Math.max(0, Math.min(papers.value.length - 1, paperCursor.value + (event.key === 'ArrowDown' ? 1 : -1))) }
  if (event.key === 'Enter' && paperOpen.value && papers.value[paperCursor.value]) { event.preventDefault(); choosePaper(papers.value[paperCursor.value]) }
}
async function search() {
  const id = invalidateView(), current = new AbortController(); controller = current
  try {
    if (mode.value === 'list') { const result = await listGraphRelations(query.value, paper.value, page.value, relation.value, current.signal); if (id !== generation) return; rows.value = result.relations; total.value = result.total; if (page.value > pages.value) page.value = pages.value }
    else { const result = await graphNeighborhood(query.value, paper.value, relation.value, '', current.signal); if (id !== generation) return; baseGraph.value = result; expansions.value = {}; layoutKey.value++; selected.value = undefined; selectedNode.value = undefined }
    error.value = ''
    loaded.value = true
  } catch (e) { if (!current.signal.aborted) error.value = e instanceof Error ? e.message : '关系加载失败。' }
  finally { if (id === generation) loading.value = false }
}
async function refresh(force = false) {
  clearTimeout(timer)
  if (force) invalidateView()
  const version = ++refreshVersion, queryVersion = generation
  try {
    const previous = overview.value?.revision
    const result = await loadGraphOverview()
    if (version !== refreshVersion || !visible.value) return
    overview.value = result
    const history = await graphBuildHistory(); if (version !== refreshVersion || !visible.value) return; latest.value = history.items[0]
    if (historyDialog.value?.open) await loadHistory()
    if (report.value && reportDialog.value?.open) { const id = report.value.id, detail = await graphBuildDetail(id); if (report.value?.id === id) report.value = detail }
    if (version !== refreshVersion || queryVersion !== generation || !visible.value) return
    if (force || previous !== overview.value.revision || (!loaded.value && !loading.value)) await search()
  } catch (e) { if (version === refreshVersion && queryVersion === generation) { error.value = e instanceof Error ? e.message : '图谱加载失败。'; if (force) loading.value = false } }
  finally { if (visible.value && version === refreshVersion) timer = setTimeout(() => refresh(), latest.value?.budget.running ? 2500 : 12000) }
}
async function expand() {
  if (!selectedNode.value) return
  const nodeId = selectedNode.value.id
  if (expansions.value[nodeId]) { expansions.value = collapseBranch(baseGraph.value, expansions.value, nodeId); return }
  const scope = `${query.value}|${paper.value}|${relation.value}`
  const version = generation
  busy.value = true
  try {
    const result = await graphNeighborhood('', paper.value, relation.value, nodeId)
    if (!visible.value || version !== generation || scope !== `${query.value}|${paper.value}|${relation.value}`) return
    expansions.value = { ...expansions.value, [nodeId]: result }
  } catch (e) { error.value = e instanceof Error ? e.message : '展开失败。' } finally { busy.value = false }
}
function leave() { visible.value = false; clearTimeout(timer); invalidateView(); refreshVersion++ }
onActivated(() => { visible.value = true; void refresh(true) })
onDeactivated(leave); onBeforeUnmount(leave)
watch([query, paper, relation, mode], () => { page.value = 1; scheduleSearch(250) })
watch(page, () => { if (mode.value === 'list') scheduleSearch(0) })
watch([depth, budget], () => { previewVersion++; preview.value = undefined; info.value = '' })
watch(paperInput, () => { paperCursor.value = 0 })
function goPage() { const target = parseLibraryPage(jump.value, pages.value); if (target) page.value = target }
async function openBuild() {
  previewVersion++; budgetTouched.value = false; buildError.value = ''; info.value = ''; preview.value = undefined; buildDialog.value?.showModal()
  try { const options = await apiRequest<{ default_budget: number; min_budget: number; max_budget: number }>('/v1/knowledge/build-options'); budget.value = options.default_budget / 10000; minBudget.value = options.min_budget / 10000; maxBudget.value = options.max_budget / 10000 }
  catch (e) { buildError.value = e instanceof Error ? e.message : '设置加载失败。' }
}
async function previewBuild() {
  budgetTouched.value = true
  if (budgetError.value || busy.value) return
  const version = ++previewVersion
  busy.value = true; buildPhase.value = 'preview'; preview.value = undefined; buildError.value = ''; info.value = ''
  try { const result = await previewGraphBuild(depth.value, Math.floor(budget.value * 10000)); if (version !== previewVersion) return; preview.value = result; if (!result.new_windows) info.value = result.windows ? '当前深度已是最新。' : '没有可抽取的文本。' }
  catch (e) { if (version === previewVersion) buildError.value = e instanceof Error ? e.message : '预览失败。' } finally { busy.value = false; buildPhase.value = 'idle' }
}
async function startBuild() {
  if (!preview.value || budgetError.value || busy.value) return
  busy.value = true; buildPhase.value = 'starting'; buildError.value = ''
  try {
    const result = await startGraphBuild(depth.value, Math.floor(budget.value * 10000), preview.value.preview_id)
    if ('no_work' in result) { info.value = '当前深度已是最新。'; return }
    buildDialog.value?.close(); report.value = result; reportDialog.value?.showModal(); await refresh()
  } catch (e) { buildError.value = e instanceof Error ? e.message : '构建未开始。'; preview.value = undefined } finally { busy.value = false; buildPhase.value = 'idle' }
}
async function openReport(value: BuildReport) { report.value = value; buildError.value = ''; reportDialog.value?.showModal(); try { const result = await graphBuildDetail(value.id); if (report.value?.id === value.id) report.value = result } catch (e) { buildError.value = e instanceof Error ? e.message : '详情加载失败。' } }
async function loadHistory() {
  const current = historyPage.value, version = ++historyVersion
  try {
    const result = await graphBuildHistory(current)
    if (version !== historyVersion || current !== historyPage.value) return
    historyTotal.value = result.total; historyError.value = ''
    if (current > libraryPageCount(result.total)) { historyRows.value = []; historyPage.value = libraryPageCount(result.total); return }
    historyRows.value = result.items
  } catch (e) { if (version === historyVersion) historyError.value = e instanceof Error ? e.message : '记录加载失败。' }
}
async function openHistory() { historyError.value = ''; historyPage.value = 1; await loadHistory(); historyDialog.value?.showModal() }
async function removeRecord(item: BuildReport) {
  if (deleting.value || !window.confirm('删除这条构建记录？已生成的图谱、可复用结果和用量记录将保留。')) return
  deleting.value = item.id; historyVersion++; historyError.value = ''; buildError.value = ''
  try {
    await deleteGraphBuild(item.id)
    if (report.value?.id === item.id) { reportDialog.value?.close(); report.value = undefined }
    if (latest.value?.id === item.id) latest.value = undefined
    await loadHistory(); await refresh()
  } catch (e) { const message = e instanceof Error ? e.message : '删除未完成，请重试。'; historyError.value = message; buildError.value = message }
  finally { deleting.value = '' }
}
watch(historyPage, loadHistory)
async function control(action: 'stop' | 'resume') {
  if (!report.value) return
  busy.value = true
  try { if (action === 'stop') await controlGraph(report.value.id, 'stop'); else await resumeGraphBuild(report.value.id); report.value = await graphBuildDetail(report.value.id); await refresh() }
  catch (e) { buildError.value = e instanceof Error ? e.message : '操作失败。' } finally { busy.value = false }
}
const completed = computed(() => report.value?.report.reduce((sum, p) => sum + p.completed_windows, 0) ?? 0)
</script>

<template>
  <section class="knowledge-view" aria-label="科研图谱">
    <header class="graph-heading"><h2>科研图谱</h2><div class="graph-actions"><button class="secondary-button" @click="openHistory"><History :size="16" /> 构建记录</button><button class="primary-button" @click="openBuild"><Hammer :size="16" /> 更新图谱</button><button class="icon-button" aria-label="刷新图谱" @click="refresh(true)"><RefreshCw :size="17" /></button></div></header>
    <p v-if="error" class="error-message" role="alert">{{ error }}</p>
    <button v-if="latest?.budget.running || latest?.state === 'paused' || latest?.state === 'completed_with_errors'" class="graph-job-status" @click="openReport(latest!)"><span>{{ buildStateLabels[latest!.state] }} · {{ latest!.report.filter(p => ['completed', 'empty', 'skipped'].includes(p.status)).length }} / {{ latest!.planned_papers }} 篇</span><span>查看进度 →</span></button>
    <div class="graph-filters">
      <label class="search-input"><Search :size="17" /><input v-model="query" type="search" maxlength="200" placeholder="搜索实体或关系" aria-label="搜索图谱" /></label>
      <div class="graph-paper-picker" @focusout="e => { if (!(e.currentTarget as HTMLElement).contains(e.relatedTarget as Node)) paperOpen = false }">
        <label class="search-input"><Search :size="16" /><input v-model="paperInput" placeholder="搜索论文名" aria-label="搜索图谱论文" role="combobox" :aria-expanded="paperOpen" aria-controls="graph-paper-options" @focus="paperOpen = true" @input="paper = '' ; paperOpen = true" @keydown="paperKeys" /><button v-if="paperInput" class="icon-button" aria-label="清除论文筛选" @click="choosePaper()"><X :size="14" /></button></label>
        <div v-if="paperOpen" id="graph-paper-options" class="graph-paper-options" role="listbox"><button role="option" :aria-selected="!paper" @mousedown.prevent @click="choosePaper()">全部论文</button><button v-for="(p, i) in papers" :key="p.paper_id" role="option" :aria-selected="paper === p.paper_id" :class="{ focused: i === paperCursor }" @mousedown.prevent @click="choosePaper(p)">{{ p.title }}</button><span v-if="!papers.length">没有匹配的论文</span></div>
      </div>
      <select v-model="relation" aria-label="关系类型"><option value="">全部关系</option><option v-for="(label, key) in relationLabels" :key="key" :value="key">{{ label }}</option></select>
      <div class="graph-mode"><button :class="{ active: mode === 'graph' }" aria-label="图视图" :aria-pressed="mode === 'graph'" @click="mode = 'graph'"><Network :size="17" /></button><button :class="{ active: mode === 'list' }" aria-label="列表视图" :aria-pressed="mode === 'list'" @click="mode = 'list'"><List :size="17" /></button></div>
      <button v-if="mode === 'graph' && Object.keys(expansions).length" class="secondary-button" :disabled="busy || loading" @click="expansions = {}">收起全部</button>
    </div>
    <div v-if="loading" class="graph-loading" role="status"><LoaderCircle :size="22" class="running-spinner" />正在加载…</div>
    <template v-else-if="loaded && mode === 'graph'">
      <div v-if="graph.nodes.length" class="graph-explorer"><GraphCanvas :graph="graph" :layout-key="layoutKey" :selected="selected?.claim_id" :active-node="selectedNode?.id" @node="n => { selectedNode = n; selected = undefined }" @relation="r => { selected = r; selectedNode = undefined }" /><aside class="graph-detail"><template v-if="selectedNode"><div class="graph-heading"><h3>{{ selectedNode.name }}</h3><button class="secondary-button" :disabled="busy || loading" :aria-expanded="!!expansions[selectedNode.id]" @click="expand">{{ expansions[selectedNode.id] ? '收起邻居' : '展开邻居' }}</button></div></template><h3 v-else>{{ selected ? '关系来源' : '选择节点或关系' }}</h3><GraphRelationCard v-for="r in selectedRows" :key="r.claim_id" :relation="r" /></aside></div>
      <div v-else-if="!loading" class="graph-empty"><Network :size="35" /><p>暂无匹配关系</p></div>
      <div v-if="graph.truncated && graph.nodes.length" class="graph-truncated">局部图 · {{ graph.nodes.length }} 个实体</div>
    </template>
    <template v-else-if="loaded"><div class="graph-relations"><GraphRelationCard v-for="r in rows" :key="r.claim_id" :relation="r" /></div><p v-if="!rows.length" class="muted">暂无匹配关系</p><div class="pagination"><span class="page-count">共 {{ total }} 条 · {{ page }} / {{ pages }} 页</span><button class="icon-button" aria-label="上一页关系" :disabled="page <= 1" @click="page--"><ChevronLeft :size="17" /></button><button class="icon-button" aria-label="下一页关系" :disabled="page >= pages" @click="page++"><ChevronRight :size="17" /></button><form class="pagination-jump" @submit.prevent="goPage"><input v-model="jump" inputmode="numeric" aria-label="跳转关系页码" /><button class="secondary-button">跳转</button></form></div></template>
    <dialog ref="buildDialog" class="graph-dialog" aria-labelledby="graph-build-heading">
      <header class="graph-heading"><h3 id="graph-build-heading">更新图谱</h3><button class="icon-button" aria-label="关闭构建设置" @click="buildDialog?.close()"><X :size="18" /></button></header>
      <p v-if="buildError" class="error-message" role="alert">{{ buildError }}</p>
      <div class="graph-field">抽取深度<div class="graph-depth"><button v-for="(label, key) in { quick: '快速', standard: '标准', deep: '深入' }" :key="key" :class="{ active: depth === key }" :aria-pressed="depth === key" :disabled="buildPhase === 'starting'" @click="depth = key">{{ label }}</button></div></div>
      <label class="graph-field">本次 Token 上限（万）<input v-model.number="budget" type="number" :min="minBudget" :max="maxBudget" step="any" :disabled="buildPhase === 'starting'" :aria-invalid="budgetTouched && !!budgetError" :aria-describedby="budgetTouched && budgetError ? 'graph-budget-error' : undefined" @blur="budgetTouched = true" /></label>
      <p v-if="budgetTouched && budgetError" id="graph-budget-error" class="error-message" role="alert">{{ budgetError }}</p>
      <div v-if="buildPhase !== 'idle'" class="graph-preview-pending" role="status"><LoaderCircle :size="17" class="running-spinner" />{{ buildPhase === 'preview' ? '正在分析文献与可复用内容…' : '正在创建构建任务…' }}</div>
      <div v-if="preview" class="graph-preview"><span>{{ preview.papers }} 篇 · {{ preview.windows }} 个窗口</span><span>复用 {{ preview.reused_windows }} · 新增 {{ preview.new_windows }}</span><strong>全部新增预计 {{ preview.estimated_tokens.toLocaleString() }} Token</strong><span>本次上限 {{ preview.budget_tokens.toLocaleString() }} Token</span></div>
      <p v-if="info" role="status">{{ info }}</p>
      <footer class="graph-dialog-actions"><button class="secondary-button" :disabled="busy || !!budgetError" :aria-busy="buildPhase === 'preview'" @click="previewBuild">{{ buildPhase === 'preview' ? '预览中…' : '预览' }}</button><button class="primary-button" :disabled="busy || !!budgetError || !preview?.new_windows || latest?.budget.running" :aria-busy="buildPhase === 'starting'" @click="startBuild">{{ buildPhase === 'starting' ? '正在创建…' : '开始构建' }}</button></footer>
    </dialog>
    <dialog ref="historyDialog" class="graph-dialog graph-report-dialog" aria-labelledby="graph-history-heading"><header class="graph-heading"><h3 id="graph-history-heading">构建记录</h3><button class="icon-button" aria-label="关闭构建记录" @click="historyDialog?.close()"><X :size="18" /></button></header><p v-if="historyError" class="error-message" role="alert">{{ historyError }}</p><div v-for="item in historyRows" :key="item.id" class="graph-history-row"><button class="graph-history-open" @click="openReport(item)"><span>{{ new Date(item.created * 1000).toLocaleString() }}</span><span>{{ item.planned_papers }} 篇 · {{ buildStateLabels[item.state] }}</span></button><button class="danger-button" :aria-label="`删除构建记录 ${new Date(item.created * 1000).toLocaleString()}`" :title="item.budget.running ? '请先停止构建' : '删除记录'" :disabled="!!deleting || item.budget.running" @click="removeRecord(item)"><Trash2 :size="16" />{{ deleting === item.id ? '删除中…' : '删除' }}</button></div><p v-if="!historyRows.length" class="muted">暂无构建记录</p><div class="pagination"><span>{{ historyPage }} / {{ libraryPageCount(historyTotal) }}</span><button class="icon-button" aria-label="上一页构建记录" :disabled="historyPage <= 1" @click="historyPage--"><ChevronLeft :size="17" /></button><button class="icon-button" aria-label="下一页构建记录" :disabled="historyPage >= libraryPageCount(historyTotal)" @click="historyPage++"><ChevronRight :size="17" /></button></div></dialog>
    <dialog ref="reportDialog" class="graph-dialog graph-report-dialog" aria-labelledby="graph-report-heading"><header class="graph-heading"><h3 id="graph-report-heading">构建详情</h3><button class="icon-button" aria-label="关闭构建详情" @click="reportDialog?.close()"><X :size="18" /></button></header><p v-if="buildError" class="error-message" role="alert">{{ buildError }}</p><template v-if="report"><div class="graph-report-summary"><strong>{{ buildStateLabels[report.state] }}</strong><span>{{ completed }} / {{ report.planned_windows }} 窗口</span><span>{{ report.budget.accounted_tokens.toLocaleString() }} / {{ report.budget.limit_tokens.toLocaleString() }} Token</span></div><progress :value="completed" :max="Math.max(1, report.planned_windows)" aria-label="图谱构建进度"></progress><div class="graph-report-papers"><article v-for="p in report.report" :key="p.paper_id"><strong>{{ p.title }}</strong><span>{{ buildStateLabels[p.status] }} · {{ p.completed_windows }} / {{ p.windows }} 窗口 · {{ p.claims }} 条关系</span><p v-if="p.reason">{{ p.reason }}</p></article></div><footer class="graph-dialog-actions"><button class="danger-button" :disabled="busy || !!deleting || report.budget.running" @click="removeRecord(report)">删除记录</button><button v-if="report.budget.running" class="danger-button" :disabled="busy || report.budget.stop_requested" @click="control('stop')">停止构建</button><button v-else-if="report.state !== 'completed'" class="primary-button" :disabled="busy || report.budget.remaining_tokens <= 0" @click="control('resume')">继续构建</button></footer></template></dialog>
  </section>
</template>
