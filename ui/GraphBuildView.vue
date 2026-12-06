<script setup lang="ts">
import { computed, nextTick, onActivated, onDeactivated, onBeforeUnmount, ref, watch } from 'vue'
import { ArrowLeft, Check, Search, LoaderCircle, Calculator, FlaskConical, Hammer, Square } from 'lucide-vue-next'
import { matchPapers, relationLabels, controlGraph } from './knowledge'
import { selectUngraphed, constructionSafety, constructionCanApprove, sampleReasons, constructionSamplesReady, constructionSpent, constructionOptions, defaultConstructionOptions, estimateConstruction, createConstruction, constructionDetail, sampleConstruction, approveConstruction, sectionLabels, kindLabels, constructionPhases } from './graph-construction'
import { readerHref } from './reading'
import type { ConstructionDraft, ConstructionEstimate, ConstructionPaper } from './graph-construction'

const props = defineProps<{ identifier?: string }>()
const emit = defineEmits<{ back: []; identified: [id?: string] }>()
const options = ref(defaultConstructionOptions()), papers = ref<ConstructionPaper[]>([])
const query = ref(''), estimate = ref<ConstructionEstimate>(), draft = ref<ConstructionDraft>(), feedback = ref('')
const loading = ref(false), busy = ref(false), error = ref(''), action = ref(''), visible = ref(false)
const hardLimit = ref(2000000), target = ref(1000000)
const shownPapers = computed(() => matchPapers(papers.value, query.value))
const running = computed(() => !!draft.value?.budget.running)
const locked = computed(() => busy.value || running.value || !!draft.value?.approved)
const selected = computed(() => options.value.paper_ids ?? papers.value.map(p => p.paper_id))
const valid = computed(() => selected.value.length > 0 && options.value.sections.length > 0 && options.value.window_tokens >= 300 && options.value.window_tokens <= 2000 && (options.value.windows_per_paper === null || (options.value.windows_per_paper >= 1 && options.value.windows_per_paper <= 128)) && Object.values(options.value.paper_limits).every(n => Number.isInteger(n) && n >= 1 && n <= 128))
const progress = computed(() => draft.value?.report.reduce((sum, p) => sum + p.completed_windows, 0) ?? 0)
const feedbackChanged = computed(() => !!draft.value && feedback.value !== draft.value.feedback)
let pollVersion = 0
const samplesReady = computed(() => constructionSamplesReady(draft.value, busy.value))
const spent = computed(() => constructionSpent(draft.value))
const breakdown = computed(() => draft.value?.estimate ?? estimate.value?.estimate)
const cost = computed(() => {
  const remaining = draft.value?.remaining_estimate
  return remaining?.expected !== undefined
    ? { ...remaining, expected: remaining.expected + spent.value, low: remaining.low + spent.value, high: remaining.high + spent.value }
    : estimate.value?.estimate ?? draft.value?.estimate
})
let timer: ReturnType<typeof setTimeout> | undefined, version = 0, restoring = false, loadedIdentifier: string | undefined
const tokens = (n: number) => n.toLocaleString()
function selectPaper(id: string, checked: boolean) {
  const ids = new Set(selected.value); if (checked) ids.add(id); else { ids.delete(id); delete options.value.paper_limits[id] }
  options.value.paper_ids = [...ids]
}
function setLimit(id: string, value: string) { if (value === '') delete options.value.paper_limits[id]; else options.value.paper_limits[id] = Number(value) }
watch(options, () => { if (!restoring) { version++; estimate.value = undefined; draft.value = undefined; error.value = '' } }, { deep: true })
async function load() {
  visible.value = true; loading.value = true; error.value = ''
  try {
    const result = await constructionOptions(); papers.value = result.papers; hardLimit.value = result.hard_limit; target.value = result.test_target
    if (props.identifier && props.identifier !== loadedIdentifier) {
      const detail = await constructionDetail(props.identifier)
      restoring = true; options.value = detail.options; draft.value = detail; feedback.value = detail.feedback; await nextTick(); restoring = false
      loadedIdentifier = props.identifier
    } else if (!props.identifier && loadedIdentifier) { newPlan(); loadedIdentifier = undefined }
    await poll()
  } catch (e) { error.value = e instanceof Error ? e.message : '加载失败，请重试。' }
  finally { loading.value = false }
}
async function poll() {
  clearTimeout(timer)
  if (!visible.value) return
  const id = draft.value?.id, current = ++pollVersion
  try { if (id) { const result = await constructionDetail(id); if (current === pollVersion && draft.value?.id === id) draft.value = result } }
  catch (e) { error.value = e instanceof Error ? e.message : '暂时无法读取进度。' }
  finally { if (current === pollVersion && visible.value && running.value) timer = setTimeout(poll, 2000) }
}
function leave() { pollVersion++; visible.value = false; clearTimeout(timer) }
onActivated(load); onDeactivated(leave); onBeforeUnmount(leave)
watch(() => props.identifier, () => { if (visible.value) void load() })
function newPlan() { loadedIdentifier = undefined; emit('identified'); restoring = true; draft.value = undefined; estimate.value = undefined; feedback.value = ''; query.value = ''; error.value = ''; options.value = defaultConstructionOptions(); void nextTick(() => { restoring = false }); version++ }
async function estimateNow() {
  if (!valid.value || busy.value) return
  const current = ++version; pollVersion++; busy.value = true; action.value = '正在估算成本…'; error.value = ''
  try { const result = await estimateConstruction(options.value); if (current === version) estimate.value = result }
  catch (e) { error.value = e instanceof Error ? e.message : '估算未完成。' }
  finally { busy.value = false; action.value = '' }
}
async function sample() {
  if (busy.value || running.value) return
  if (!window.confirm('试抽取将调用模型并计入本次用量，是否继续？')) return
  pollVersion++; busy.value = true; action.value = '正在创建试抽取任务…'; error.value = ''
  try {
    if (!draft.value) { if (!estimate.value) return; draft.value = await createConstruction(options.value, estimate.value.preview_id) }
    draft.value = await sampleConstruction(draft.value.id, feedback.value)
    await poll()
  } catch (e) { error.value = e instanceof Error ? e.message : '试抽取未开始。' }
  finally { busy.value = false; action.value = ''; if (draft.value) { loadedIdentifier = draft.value.id; emit('identified', draft.value.id) } }
}
async function approve() {
  if (!constructionCanApprove(draft.value) || !draft.value || busy.value || feedbackChanged.value) return
  pollVersion++; busy.value = true; action.value = '正在开始正式构建…'; error.value = ''
  try { draft.value = await approveConstruction(draft.value.id, draft.value.revision); await poll() }
  catch (e) { error.value = e instanceof Error ? e.message : '构建未开始。' }
  finally { busy.value = false; action.value = '' }
}
async function stopOrResume(stop: boolean) {
  if (!draft.value || busy.value) return
  busy.value = true; error.value = ''
  try {
    if (stop) await controlGraph(draft.value.id, 'stop')
    else if (draft.value.approved) await approveConstruction(draft.value.id, draft.value.revision)
    else await sampleConstruction(draft.value.id, null)
    await poll()
  } catch (e) { error.value = e instanceof Error ? e.message : '操作失败。' }
  finally { busy.value = false }
}
</script>

<template>
  <section class="graph-build-view" aria-label="更新图谱">
    <header class="graph-heading"><div class="graph-build-title"><button class="icon-button" aria-label="返回科研图谱" @click="emit('back')"><ArrowLeft :size="20" /></button><h2>更新图谱</h2></div><button v-if="draft && !running" class="secondary-button" @click="newPlan">新建构建</button></header>
    <div class="graph-build-steps"><span class="active">1 选择与估算</span><span :class="{ active: !!draft }">2 试抽取与确认</span><span :class="{ active: draft?.approved }">3 正式构建</span></div>
    <p v-if="error" class="error-message" role="alert">{{ error }}</p>
    <div v-if="loading" class="graph-loading" role="status"><LoaderCircle class="running-spinner" :size="22" />正在加载…</div>
    <template v-else>
      <fieldset class="graph-build-config" :disabled="locked">
        <article class="graph-build-card graph-source-card"><div class="graph-heading"><h3>选择论文</h3><span class="muted">已选 {{ selected.length }} / {{ papers.length }}</span></div>
          <div class="graph-source-toolbar"><label class="search-input"><Search :size="16" /><input v-model="query" type="search" placeholder="搜索已索引论文" aria-label="搜索构建论文" /></label><button class="secondary-button" @click="options = selectUngraphed(options, papers)">勾选未入图</button><button class="secondary-button" @click="options.paper_ids = null">全选</button><button class="secondary-button" @click="options.paper_ids = []; options.paper_limits = {}">清空</button></div>
          <div class="graph-source-list"><label v-for="paper in shownPapers" :key="paper.paper_id" class="graph-source-choice"><input type="checkbox" :checked="selected.includes(paper.paper_id)" @change="selectPaper(paper.paper_id, ($event.target as HTMLInputElement).checked)" /><span>{{ paper.title }}</span></label><p v-if="!shownPapers.length" class="muted">没有匹配的已索引论文</p></div>
        </article>
        <article class="graph-build-card"><h3>抽取设置</h3><div class="graph-build-fields">
          <label class="graph-field">每篇片段上限<input v-model.number="options.windows_per_paper" type="number" min="1" max="128" :disabled="options.windows_per_paper === null" aria-label="每篇片段上限" /></label>
          <label class="graph-check"><input type="checkbox" :checked="options.windows_per_paper === null" @change="options.windows_per_paper = ($event.target as HTMLInputElement).checked ? null : 8" />覆盖全部合格正文</label>
        </div><label class="graph-field">抽取重点<textarea v-model="options.focus" maxlength="2000" rows="3" placeholder="例如：关注方法组成、使用的模型和评测结果" /></label>
          <details class="graph-advanced"><summary>高级设置</summary><div class="graph-build-fields"><label class="graph-field">片段长度（估算Token）<input v-model.number="options.window_tokens" type="number" min="300" max="2000" /></label><label class="graph-field">补充抽取<select v-model.number="options.extra_passes"><option :value="0">不追加</option><option :value="1">追加一轮</option></select></label><label class="graph-field">语义复核<select v-model="options.review"><option value="standard">标准：逐片段复核</option><option value="full">全面：增加跨片段一致性复核</option></select></label></div>
            <div class="graph-section-options"><label v-for="(label, key) in sectionLabels" :key="key" class="graph-check"><input v-model="options.sections" type="checkbox" :value="key" />{{ label }}</label><label class="graph-check"><input v-model="options.include_appendix" type="checkbox" />包含附录</label></div>
            <details><summary>单篇片段上限</summary><div class="graph-paper-limits"><label v-for="paper in papers.filter(p => selected.includes(p.paper_id))" :key="paper.paper_id"><span>{{ paper.title }}</span><input :value="options.paper_limits[paper.paper_id] ?? ''" type="number" min="1" max="128" placeholder="默认" :aria-label="`${paper.title} 片段上限`" @input="setLimit(paper.paper_id, ($event.target as HTMLInputElement).value)" /></label></div></details>
          </details>
        </article>
      </fieldset>
      <article class="graph-build-card graph-estimate-card"><div class="graph-heading"><h3>成本估算</h3><button class="secondary-button" :disabled="!valid || locked" @click="estimateNow"><Calculator :size="16" />估算成本</button></div>
        <template v-if="cost"><strong v-if="cost.expected !== undefined">预计约 {{ tokens(cost.expected) }} Token</strong><strong v-else>{{ tokens(cost.low) }}～{{ tokens(cost.high) }} Token</strong><span v-if="cost.expected !== undefined">参考范围 {{ tokens(cost.low) }}～{{ tokens(cost.high) }} Token</span><span v-if="cost.sample_windows">已按 {{ cost.sample_windows }} 个样本校准</span></template>
        <details v-if="breakdown?.safety_high"><summary>估算明细</summary><p>保守预算 {{ tokens(breakdown.safety_high) }} Token</p><p v-for="(label, stage) in { schema: '规则生成', extract: '片段抽取', review: '语义复核', publication: '逐篇整理' }" :key="stage">{{ label }}：{{ tokens(breakdown.stages?.[stage] ?? 0) }} Token</p></details>
        <template v-if="estimate"><span>{{ estimate.papers.length }} 篇 · {{ estimate.windows }} 个片段</span><p v-if="constructionSafety(estimate.estimate) > hardLimit" class="error-message">所选范围超过安全上限，请减少论文或片段。</p><p v-else-if="estimate.estimate.high > target" class="muted">预计超过100万Token，建议适当减少论文或片段。</p><button class="primary-button" :disabled="busy || running || constructionSafety(estimate.estimate) > hardLimit" @click="sample"><FlaskConical :size="17" />生成试抽取样本</button></template>
        <span v-else-if="!draft" class="muted">估算成本不调用模型，试抽取会产生少量费用。</span>
        <template v-else><span>{{ draft.planned_papers }} 篇 · {{ draft.planned_windows }} 个片段</span></template>
      </article>
      <div v-if="action" class="graph-preview-pending" role="status"><LoaderCircle class="running-spinner" :size="18" />{{ action }}</div>
      <article v-if="draft" class="graph-build-card graph-construction-status"><div class="graph-heading"><h3>{{ constructionPhases[draft.phase] ?? '构建进度' }}</h3><span>{{ tokens(spent) }} Token 已使用</span></div><p v-if="draft.budget.reserved_tokens" class="muted">另有 {{ tokens(draft.budget.reserved_tokens) }} Token 调用预留，尚未结算</p><p v-if="draft.error" class="error-message" role="alert">{{ draft.error }}</p>
        <p v-if="draft.remaining_estimate && draft.phase !== 'completed'" class="muted">剩余预计 {{ tokens(draft.remaining_estimate.low) }}～{{ tokens(draft.remaining_estimate.high) }} Token</p>
        <div v-if="running" class="graph-preview-pending" role="status"><LoaderCircle :size="17" class="running-spinner" />{{ draft.phase === 'sampling' ? `正在生成样本 · 已完成 ${draft.samples.length} 组` : `已处理 ${progress} / ${draft.planned_windows} 个片段` }}</div>
        <progress v-if="draft.approved" :value="progress" :max="Math.max(1, draft.planned_windows)" aria-label="正式图谱构建进度"></progress>
        <div class="graph-dialog-actions"><button v-if="running" class="danger-button" :disabled="busy || draft.budget.stop_requested" @click="stopOrResume(true)"><Square :size="15" />停止</button><button v-else-if="['paused', 'completed_with_errors'].includes(draft.phase)" class="secondary-button" :disabled="busy" @click="stopOrResume(false)">继续处理</button></div>
        <div v-if="draft.approved" class="graph-report-papers"><article v-for="p in draft.report" :key="p.paper_id"><strong>{{ p.title }}</strong><span>{{ p.completed_windows }} / {{ p.windows }} 片段 · {{ p.claims }} 条关系</span><p v-if="p.reason">{{ p.reason }}</p></article></div>
      </article>
      <article v-if="draft && !draft.schema && !running && !busy" class="graph-build-card"><label class="graph-field">补充要求<textarea v-model="feedback" maxlength="2000" rows="3" /></label><button class="secondary-button" :disabled="busy" @click="sample">重新试抽取</button></article>
      <template v-if="samplesReady && draft?.schema">
        <article class="graph-build-card"><h3>抽取规则</h3><div class="graph-schema-grid"><div><h4>实体类型</h4><p v-for="entity in draft.schema.entities" :key="entity.kind"><strong>{{ kindLabels[entity.kind] ?? entity.kind }}</strong><span>{{ entity.description }}</span></p></div><div><h4>关系类型</h4><p v-for="r in draft.schema.relations" :key="r.relation"><strong>{{ relationLabels[r.relation] ?? r.relation }}</strong><span>{{ r.description }}</span><small>{{ r.sources.map(k => kindLabels[k] ?? k).join('、') }} → {{ r.targets.map(k => kindLabels[k] ?? k).join('、') }}</small></p></div></div></article>
        <article class="graph-build-card"><h3>试抽取样本</h3><p v-if="draft.sampling_summary" class="muted">已抽样 {{ draft.sampling_summary.sampled_papers }} / {{ draft.sampling_summary.selected_papers }} 篇 · {{ draft.sampling_summary.successful_papers }} 篇有有效关系</p><p v-else-if="!draft.approved" class="muted">此记录缺少预审质量信息，请新建计划。</p><p v-if="draft.sampling_summary?.reason" class="error-message" role="status">{{ draft.sampling_summary.reason }}</p><div class="graph-sample-list"><section v-for="(sample, i) in draft.samples" :key="`${sample.paper_id}-${i}`"><h4>{{ sample.title }}</h4><p v-if="sample.section" class="muted">{{ sample.section.slice(0, 80) }}<span v-if="sample.section.length > 80">…</span><span v-if="sample.page"> · 第{{ sample.page }}页</span></p><p v-if="!sample.claims.length" class="muted">{{ sampleReasons[sample.reason ?? ''] ?? '该片段未提取到有效关系' }}</p><a v-if="!sample.claims.length" :href="readerHref({ paperId: sample.paper_id, page: sample.page ?? undefined })" target="_blank" rel="noopener noreferrer">打开PDF</a><article v-for="(claim, j) in sample.claims" :key="j" class="graph-sample-claim"><div><strong>{{ claim.subject.name }}</strong><span class="graph-relation-badge">{{ relationLabels[claim.relation] }}</span><strong>{{ claim.object.name }}</strong></div><p class="muted">{{ kindLabels[claim.subject.kind] }} → {{ kindLabels[claim.object.kind] }}</p><blockquote>{{ claim.quote }}</blockquote><span v-if="Object.keys(claim.qualifiers).length" class="muted">{{ Object.values(claim.qualifiers).join(' · ') }}</span><a :href="readerHref({ paperId: sample.paper_id, page: claim.page ?? undefined, quote: claim.quote })" target="_blank" rel="noopener noreferrer">打开PDF<span v-if="claim.page"> · 第{{ claim.page }}页</span></a></article></section></div></article>
        <article v-if="!draft.approved" class="graph-build-card"><h3>评判与调整</h3><label class="graph-field">补充要求<textarea v-model="feedback" maxlength="2000" rows="3" :disabled="busy || running" placeholder="指出实体、关系或抽取重点需要调整的地方" /></label><div class="graph-dialog-actions"><button class="secondary-button" :disabled="busy || running" @click="sample">调整后重新试抽取</button><button class="primary-button" :disabled="busy || running || feedbackChanged || !constructionCanApprove(draft)" @click="approve"><Check :size="17" />确认样本并正式构建</button></div></article>
      </template>
      <button v-if="draft?.phase === 'completed'" class="primary-button" @click="emit('back')"><Hammer :size="17" />查看科研图谱</button>
    </template>
  </section>
</template>
