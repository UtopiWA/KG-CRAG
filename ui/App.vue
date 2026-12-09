<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch, KeepAlive } from 'vue'
import {
  ArrowDown, ArrowUp, BookOpen, BookOpenText, Boxes, ChevronUp, CircleAlert,
  Check, ListTree, LoaderCircle, Menu, MessageSquare, Pencil, Plus, Search, Settings2, Square, Trash2, X,
} from 'lucide-vue-next'
import EvidencePanel from './EvidencePanel.vue'
import AnswerText from './AnswerText.vue'
import { questionTime, showQuestionTime } from './conversation'
import { TranscriptFollow, researchDepths } from './scrolling'
import LibraryView from './LibraryView.vue'
import KnowledgeView from './KnowledgeView.vue'
import GraphBuildView from './GraphBuildView.vue'
import { readRoute, routeHash } from './navigation'
import type { WorkbenchRoute, WorkbenchView } from './navigation'
import {
  createConversation, deleteConversation, describeError, fetchReadiness, getConversation,
  listConversations, postQuery, renameConversation, RequestError,
} from './api'
import type { ConversationSummary, QueryResult, QueryUpdate, Readiness } from './api'
import { citationGroups, citationHref, citationPosition } from './reading'

interface Turn {
  id: number
  question: string
  startedAt?: string | null
  state: 'waiting' | 'answered' | 'failed' | 'stopped' | 'remote'
  result?: QueryResult
  error?: RequestError
  stage?: string
  streamedText?: string
}

const suggestions = [
  { icon: BookOpen, label: '梳理评测任务', question: 'AGENTBENCH 面向哪些任务？请列出文中各类评测环境。' },
  { icon: ListTree, label: '查找共同基准', question: '哪些基准是 Reflexion 和 MetaGPT 都评估过的？' },
  { icon: Search, label: '追溯方法组成', question: 'ToolLLM 提出的模型使用什么检索组件？' },
]
const stageLabels = {
  preparing: '正在理解问题…',
  retrieving: '正在查找和筛选证据…',
  answering: '正在生成回答…',
  checking: '正在检查回答和引用…',
}

const initialRoute = readRoute(window.location.hash)
const view = ref<WorkbenchView>(initialRoute.view)
const libraryPaperId = ref(initialRoute.paperId)
let lastRouteHash: string | undefined
function writeRoute(route: WorkbenchRoute, replace = false) {
  const hash = routeHash(route)
  if (window.location.hash !== hash) window.history[replace ? 'replaceState' : 'pushState']({}, '', hash)
  lastRouteHash = hash
}
async function restoreLocation() {
  if (lastRouteHash === window.location.hash) return
  lastRouteHash = window.location.hash
  const route = readRoute(window.location.hash)
  navigationOpen.value = false; settingsOpen.value = false
  if (route.view === 'chat') { if (route.conversationId) await selectHistory(route.conversationId, false); else clearChat(false) }
  else { historySelection++; historyLoading.value = false; view.value = route.view; constructionId.value = route.constructionId; libraryPaperId.value = route.paperId }
}
function identifiedConstruction(id?: string) { constructionId.value = id; if (view.value === 'graph-build') writeRoute({ view: 'graph-build', constructionId: id }, true) }
function selectedPaper(id?: string) { libraryPaperId.value = id; if (view.value === 'library') writeRoute({ view: 'library', paperId: id }) }
const constructionId = ref(initialRoute.constructionId)
function openConstruction(id?: string) { constructionId.value = id; view.value = 'graph-build'; writeRoute({ view: 'graph-build', constructionId: id }) }
const draft = ref('')
const allowWeb = ref(false)
const depthIndex = ref(1)
const depth = computed(() => researchDepths[depthIndex.value]!)
const follow = reactive(new TranscriptFollow())
let touchY: number | undefined
const turns = ref<Turn[]>([])
const history = ref<ConversationSummary[]>([])
const historyQuery = ref('')
const remoteRunning = ref<string | null>()
const renaming = ref<string>()
const renameDraft = ref('')
const renameBusy = ref(false)
const conversationId = ref<string>()
const historyError = ref('')
const historyLoading = ref(false)
const deleting = ref<string>()
const readiness = ref<Readiness>()
const readinessFailed = ref(false)
const settingsOpen = ref(false)
const navigationOpen = ref(false)
const activeEvidence = ref<number>()
const activeCitation = ref<string>()
const composer = ref<HTMLTextAreaElement>()
const transcript = ref<HTMLElement>()
const settingsButton = ref<HTMLButtonElement>()
let sequence = 0
let historyRequest = 0
let historySelection = 0
let pending: { id: number; controller: AbortController; conversationId?: string; turn: Turn; turns: Turn[] } | undefined
const runningConversation = ref<string>()
const runningTurn = ref<Turn>()
let historyTimer: ReturnType<typeof setTimeout> | undefined
let historySearchTimer: ReturnType<typeof setTimeout> | undefined
let returnFocus: HTMLElement | undefined
let readinessTimer: ReturnType<typeof setTimeout> | undefined
let mounted = false

const working = computed(() => !!runningTurn.value || !!remoteRunning.value || history.value.some(item => item.running))
const inputBlocked = computed(() => historyLoading.value || (working.value && (runningConversation.value !== conversationId.value || !runningTurn.value)))
const evidenceTurn = computed(() => turns.value.find(turn => turn.id === activeEvidence.value))
const liveReady = computed(() => readiness.value?.available_modes.includes('live') ?? false)
const serviceLabel = computed(() => {
  if (readinessFailed.value) return '无法连接服务'
  if (!readiness.value) return '正在检查服务'
  if (liveReady.value) return '实时问答已就绪'
  if (readiness.value.components.some(component => component.status === 'warming')) return '模型正在预热'
  return '实时问答未就绪'
})

async function refreshReadiness() {
  clearTimeout(readinessTimer)
  try {
    readiness.value = await fetchReadiness()
    readinessFailed.value = false
  } catch {
    readinessFailed.value = true
    readiness.value = undefined
  } finally {
    if (mounted) readinessTimer = setTimeout(refreshReadiness, liveReady.value ? 15000 : 5000)
  }
}

onMounted(() => {
  mounted = true
  void restoreLocation()
  window.addEventListener('hashchange', restoreLocation)
  window.addEventListener('popstate', restoreLocation)
  void refreshReadiness()
  void refreshHistory()
})

onBeforeUnmount(() => {
  mounted = false
  window.removeEventListener('hashchange', restoreLocation)
  window.removeEventListener('popstate', restoreLocation)
  historySelection++
  historyRequest++
  clearTimeout(readinessTimer)
  clearTimeout(historyTimer)
  clearTimeout(historySearchTimer)
  pending?.controller.abort()
})

function openEvidence(turn: Turn, event: MouseEvent, citation?: string) {
  returnFocus = (event.target instanceof Element ? event.target.closest<HTMLElement>('button, a') : null)
    ?? event.currentTarget as HTMLElement
  activeCitation.value = citation
  activeEvidence.value = turn.id
  void nextTick(() => {
    const panel = document.querySelector<HTMLElement>('.evidence-panel')
    panel?.focus()
    panel?.querySelector('.citation-card.selected')?.scrollIntoView({ block: 'nearest' })
  })
}

function closeEvidence() {
  activeEvidence.value = undefined
  activeCitation.value = undefined
  returnFocus?.focus()
}

function showView(selected: 'chat' | 'library' | 'knowledge') {
  view.value = selected
  writeRoute({ view: selected, conversationId: selected === 'chat' ? conversationId.value : undefined, paperId: selected === 'library' ? libraryPaperId.value : undefined })
  navigationOpen.value = false
  settingsOpen.value = false
}

function closeSettings() {
  settingsOpen.value = false
  settingsButton.value?.focus()
}

function scrollToLatest(force = false) {
  if (force) follow.resume()
  void nextTick(() => {
    if (follow.following && transcript.value) transcript.value.scrollTo({ top: transcript.value.scrollHeight })
  })
}

function onTranscriptScroll() {
  if (transcript.value) follow.update(transcript.value)
}
function onTranscriptKey(event: KeyboardEvent) {
  if (['ArrowUp', 'PageUp', 'Home'].includes(event.key)) follow.pause()
}
function onTranscriptTouch(event: TouchEvent) {
  const next = event.touches[0]?.clientY
  if (next !== undefined && touchY !== undefined && next > touchY) follow.pause()
  touchY = next
}

async function refreshHistory() {
  clearTimeout(historyTimer)
  const generation = ++historyRequest
  try {
    const response = await listConversations(historyQuery.value)
    if (generation === historyRequest) {
      history.value = response.items
      remoteRunning.value = response.running_conversation_id
      historyError.value = ''
    }
  } catch {
    if (generation === historyRequest) historyError.value = '无法读取对话历史。'
  } finally {
    if (mounted && generation === historyRequest) historyTimer = setTimeout(refreshHistory, 4000)
  }
}

watch(historyQuery, () => {
  historyRequest++
  clearTimeout(historyTimer)
  clearTimeout(historySearchTimer)
  historySearchTimer = setTimeout(() => void refreshHistory(), 250)
})

function beginRename(item: ConversationSummary) {
  renaming.value = item.conversation_id
  renameDraft.value = item.title
  historyError.value = ''
  void nextTick(() => {
    const input = document.querySelector<HTMLInputElement>('.history-title-form input')
    input?.focus(); input?.select()
  })
}

async function saveRename() {
  const title = renameDraft.value.trim()
  if (!renaming.value || renameBusy.value) return
  if (!title || title.length > 80) { historyError.value = '标题须为 1 至 80 个字符。'; return }
  renameBusy.value = true
  try {
    await renameConversation(renaming.value, title)
    renaming.value = undefined
    await refreshHistory()
  } catch (cause) {
    historyError.value = cause instanceof RequestError ? cause.message : '无法重命名对话。'
  } finally { renameBusy.value = false }
}

async function selectHistory(id: string, updateRoute = true) {
  const generation = ++historySelection
  view.value = 'chat'; navigationOpen.value = false; settingsOpen.value = false
  if (updateRoute) writeRoute({ view: 'chat', conversationId: id })
  historyError.value = ''
  historyLoading.value = true
  try {
    if (pending?.conversationId === id) {
      conversationId.value = id
      turns.value = pending.turns
      activeEvidence.value = undefined
      activeCitation.value = undefined
      draft.value = ''
      scrollToLatest(true)
      return
    }
    const detail = await getConversation(id)
    if (generation !== historySelection) return
    conversationId.value = detail.conversation_id
    turns.value = detail.turns.map(item => ({
      id: ++sequence,
      question: item.question,
      startedAt: item.started_at,
      state: item.result ? 'answered' : item.status === 'cancelled' ? 'stopped'
        : item.status === 'running' ? 'remote' : 'failed',
      result: item.result ?? undefined,
      error: item.status === 'failed'
        ? new RequestError(describeError(item.error_code ?? ''), item.error_code ?? '', item.retryable)
        : undefined,
    }))
    activeEvidence.value = undefined
    activeCitation.value = undefined
    draft.value = ''
    scrollToLatest(true)
  } catch (error) {
    if (generation === historySelection) {
      historyError.value = error instanceof RequestError ? error.message : '无法打开此对话。'
    }
  } finally {
    if (generation === historySelection) historyLoading.value = false
  }
}

async function removeHistory(item: ConversationSummary) {
  if (deleting.value || !window.confirm(`删除对话「${item.title}」？`)) return
  deleting.value = item.conversation_id
  historyError.value = ''
  if (pending?.conversationId === item.conversation_id) stop()
  try {
    await deleteConversation(item.conversation_id)
    if (conversationId.value === item.conversation_id) clearChat()
    history.value = history.value.filter(entry => entry.conversation_id !== item.conversation_id)
    await refreshHistory()
  } catch (error) {
    historyError.value = error instanceof RequestError ? error.message : '无法删除此对话。'
  } finally {
    deleting.value = undefined
  }
}

function stop() {
  if (!pending) return
  pending.controller.abort()
  if (pending.turn.result) {
    pending.turn.streamedText = pending.turn.result.answer
    pending.turn.state = 'answered'
    composer.value?.focus()
    return
  }
  pending.turn.state = 'stopped'
  pending.turn.streamedText = undefined
  composer.value?.focus()
}

function clearChat(updateRoute = true) {
  historySelection++
  historyLoading.value = false
  view.value = 'chat'
  if (updateRoute) writeRoute({ view: 'chat' })
  conversationId.value = undefined
  turns.value = []
  activeEvidence.value = undefined
  activeCitation.value = undefined
  draft.value = ''
  navigationOpen.value = false
  void nextTick(() => composer.value?.focus())
}

function submitDraft() {
  void submit(draft.value.trim())
}

function editQuestion(question: string) {
  if (inputBlocked.value) return
  draft.value = question
  composer.value?.focus()
}

async function submit(question: string) {
  if (!question || working.value || historyLoading.value) return
  const id = ++sequence
  const controller = new AbortController()
  const submittedOptions = { research_depth: depth.value.value, allow_web: allowWeb.value }
  const selectedGeneration = historySelection
  let owner = conversationId.value
  turns.value.push({ id, question, startedAt: new Date().toISOString(), state: 'waiting' })
  const turn = turns.value[turns.value.length - 1]
  pending = { id, controller, conversationId: owner, turn, turns: turns.value }
  runningTurn.value = turn
  runningConversation.value = owner
  draft.value = ''
  scrollToLatest(true)
  try {
    if (!owner) {
      const created = await createConversation(controller.signal)
      if (pending?.id !== id) return
      owner = created.conversation_id
      pending.conversationId = owner
      runningConversation.value = owner
      if (selectedGeneration === historySelection) { conversationId.value = owner; if (view.value === 'chat') writeRoute({ view: 'chat', conversationId: owner }, true) }
      void refreshHistory()
    }
    const result = await postQuery({
      question,
      conversation_id: owner,
      ...submittedOptions,
    }, controller.signal, (event: QueryUpdate) => {
      if (pending?.id !== id) return
      if (event.type === 'stage') turn.stage = stageLabels[event.stage]
      else { turn.result = event.result; turn.streamedText = event.text }
      if (conversationId.value === owner && view.value === 'chat') scrollToLatest()
    })
    if (pending?.id !== id) return
    turn.result = result
    turn.streamedText = undefined
    turn.state = 'answered'
  } catch (error) {
    if (pending?.id !== id) return
    turn.state = controller.signal.aborted ? 'stopped' : 'failed'
    turn.streamedText = undefined
    turn.error = error instanceof RequestError ? error : new RequestError('问答请求未完成。', 'unknown')
  } finally {
    if (pending?.id === id) {
      pending = undefined
      runningTurn.value = undefined
      runningConversation.value = undefined
      void refreshHistory()
      if (conversationId.value === owner && view.value === 'chat') scrollToLatest()
    }
  }
}

function onComposerKey(event: KeyboardEvent) {
  if (event.key !== 'Enter' || event.shiftKey || event.isComposing) return
  event.preventDefault()
  submitDraft()
}

</script>

<template>
  <div class="workspace">
    <button v-if="navigationOpen" class="mobile-mask" type="button" aria-label="关闭导航" @click="navigationOpen = false"></button>
    <aside class="navigation" :class="{ 'navigation-open': navigationOpen }" aria-label="工作台导航">
      <div class="brand"><span class="brand-mark"><Boxes :size="23" :stroke-width="1.8" /></span><div><strong>KG-CRAG</strong><span>文献问答工作台</span></div></div>
      <label class="search-input"><Search :size="17" /><input v-model="historyQuery" type="search" maxlength="200" placeholder="搜索对话" aria-label="搜索聊天标题和内容" /></label>
      <button type="button" class="new-chat" @click="clearChat()"><Plus :size="18" /> 新对话</button>
      <nav class="nav-list">
        <span class="nav-section">工作台</span>
        <button class="nav-item" :class="{ current: view === 'chat' }" :aria-current="view === 'chat' ? 'page' : undefined" type="button" @click="showView('chat')"><MessageSquare :size="17" /> 文献问答</button>
        <button class="nav-item" :class="{ current: view === 'library' }" :aria-current="view === 'library' ? 'page' : undefined" type="button" @click="showView('library')"><BookOpen :size="17" /> 文献库</button>
        <button class="nav-item" :class="{ current: view === 'knowledge' || view === 'graph-build' }" :aria-current="view === 'knowledge' || view === 'graph-build' ? 'page' : undefined" type="button" @click="showView('knowledge')"><ListTree :size="17" /> 科研图谱</button>
      </nav>
      <nav class="history-nav" aria-label="对话历史">
        <span class="nav-section">对话历史</span>
        <div class="history-scroll">
        <p v-if="historyError" class="history-error" role="alert">{{ historyError }}</p>
        <p v-if="historyQuery.trim() && !history.length && !historyError" class="muted search-empty">没有匹配的对话。</p>
        <div v-for="item in history" :key="item.conversation_id" class="history-item">
          <form v-if="renaming === item.conversation_id" class="history-title-form" @submit.prevent="saveRename">
            <input v-model="renameDraft" maxlength="80" aria-label="新的聊天名称" :disabled="renameBusy" @keydown.esc="!renameBusy && (renaming = undefined)" />
            <button class="icon-button" type="submit" aria-label="保存聊天名称" :disabled="renameBusy"><Check :size="15" /></button>
            <button class="icon-button" type="button" aria-label="取消重命名" :disabled="renameBusy" @click="renaming = undefined"><X :size="15" /></button>
          </form>
          <template v-else><button type="button" class="nav-item"
            :class="{ current: conversationId === item.conversation_id && view === 'chat' }"
            :aria-current="conversationId === item.conversation_id && view === 'chat' ? 'page' : undefined"
            @click="selectHistory(item.conversation_id)">
            <LoaderCircle v-if="runningConversation === item.conversation_id || item.running" class="running-spinner" :size="15" role="status" aria-label="正在生成回答" />
            <span>{{ item.title }}</span>
          </button>
          <button type="button" class="icon-button history-delete" :disabled="!!deleting || renameBusy" :aria-label="`重命名对话 ${item.title}`" @click="beginRename(item)"><Pencil :size="15" /></button>
          <button type="button" class="icon-button history-delete" :disabled="!!deleting || historyLoading"
            :aria-label="`删除对话 ${item.title}`" @click="removeHistory(item)"><Trash2 :size="15" /></button>
          </template>
        </div>
        </div>
      </nav>
      <div class="sidebar-status" role="status"><span :class="{ online: liveReady }"></span>{{ serviceLabel }}</div>
    </aside>

    <main class="main-pane">
      <header class="topbar">
        <div class="topbar-title">
          <button type="button" class="icon-button mobile-menu" aria-label="打开导航" @click="navigationOpen = true"><Menu :size="21" /></button>
          <h1>{{ view === 'chat' ? '文献问答' : view === 'library' ? '文献库' : '科研图谱' }}</h1>
        </div>
      </header>

      <KeepAlive><LibraryView v-if="view === 'library'" :paper-id="libraryPaperId" @selected="selectedPaper" @activated="refreshReadiness" /></KeepAlive>
      <KeepAlive><KnowledgeView v-if="view === 'knowledge'" @build="openConstruction" /></KeepAlive>
      <KeepAlive><GraphBuildView v-if="view === 'graph-build'" :identifier="constructionId" @identified="identifiedConstruction" @back="showView('knowledge')" /></KeepAlive>
      <div v-show="view === 'chat'" ref="transcript" class="transcript" aria-label="对话记录" aria-live="polite" tabindex="0"
        @scroll.passive="onTranscriptScroll" @wheel.passive="($event.deltaY < 0) && follow.pause()"
        @keydown="onTranscriptKey" @touchstart.passive="touchY = $event.touches[0]?.clientY"
        @touchmove.passive="onTranscriptTouch">
        <div v-if="turns.length === 0" class="welcome">
          <span class="welcome-icon"><BookOpenText :size="30" :stroke-width="1.65" /></span>
          <h2>想从论文中了解什么？</h2>
          <div class="suggestions">
            <button v-for="item in suggestions" :key="item.label" type="button"
              @click="editQuestion(item.question)">
              <component :is="item.icon" :size="18" />
              <strong>{{ item.label }}</strong><span>{{ item.question }}</span>
            </button>
          </div>
        </div>

        <div v-else class="messages">
          <article v-for="(turn, turnIndex) in turns" :key="turn.id" class="turn">
            <time v-if="showQuestionTime(turn.startedAt, turns[turnIndex - 1]?.startedAt)" class="question-time" :datetime="turn.startedAt ?? undefined">{{ questionTime(turn.startedAt) }}</time>
            <p class="user-message" :title="questionTime(turn.startedAt)">{{ turn.question }}</p>
            <div class="assistant-message">
              <span class="assistant-icon"><Boxes :size="18" /></span>
              <div class="assistant-content">
                <div class="answer-label"><strong>KG-CRAG</strong></div>
                <template v-if="turn.state === 'waiting'">
                  <AnswerText v-if="turn.streamedText" :text="turn.streamedText" :citations="turn.result?.citations ?? []" @evidence="(event, id) => openEvidence(turn, event, id)" />
                  <p v-else class="status-message" role="status">{{ turn.stage ?? '正在准备问答…' }}</p>
                </template>
                <p v-else-if="turn.state === 'stopped'" class="status-message">已停止此请求。</p>
                <p v-else-if="turn.state === 'remote'" class="status-message">上次请求仍在处理，请稍后重新打开对话。</p>
                <div v-else-if="turn.error" class="error-message" role="alert">
                  <CircleAlert :size="18" />
                  <p>{{ turn.error.message }}</p>
                  <button v-if="turn.error.retryable" type="button" :disabled="working" @click="editQuestion(turn.question)">重新编辑</button>
                </div>
                <template v-else-if="turn.result">
                  <AnswerText :text="turn.result.answer" :citations="turn.result.citations" @evidence="(event, id) => openEvidence(turn, event, id)" />
                  <div v-if="turn.result.citations.length" class="answer-citations">
                    <div v-for="group in citationGroups(turn.result.citations)" :key="group.key" class="answer-citation-group">
                      <strong>{{ group.title }}</strong>
                      <div class="answer-citation-links">
                        <template v-for="citation in group.citations" :key="citation.citation_id">
                          <a v-if="citationHref(citation)" :href="citationHref(citation)" :title="citationPosition(citation)"
                            target="_blank" rel="noopener noreferrer">
                            <span>{{ citation.display_id }}</span>
                            <small>{{ citation.external ? '外部网页' : citation.page ? `第 ${citation.page} 页` : 'PDF' }} ↗</small>
                          </a>
                          <button v-else type="button" @click="openEvidence(turn, $event, citation.citation_id)">
                            <span>{{ citation.display_id }}</span><small>证据</small>
                          </button>
                        </template>
                      </div>
                    </div>
                  </div>
                  <button v-if="turn.result.stop_reason !== 'clarification_needed'" type="button" class="show-evidence"
                    @click="openEvidence(turn, $event)"><ListTree :size="16" /> 查看证据与检索过程</button>
                </template>
              </div>
            </div>
          </article>
        </div>
      </div>

      <form v-show="view === 'chat'" class="composer-region" @submit.prevent="submitDraft">
        <button v-if="!follow.following && turns.length" class="jump-latest" type="button" aria-label="回到最新消息" @click="scrollToLatest(true)"><ArrowDown :size="17" /></button>
        <div class="composer">
          <textarea ref="composer" v-model="draft" aria-label="输入科研问题" placeholder="关于科研文献，问一个问题…" rows="2" maxlength="2000" :disabled="inputBlocked" @keydown="onComposerKey"></textarea>
          <div class="composer-actions">
            <div class="composer-options">
              <div class="settings" @keydown.esc.stop="closeSettings">
                <button ref="settingsButton" type="button" class="settings-button" :aria-expanded="settingsOpen"
                  :aria-controls="settingsOpen ? 'workbench-query-settings' : undefined" @click="settingsOpen = !settingsOpen">
                  <Settings2 :size="16" /><span>研究深度 · {{ depth.label }}</span><ChevronUp :size="14" />
                </button>
                <div v-if="settingsOpen" id="workbench-query-settings" class="settings-popover">
                  <div class="popover-heading"><strong>研究深度</strong><button type="button" class="icon-button" aria-label="关闭研究深度" @click="closeSettings"><X :size="16" /></button></div>
                  <input v-model.number="depthIndex" class="depth-slider" type="range" min="0" max="2" step="1" aria-label="研究深度" :aria-valuetext="depth.label" />
                  <div class="depth-labels"><button v-for="(option, index) in researchDepths" :key="option.value" type="button" :aria-pressed="depthIndex === index" @click="depthIndex = index">{{ option.label }}</button></div>
                  <p class="muted depth-description">{{ depth.description }}</p>
                </div>
              </div>
              <label class="check web-option"><input v-model="allowWeb" type="checkbox" /> 允许网页搜索</label>
            </div>
            <button v-if="working && runningConversation === conversationId && runningTurn" type="button" class="send-button" :aria-label="runningTurn.result ? '立即显示完整回答' : '停止请求'" @click="stop"><Square :size="15" fill="currentColor" /></button>
            <button v-else type="submit" class="send-button" aria-label="发送问题" :disabled="!draft.trim() || historyLoading || working"><ArrowUp :size="20" /></button>
          </div>
        </div>
      </form>
    </main>

    <EvidencePanel v-if="view === 'chat' && evidenceTurn?.result" :key="evidenceTurn.id" :result="evidenceTurn.result"
      :selected-citation="activeCitation" @close="closeEvidence" />
  </div>
</template>
