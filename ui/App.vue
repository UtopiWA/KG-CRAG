<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import {
  ArrowUp, BookOpen, BookOpenText, Boxes, ChevronUp, CircleAlert, FlaskConical,
  ListTree, Menu, MessageSquare, Plus, Search, Settings2, Square, X,
} from 'lucide-vue-next'
import EvidencePanel from './EvidencePanel.vue'
import LibraryView from './LibraryView.vue'
import { fetchReadiness, postQuery, RequestError } from './api'
import type { Mode, QueryResult, Readiness, ReplayCase } from './api'
import { answerParts, citationHref } from './reading'

interface Turn {
  id: number
  question: string
  mode: Mode
  replay?: ReplayCase
  state: 'waiting' | 'answered' | 'failed' | 'stopped'
  result?: QueryResult
  error?: RequestError
}

const replayCases = [
  { id: 'sufficient', title: '证据充分，直接回答', question: '一个证据充分的科研问题如何被回答？' },
  { id: 'corrected-gap', title: '发现缺口，补查后回答', question: '首次检索遗漏一个比较侧时如何纠错？' },
  { id: 'conservative-stop', title: '证据不足，停止推断', question: '外部依赖不可用且内部证据不足时如何处理？' },
] as const
type ReplayExample = typeof replayCases[number]
const suggestions = [
  { icon: BookOpen, label: '理解一篇论文', question: 'Voyager 的技能库如何支持持续学习？' },
  { icon: ListTree, label: '比较研究方法', question: 'CAMEL 和 MetaGPT 如何组织多智能体协作？' },
  { icon: Search, label: '查找实验依据', question: 'AgentBench 主要评估智能体的哪些能力？' },
]

const view = ref<'chat' | 'library'>('chat')
const draft = ref('')
const allowWeb = ref(false)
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
let readinessTimer: ReturnType<typeof setTimeout> | undefined
let mounted = false

const latest = computed(() => turns.value.at(-1))
const working = computed(() => latest.value?.state === 'waiting')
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
  void refreshReadiness()
})

onBeforeUnmount(() => {
  mounted = false
  clearTimeout(readinessTimer)
  pending?.controller.abort()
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

function showView(selected: 'chat' | 'library') {
  view.value = selected
  navigationOpen.value = false
  settingsOpen.value = false
}

function closeSettings() {
  settingsOpen.value = false
  settingsButton.value?.focus()
}

function scrollToLatest() {
  void nextTick(() => transcript.value?.scrollTo({ top: transcript.value.scrollHeight }))
}

function runReplay(example: ReplayExample) {
  showView('chat')
  void submit(example.question, example.id)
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
  stop()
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

function retryTurn(turn: Turn) {
  if (turn.replay) {
    void submit(turn.question, turn.replay)
  } else {
    draft.value = turn.question
    composer.value?.focus()
  }
}

async function submit(question: string, replay?: ReplayCase) {
  if (!question || working.value) return
  const id = ++sequence
  const controller = new AbortController()
  turns.value.push({ id, question, mode: replay ? 'replay' : 'live', replay, state: 'waiting' })
  const turn = turns.value[turns.value.length - 1]
  pending = { id, controller }
  if (!replay) draft.value = ''
  scrollToLatest()
  try {
    const result = await postQuery({
      question,
      mode: turn.mode,
      replay_case_id: replay,
      allow_web: allowWeb.value,
    }, controller.signal)
    if (pending?.id !== id) return
    turn.result = result
    turn.state = 'answered'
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
  submitDraft()
}

function displayedAnswer(result: QueryResult) {
  const answer = result.mode === 'replay'
    ? result.answer.replaceAll(' facet', '要点').replaceAll('Sparse 补检', '关键词补查').replaceAll('；', '。')
    : result.answer
  return answerParts(answer, result.citations)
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
        <button v-for="item in replayCases" :key="item.id" type="button" class="nav-item" :disabled="working"
          @click="runReplay(item)">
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
        </div>
      </header>

      <LibraryView v-if="view === 'library'" @activated="refreshReadiness" />
      <div v-show="view === 'chat'" ref="transcript" class="transcript" aria-label="对话记录" aria-live="polite">
        <div v-if="turns.length === 0" class="welcome">
          <span class="welcome-icon"><BookOpenText :size="30" :stroke-width="1.65" /></span>
          <h2>想从论文中了解什么？</h2>
          <div class="suggestions">
            <button v-for="item in suggestions" :key="item.label" type="button"
              @click="draft = item.question; composer?.focus()">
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
                <div class="answer-label"><strong>KG-CRAG</strong><span v-if="turn.mode === 'replay'">固定回放</span></div>
                <p v-if="turn.state === 'waiting'" class="status-message" role="status">{{ turn.mode === 'replay' ? '正在读取固定示例…' : '正在检索并检查证据…' }}</p>
                <p v-else-if="turn.state === 'stopped'" class="status-message">已停止此请求。</p>
                <div v-else-if="turn.error" class="error-message" role="alert">
                  <CircleAlert :size="18" />
                  <p>{{ turn.error.message }}</p>
                  <button v-if="turn.error.retryable" type="button" :disabled="working" @click="retryTurn(turn)">{{ turn.replay ? '重试' : '重新编辑' }}</button>
                </div>
                <template v-else-if="turn.result">
                  <p class="answer-text"><template v-for="(part, index) in displayedAnswer(turn.result)" :key="index"><a
                    v-if="part.citation && citationHref(turn.result.mode, part.citation)" class="inline-citation"
                    :href="citationHref(turn.result.mode, part.citation)" target="_blank" rel="noopener noreferrer"
                    :aria-label="`${part.citation.title}，在新标签页打开原文`">{{ part.text }}</a><button v-else-if="part.citation"
                    class="inline-citation" type="button" @click="openEvidence(turn, $event, part.citation.citation_id)"
                  >{{ part.text }}</button><template v-else>{{ part.text }}</template></template></p>
                  <div v-if="turn.result.citations.length" class="answer-citations">
                    <template v-for="(citation, index) in turn.result.citations" :key="citation.citation_id">
                      <a v-if="citationHref(turn.result.mode, citation)" :href="citationHref(turn.result.mode, citation)"
                        target="_blank" rel="noopener noreferrer">
                        <span>{{ index + 1 }}</span>{{ citation.title }}<small>{{ citation.external ? '外部网页 ↗' : 'PDF ↗' }}</small>
                      </a>
                      <button v-else type="button" @click="openEvidence(turn, $event, citation.citation_id)">
                        <span>{{ index + 1 }}</span>{{ citation.title }}<small>{{ turn.result.mode === 'replay' ? '示例' : '证据' }}</small>
                      </button>
                    </template>
                  </div>
                  <button type="button" class="show-evidence" @click="openEvidence(turn, $event)"><ListTree :size="16" /> 查看证据与检索过程</button>
                </template>
              </div>
            </div>
          </article>
        </div>
      </div>

      <form v-show="view === 'chat'" class="composer-region" @submit.prevent="submitDraft">
        <div class="composer">
          <textarea ref="composer" v-model="draft" aria-label="输入科研问题" placeholder="关于科研文献，问一个问题…" rows="2" maxlength="2000" @keydown="onComposerKey"></textarea>
          <div class="composer-actions">
            <div class="composer-options">
              <div class="settings" @keydown.esc.stop="closeSettings">
                <button ref="settingsButton" type="button" class="settings-button" :aria-expanded="settingsOpen"
                  :aria-controls="settingsOpen ? 'workbench-query-settings' : undefined" @click="settingsOpen = !settingsOpen">
                  <Settings2 :size="16" /><span>问答设置</span><ChevronUp :size="14" />
                </button>
                <div v-if="settingsOpen" id="workbench-query-settings" class="settings-popover">
                  <div class="popover-heading"><strong>问答设置</strong><button type="button" class="icon-button" aria-label="关闭问答设置" @click="closeSettings"><X :size="16" /></button></div>
                  <label class="check"><input v-model="allowWeb" type="checkbox" /> 允许补查外部网页</label>
                </div>
              </div>
              <span v-if="allowWeb">已允许网页补查</span>
            </div>
            <button v-if="working" type="button" class="send-button" aria-label="停止请求" @click="stop"><Square :size="15" fill="currentColor" /></button>
            <button v-else type="submit" class="send-button" aria-label="发送问题" :disabled="!draft.trim()"><ArrowUp :size="20" /></button>
          </div>
        </div>
      </form>
    </main>

    <EvidencePanel v-if="view === 'chat' && evidenceTurn?.result" :key="evidenceTurn.id" :result="evidenceTurn.result"
      :selected-citation="activeCitation" @close="closeEvidence" />
  </div>
</template>
