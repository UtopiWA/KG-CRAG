<script setup lang="ts">
import { computed, defineAsyncComponent, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import {
  ArrowUp, BookOpen, BookOpenText, Boxes, ChevronDown, CircleAlert, FlaskConical,
  ListTree, Menu, MessageSquare, Plus, Search, Settings2, Square, X,
} from 'lucide-vue-next'
import EvidencePanel from './EvidencePanel.vue'
import LibraryView from './LibraryView.vue'
import { fetchReadiness, fetchTrace, postQuery, RequestError } from './api'
import type { Mode, QueryResult, Readiness, ReplayCase, Trace } from './api'
import type { ReaderTarget } from './library'

const PdfViewer = defineAsyncComponent(() => import('./PdfViewer.vue'))

interface Turn {
  id: number
  question: string
  mode: Mode
  state: 'waiting' | 'answered' | 'failed' | 'stopped'
  result?: QueryResult
  error?: RequestError
  trace?: Trace
  traceState: 'off' | 'loading' | 'ready' | 'unavailable'
}

const replayCases = [
  { id: 'sufficient', title: '内部证据充分', question: '一个证据充分的科研问题如何被回答？' },
  { id: 'corrected-gap', title: '缺口识别与纠错', question: '首次检索遗漏一个比较侧时如何纠错？' },
  { id: 'conservative-stop', title: '证据不足时停止', question: '外部依赖不可用且内部证据不足时如何处理？' },
] as const
const suggestions = [
  { icon: BookOpen, label: '理解一篇论文', question: 'Voyager 的技能库如何支持持续学习？' },
  { icon: ListTree, label: '比较研究方法', question: 'CAMEL 和 MetaGPT 如何组织多智能体协作？' },
  { icon: Search, label: '查找实验依据', question: 'AgentBench 主要评估智能体的哪些能力？' },
]

const mode = ref<Mode>('live')
const view = ref<'chat' | 'library'>('chat')
const reader = ref<ReaderTarget>()
const replayCase = ref<ReplayCase>('sufficient')
const draft = ref('')
const allowWeb = ref(false)
const includeTrace = ref(false)
const turns = ref<Turn[]>([])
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
let pending: { id: number; controller: AbortController } | undefined
let returnFocus: HTMLElement | undefined
let readerReturnFocus: HTMLElement | undefined
let readinessTimer: ReturnType<typeof setTimeout> | undefined
let mounted = false
const traceRequests = new Map<number, AbortController>()

const latest = computed(() => turns.value.at(-1))
const working = computed(() => latest.value?.state === 'waiting')
const evidenceTurn = computed(() => turns.value.find(turn => turn.id === activeEvidence.value))
const liveReady = computed(() => readiness.value?.available_modes.includes('live') ?? false)
const serviceLabel = computed(() => {
  if (readinessFailed.value) return '无法连接服务'
  if (!readiness.value) return '正在检查服务'
  if (liveReady.value) return '实时问答已就绪'
  if (readiness.value.components.some(component => component.status === 'warming')) return '模型正在预热'
  return '实时未就绪 · 可选择回放'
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
  void refreshReadiness()
})

onBeforeUnmount(() => {
  mounted = false
  clearTimeout(readinessTimer)
  pending?.controller.abort()
  for (const request of traceRequests.values()) request.abort()
})

function openEvidence(turn: Turn, event: MouseEvent, citation?: string) {
  returnFocus = event.currentTarget as HTMLElement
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

function openReader(target: ReaderTarget) {
  readerReturnFocus = document.activeElement instanceof HTMLElement ? document.activeElement : undefined
  reader.value = target
}

function closeReader() {
  reader.value = undefined
  void nextTick(() => readerReturnFocus?.focus())
}

function showView(selected: 'chat' | 'library') {
  view.value = selected
  navigationOpen.value = false
}

function scrollToLatest() {
  void nextTick(() => transcript.value?.scrollTo({ top: transcript.value.scrollHeight }))
}

function selectMode(selected: Mode) {
  mode.value = selected
  if (selected === 'replay') {
    allowWeb.value = false
    draft.value = replayCases.find(item => item.id === replayCase.value)!.question
  }
}

function chooseReplay(selected: ReplayCase) {
  replayCase.value = selected
  selectMode('replay')
}

function stop() {
  if (!pending) return
  pending.controller.abort()
  const turn = turns.value.find(item => item.id === pending?.id)
  if (turn) turn.state = 'stopped'
  pending = undefined
  composer.value?.focus()
}

function clearChat() {
  showView('chat')
  mode.value = 'live'
  stop()
  for (const request of traceRequests.values()) request.abort()
  traceRequests.clear()
  turns.value = []
  activeEvidence.value = undefined
  activeCitation.value = undefined
  draft.value = ''
  navigationOpen.value = false
  void nextTick(() => composer.value?.focus())
}

async function readTrace(turn: Turn, traceId: string) {
  const controller = new AbortController()
  traceRequests.set(turn.id, controller)
  try {
    turn.trace = await fetchTrace(traceId, controller.signal)
    turn.traceState = 'ready'
  } catch {
    if (!controller.signal.aborted) turn.traceState = 'unavailable'
  } finally {
    traceRequests.delete(turn.id)
  }
}

async function submit() {
  const question = draft.value.trim()
  if (!question || working.value) return
  const id = ++sequence
  const controller = new AbortController()
  const traceRequested = includeTrace.value
  turns.value.push({ id, question, mode: mode.value, state: 'waiting', traceState: 'off' })
  const turn = turns.value[turns.value.length - 1]
  pending = { id, controller }
  draft.value = ''
  scrollToLatest()
  try {
    const result = await postQuery({
      question,
      mode: turn.mode,
      replay_case_id: replayCase.value,
      allow_web: allowWeb.value,
      include_trace: traceRequested,
    }, controller.signal)
    if (pending?.id !== id) return
    turn.result = result
    turn.state = 'answered'
    if (traceRequested) {
      turn.traceState = 'loading'
      void readTrace(turn, result.trace_id)
    }
  } catch (error) {
    if (pending?.id !== id) return
    turn.state = 'failed'
    turn.error = error instanceof RequestError ? error : new RequestError('问答请求未完成。', 'unknown')
  } finally {
    if (pending?.id === id) {
      pending = undefined
      scrollToLatest()
    }
  }
}

function onComposerKey(event: KeyboardEvent) {
  if (event.key !== 'Enter' || event.shiftKey || event.isComposing) return
  event.preventDefault()
  void submit()
}
</script>

<template>
  <div class="workspace">
    <button v-if="navigationOpen" class="mobile-mask" type="button" aria-label="关闭导航" @click="navigationOpen = false"></button>
    <aside class="navigation" :class="{ 'navigation-open': navigationOpen }" aria-label="工作台导航">
      <div class="brand"><span class="brand-mark"><Boxes :size="23" :stroke-width="1.8" /></span><div><strong>KG-CRAG</strong><span>文献问答工作台</span></div></div>
      <button type="button" class="new-chat" @click="clearChat"><Plus :size="18" /> 新对话</button>
      <nav class="nav-list">
        <span class="nav-section">工作台</span>
        <button class="nav-item" :class="{ current: view === 'chat' }" :aria-current="view === 'chat' ? 'page' : undefined" type="button" @click="showView('chat')"><MessageSquare :size="17" /> 文献问答</button>
        <button class="nav-item" :class="{ current: view === 'library' }" :aria-current="view === 'library' ? 'page' : undefined" type="button" @click="showView('library')"><BookOpen :size="17" /> 文献库</button>
      </nav>
      <nav class="nav-list examples-nav" aria-label="回放案例">
        <span class="nav-section">回放案例</span>
        <button v-for="item in replayCases" :key="item.id" type="button" class="nav-item"
          :class="{ chosen: mode === 'replay' && replayCase === item.id }"
          @click="showView('chat'); chooseReplay(item.id); nextTick(() => composer?.focus())">
          <FlaskConical :size="16" /> {{ item.title }}
        </button>
      </nav>
      <div class="sidebar-status" role="status"><span :class="{ online: liveReady }"></span>{{ serviceLabel }}</div>
    </aside>

    <main class="main-pane">
      <header class="topbar">
        <div class="topbar-title">
          <button type="button" class="icon-button mobile-menu" aria-label="打开导航" @click="navigationOpen = true"><Menu :size="21" /></button>
          <h1>{{ view === 'chat' ? '文献问答' : '文献库' }}</h1>
          <span v-if="view === 'chat'" class="mode-badge" :class="{ replay: mode === 'replay' }">{{ mode === 'live' ? '实时' : '固定回放' }}</span>
        </div>
        <div v-if="view === 'chat'" class="settings">
          <button ref="settingsButton" type="button" class="settings-button" :aria-expanded="settingsOpen" @click="settingsOpen = !settingsOpen">
            <Settings2 :size="16" /><span>问答设置</span><ChevronDown :size="14" />
          </button>
          <div v-if="settingsOpen" class="settings-popover" @keydown.esc="settingsOpen = false; settingsButton?.focus()">
            <div class="popover-heading"><strong>问答设置</strong><button type="button" class="icon-button" aria-label="关闭问答设置" @click="settingsOpen = false; settingsButton?.focus()"><X :size="16" /></button></div>
            <label>运行模式
              <select :value="mode" @change="selectMode(($event.target as HTMLSelectElement).value as Mode)">
                <option value="live">实时问答</option><option value="replay">固定回放</option>
              </select>
            </label>
            <label v-if="mode === 'replay'">回放案例
              <select :value="replayCase" @change="chooseReplay(($event.target as HTMLSelectElement).value as ReplayCase)">
                <option v-for="item in replayCases" :key="item.id" :value="item.id">{{ item.title }}</option>
              </select>
            </label>
            <label class="check"><input v-model="allowWeb" type="checkbox" :disabled="mode !== 'live'" /> 允许 Web 补充</label>
            <label class="check"><input v-model="includeTrace" type="checkbox" /> 显示 Trace</label>
          </div>
        </div>
      </header>

      <LibraryView v-if="view === 'library'" @preview="openReader" @activated="refreshReadiness" />
      <div v-show="view === 'chat'" ref="transcript" class="transcript" aria-label="对话记录" aria-live="polite">
        <div v-if="turns.length === 0" class="welcome">
          <span class="welcome-icon"><BookOpenText :size="30" :stroke-width="1.65" /></span>
          <h2>想从论文中了解什么？</h2>
          <p>提问、核对引用，并查看答案背后的检索证据。</p>
          <div class="suggestions">
            <button v-for="item in suggestions" :key="item.label" type="button"
              @click="selectMode('live'); draft = item.question; composer?.focus()">
              <component :is="item.icon" :size="18" />
              <strong>{{ item.label }}</strong><span>{{ item.question }}</span>
            </button>
          </div>
        </div>

        <div v-else class="messages">
          <article v-for="turn in turns" :key="turn.id" class="turn">
            <p class="user-message">{{ turn.question }}</p>
            <div class="assistant-message">
              <span class="assistant-icon"><Boxes :size="18" /></span>
              <div class="assistant-content">
                <div class="answer-label"><strong>KG-CRAG</strong><span>{{ turn.mode === 'replay' ? '固定回放 · 非实时、非正式实验' : '实时问答' }}</span></div>
                <p v-if="turn.state === 'waiting'" class="status-message" role="status">正在检索并检查证据…</p>
                <p v-else-if="turn.state === 'stopped'" class="status-message">已停止此请求。</p>
                <div v-else-if="turn.error" class="error-message" role="alert">
                  <CircleAlert :size="18" />
                  <div><p>{{ turn.error.message }}</p><small v-if="turn.error.requestId">请求编号 {{ turn.error.requestId }} · {{ turn.error.retryable ? '可重试' : '不可重试' }}</small></div>
                  <button v-if="turn.error.retryable" type="button" @click="draft = turn.question; composer?.focus()">重新编辑</button>
                </div>
                <template v-else-if="turn.result">
                  <p class="answer-text">{{ turn.result.answer }}</p>
                  <p v-if="turn.result.replay_fixture_version" class="replay-caption">回放版本 {{ turn.result.replay_fixture_version }}</p>
                  <div class="answer-citations">
                    <button v-for="(citation, index) in turn.result.citations" :key="citation.citation_id" type="button"
                      @click="turn.mode === 'live' && !citation.external && citation.paper_id
                        ? openReader({ paperId: citation.paper_id, title: citation.title, page: citation.page, citation: true })
                        : openEvidence(turn, $event, citation.citation_id)">
                      <span>{{ index + 1 }}</span>{{ citation.title }}<small>{{ citation.external ? '外部' : '内部' }}</small>
                    </button>
                  </div>
                  <button type="button" class="show-evidence" @click="openEvidence(turn, $event)"><ListTree :size="16" /> 查看证据与检索过程</button>
                </template>
              </div>
            </div>
          </article>
        </div>
      </div>

      <form v-show="view === 'chat'" class="composer-region" @submit.prevent="submit">
        <div class="composer">
          <textarea ref="composer" v-model="draft" aria-label="输入科研问题" placeholder="关于科研文献，问一个问题…" rows="2" maxlength="2000" @keydown="onComposerKey"></textarea>
          <div class="composer-actions">
            <span>{{ mode === 'replay' ? '固定回放 · 非实时' : '检索内部论文' }}</span>
            <button v-if="working" type="button" class="send-button" aria-label="停止请求" @click="stop"><Square :size="15" fill="currentColor" /></button>
            <button v-else type="submit" class="send-button" aria-label="发送问题" :disabled="!draft.trim()"><ArrowUp :size="20" /></button>
          </div>
        </div>
      </form>
    </main>

    <EvidencePanel v-if="view === 'chat' && evidenceTurn?.result" :key="evidenceTurn.id" :result="evidenceTurn.result" :trace="evidenceTurn.trace"
      :trace-state="evidenceTurn.traceState" :selected-citation="activeCitation" @close="closeEvidence" @preview="openReader" />
    <PdfViewer v-if="reader" :target="reader" @close="closeReader" />
  </div>
</template>
