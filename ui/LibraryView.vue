<script setup lang="ts">
import { computed, onBeforeUnmount, onDeactivated, onMounted, ref, watch } from 'vue'
import { ArrowLeft, ArrowRight, BookOpenText, FileText, ListOrdered, Search, Trash2, UploadCloud, X } from 'lucide-vue-next'
import { RequestError } from './api'
import { cancelQueuedBuild, createBuild, deleteDocument, deleteIndex, getDocument, listDocuments, loadBuild, stageLabel, uploadPdf, waitingBuilds } from './library'
import type { Build, LibraryDocument, LibraryPage, UploadProgress } from './library'
import { libraryPageCount, libraryPageOffset, libraryPageSize, parseLibraryPage } from './pagination'
import { readerHref } from './reading'

const props = defineProps<{ paperId?: string }>()
const emit = defineEmits<{ activated: []; selected: [paperId?: string] }>()
const page = ref<LibraryPage>()
const selected = ref<LibraryDocument>()
const build = ref<Build>()
const queueDialog = ref<HTMLDialogElement>()
const currentPage = ref(1)
const pageInput = ref('1')
const pageInputError = ref(false)
const loading = ref(true)
const busy = ref(false)
const deletingDocument = ref(false)
const uploadState = ref<UploadProgress>()
const uploadName = ref('')
const error = ref('')
const progressError = ref('')
const notice = ref('')
const search = ref('')
let searchTimer: ReturnType<typeof setTimeout> | undefined
const fileInput = ref<HTMLInputElement>()
let polling: ReturnType<typeof setTimeout> | undefined
let selection = 0
let jobVersion = 0
let pageRequest = 0
// 构建轮询刷新列表时跟随正在加载的页码。
let requestedPage = 1

const inProgress = computed(() => build.value && !['ready', 'failed', 'interrupted', 'cancelled'].includes(build.value.stage))
const queued = computed(() => waitingBuilds(page.value, build.value))
const processing = computed(() => !!inProgress.value || queued.value.length > 0)
const pendingCount = computed(() => queued.value.length + (inProgress.value && build.value?.stage !== 'queued' ? 1 : 0))
const selectedPending = computed(() => selected.value && (
  (inProgress.value && build.value?.paper_id === selected.value.paper_id)
  || queued.value.some(job => job.paper_id === selected.value?.paper_id)
))
const totalPages = computed(() => libraryPageCount(page.value?.total ?? 0))

function openQueue() {
  const dialog = queueDialog.value
  if (!dialog) return
  const listWidth = document.querySelector('.document-list')?.getBoundingClientRect().width ?? 800
  const width = Math.min(900, listWidth * .94, window.innerWidth - 32)
  dialog.style.width = `${width}px`
  dialog.style.height = `${Math.min(480, width * .68, window.innerHeight * .72)}px`
  dialog.showModal()
}

function membership(document: LibraryDocument) {
  if (document.build_stage && !['ready', 'cancelled'].includes(document.build_stage)) return stageLabel[document.build_stage]
  if (document.indexed) return '已入索引'
  if (page.value?.index_status === 'unverified') return '索引状态待确认'
  if (page.value?.index_status === 'missing') return '尚无索引'
  return '未入索引'
}

function showError(cause: unknown) {
  error.value = cause instanceof RequestError ? cause.message : '文献库请求失败。'
}

async function refresh(target = requestedPage, background = false, followBuild = true) {
  if (background && loading.value) return
  requestedPage = target
  const request = ++pageRequest
  if (!background) loading.value = true
  try {
    const query = search.value
    const result = await listDocuments(libraryPageOffset(target), libraryPageSize, query)
    if (request !== pageRequest) return
    const visiblePage = Math.min(target, libraryPageCount(result.total))
    const visibleResult = visiblePage === target
      ? result
      : await listDocuments(libraryPageOffset(visiblePage), libraryPageSize, query)
    if (request !== pageRequest) return
    page.value = visibleResult
    const current = visibleResult.items.find(item => item.paper_id === selected.value?.paper_id)
    if (current) selected.value = current
    const finishedId = build.value && ['ready', 'failed', 'interrupted', 'cancelled'].includes(build.value.stage)
      ? build.value.build_id : undefined
    const task = [visibleResult.active_build, ...(visibleResult.build_queue ?? [])]
      .find(candidate => candidate && candidate.build_id !== finishedId)
    if (followBuild && task && task.build_id === build.value?.build_id) build.value = task
    if (followBuild && task && task.build_id !== build.value?.build_id) {
      track(task)
    }
    currentPage.value = visiblePage
    requestedPage = visiblePage
    pageInput.value = String(visiblePage)
    pageInputError.value = false
  } catch (cause) {
    if (request === pageRequest) {
      requestedPage = currentPage.value
      showError(cause)
    }
  } finally {
    if (request === pageRequest) loading.value = false
  }
}

function paginate(next: number) {
  if (loading.value) return
  pageInputError.value = false
  error.value = ''
  if (next === currentPage.value) {
    pageInput.value = String(next)
    return
  }
  void refresh(next)
}

watch(search, () => {
  pageRequest++
  clearTimeout(searchTimer)
  searchTimer = setTimeout(() => void refresh(1), 250)
})

function jumpToPage() {
  const next = parseLibraryPage(pageInput.value, totalPages.value)
  if (next === undefined) {
    pageInputError.value = true
    return
  }
  paginate(next)
}

function track(task: Build) {
  clearTimeout(polling)
  progressError.value = ''
  build.value = task
  void observe(task.build_id, ++jobVersion)
}

async function observe(buildId: string, version: number) {
  try {
    const result = await loadBuild(buildId)
    if (version !== jobVersion) return
    progressError.value = ''
    build.value = result
    if (result.stage === 'ready' || result.stage === 'cancelled') {
      if (result.stage === 'cancelled') notice.value = result.message || '已停止处理。'
      if (result.stage === 'ready' && result.operation === 'delete_index') notice.value = '索引已删除，PDF 保留，旧引用已失效。'
      if (result.stage === 'ready' && result.operation === 'delete') notice.value = '文献已删除，旧引用已失效。'
      if (result.operation === 'delete' && selected.value?.paper_id === result.paper_id) selected.value = undefined
      await refresh()
      if (build.value?.build_id === result.build_id) build.value = undefined
      const document = selected.value
      const selectedVersion = selection
      if (document) {
        const current = await getDocument(document.paper_id)
        if (selectedVersion === selection) selected.value = current
      }
      if (result.stage === 'ready' && (result.operation === 'delete' || result.operation === 'delete_index' || result.auto_activate)) emit('activated')
      return
    }
    if (inProgress.value) {
      await refresh(requestedPage, true, false)
      if (version !== jobVersion) return
      polling = setTimeout(() => void observe(buildId, version), 1500)
    }
    else await refresh()
  } catch (cause) {
    if (version === jobVersion) {
      if (inProgress.value) {
        progressError.value = '暂时无法读取处理进度，正在重试…'
        polling = setTimeout(() => void observe(buildId, version), 3000)
      } else showError(cause)
    }
  }
}

async function selectDocument(document: LibraryDocument, updateRoute = true) {
  if (updateRoute) emit('selected', document.paper_id)
  const version = ++selection
  error.value = ''
  selected.value = document
  if (!inProgress.value) build.value = undefined
  try {
    const current = await getDocument(document.paper_id)
    if (version !== selection) return
    selected.value = current
    if (current.latest_build_id && !inProgress.value) {
      const previous = await loadBuild(current.latest_build_id)
      if (version !== selection || inProgress.value) return
      if (!['ready', 'failed', 'interrupted', 'cancelled'].includes(previous.stage)) track(previous)
      else if (previous.stage !== 'ready' && previous.stage !== 'cancelled') build.value = previous
    }
  } catch (cause) {
    if (version === selection) showError(cause)
  }
}

async function importFile(event: Event) {
  const input = event.currentTarget as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  const initialSelection = selection
  busy.value = true
  uploadName.value = file.name
  uploadState.value = { phase: 'uploading', percent: 0 }
  error.value = ''
  try {
    const document = await uploadPdf(file, state => { uploadState.value = state })
    await refresh(1)
    if (selection === initialSelection) await selectDocument(document)
    uploadState.value = { phase: 'completed', percent: 100 }
  } catch (cause) {
    uploadState.value = { phase: 'failed', percent: 0 }
    showError(cause)
  } finally {
    busy.value = false
  }
}

async function startBuild() {
  if (!selected.value) return
  busy.value = true
  error.value = ''
  try {
    const result = await createBuild(selected.value.paper_id)
    if (!inProgress.value) track(result)
    await refresh()
  } catch (cause) {
    showError(cause)
  } finally {
    busy.value = false
  }
}

async function removeSelected(indexOnly = false) {
  const document = selected.value
  if (!document || busy.value) return
  if (processing.value) { error.value = '请先停止或完成当前处理任务，并取消等待项后再删除。'; return }
  if (!window.confirm(indexOnly ? `删除“${document.title}”的索引？PDF 和文献保留；旧引用将失效，可重新构建索引。` : `删除“${document.title}”？文献将退出文献库和检索；历史回答保留，其中的原文引用将失效。`)) return
  deletingDocument.value = true
  busy.value = true
  error.value = ''
  try {
    const result = await (indexOnly ? deleteIndex(document.paper_id) : deleteDocument(document.paper_id))
    track(result)
  } catch (cause) { showError(cause) }
  finally { busy.value = false; deletingDocument.value = false }
}

async function cancelWaiting(task: Build) {
  busy.value = true
  try {
    const result = await cancelQueuedBuild(task.build_id)
    if (result.stop_requested) { build.value = result; notice.value = result.message || '正在停止…'; return }
    if (build.value?.build_id === task.build_id) {
      jobVersion++
      clearTimeout(polling)
      build.value = undefined
    }
    await refresh()
  } catch (cause) { showError(cause) }
  finally { busy.value = false }
}

watch(() => props.paperId, async id => {
  const version = ++selection
  if (!id) { selected.value = undefined; return }
  try { const document = await getDocument(id); if (version === selection) await selectDocument(document, false) }
  catch (cause) { if (version === selection) showError(cause) }
}, { immediate: true })
onMounted(refresh)
onDeactivated(() => queueDialog.value?.close())
onBeforeUnmount(() => {
  queueDialog.value?.close()
  pageRequest++
  selection++
  jobVersion++
  clearTimeout(polling)
  clearTimeout(searchTimer)
})
</script>

<template>
  <section class="library-view" aria-labelledby="library-heading">
    <div class="library-heading">
      <h2 id="library-heading">文献库</h2>
      <div class="document-actions">
        <label class="search-input library-search"><Search :size="17" /><input v-model="search" type="search" maxlength="200" placeholder="搜索文献标题或编号" aria-label="搜索文献标题或编号" /></label>
        <input ref="fileInput" type="file" accept="application/pdf,.pdf" aria-label="选择 PDF" hidden @change="importFile" />
        <button class="primary-button" type="button" :disabled="busy" @click="fileInput?.click()"><UploadCloud :size="17" /> 上传 PDF</button>
        <button class="secondary-button" type="button" aria-haspopup="dialog" @click="openQueue"><ListOrdered :size="17" /> 索引队列<span class="queue-count">{{ pendingCount }}</span></button>
      </div>
    </div>
    <div v-if="uploadState" class="upload-state" role="status">
      <span>{{ uploadName }} · {{ uploadState.phase === 'uploading' ? `上传中 ${uploadState.percent}%` : uploadState.phase === 'validating' ? '正在校验 PDF…' : uploadState.phase === 'completed' ? '上传完成' : '上传未完成' }}</span>
      <progress v-if="uploadState.phase === 'uploading'" :value="uploadState.percent" max="100" aria-label="PDF 上传进度"></progress>
      <progress v-else-if="uploadState.phase === 'validating'" aria-label="正在校验 PDF"></progress>
    </div>
    <p v-if="error" class="library-error" role="alert">{{ error }}</p>
    <p v-if="notice" class="muted" role="status">{{ notice }}</p>
    <dialog ref="queueDialog" class="queue-dialog" aria-labelledby="queue-heading">
      <header class="queue-dialog-header"><h3 id="queue-heading">索引处理队列</h3><button type="button" class="icon-button" aria-label="关闭索引队列" autofocus @click="queueDialog?.close()"><X :size="19" /></button></header>
      <div class="library-queue" role="status">
      <section class="queue-section" aria-labelledby="queue-active-heading">
      <h4 id="queue-active-heading">正在构建</h4>
      <div v-if="inProgress && build?.stage !== 'queued'" class="queue-active">
        <div class="queue-active-heading"><strong>{{ build?.title || '当前文献' }}</strong><button v-if="!build?.operation || build.operation === 'build'" type="button" class="danger-button" :disabled="busy || build?.stop_requested || build?.stage === 'activating'" @click="cancelWaiting(build!)">{{ build?.stop_requested ? '正在停止…' : '停止处理' }}</button></div>
        <p>{{ build?.stop_requested ? '等待当前解析或模型批次完成后停止' : stageLabel[build!.stage] }} · {{ Math.round(build?.progress_percent ?? 0) }}%</p>
        <progress :value="build?.progress_percent ?? 0" max="100" aria-label="文献处理进度"></progress>
      </div>
      <p v-else class="muted">当前没有正在构建的文献。</p>
      </section>
      <section class="queue-section" aria-labelledby="queue-waiting-heading">
      <h4 id="queue-waiting-heading">等待构建</h4>
      <ol v-if="queued.length">
        <li v-for="(task, index) in queued" :key="task.build_id"><span>{{ index + 1 }}. {{ task.title || '文献' }}</span><button type="button" class="secondary-button" :disabled="busy" @click="cancelWaiting(task)">取消排队</button></li>
      </ol>
      <p v-else class="muted">暂无等待构建的文献。</p>
      </section>
      <span v-if="progressError">{{ progressError }}</span>
      </div>
    </dialog>
    <div class="library-grid">
      <div class="document-list">
        <p v-if="loading && !page" class="muted" role="status">正在读取文献…</p>
        <p v-else-if="!page?.items.length" class="muted">{{ search.trim() ? '没有匹配的文献。' : '暂无文献。' }}</p>
        <button v-for="document in page?.items" :key="document.paper_id" type="button" class="document-row"
          :disabled="deletingDocument || (build?.operation === 'delete' && inProgress)"
          :aria-pressed="selected?.paper_id === document.paper_id" @click="selectDocument(document)">
          <span class="citation-icon"><FileText :size="16" /></span>
          <div><strong>{{ document.title }}</strong><span>{{ document.source === 'upload' ? '本地上传' : '项目语料' }}</span></div>
          <small :class="{ indexed: document.indexed }">{{ membership(document) }}</small>
        </button>
        <nav v-if="page && totalPages > 1" class="pagination" aria-label="文献分页">
          <p class="page-count" aria-live="polite">共 {{ page.total }} 篇</p>
          <div class="pagination-controls">
            <button class="icon-button" type="button" aria-label="上一页文献" :disabled="currentPage === 1 || loading" @click="paginate(currentPage - 1)"><ArrowLeft :size="17" /></button>
            <span aria-live="polite">第 {{ currentPage }} / {{ totalPages }} 页</span>
            <button class="icon-button" type="button" aria-label="下一页文献" :disabled="currentPage === totalPages || loading" @click="paginate(currentPage + 1)"><ArrowRight :size="17" /></button>
          </div>
          <form class="pagination-jump" @submit.prevent="jumpToPage">
            <input v-model.trim="pageInput" type="text" inputmode="numeric" aria-label="跳转页码"
              :disabled="loading" :aria-invalid="pageInputError || undefined"
              :aria-describedby="pageInputError ? 'pagination-error' : undefined" @input="pageInputError = false" />
            <button class="secondary-button" type="submit" :disabled="loading">跳转</button>
          </form>
          <p v-if="pageInputError" id="pagination-error" class="pagination-error" role="alert">请输入 1 至 {{ totalPages }} 之间的整数页码。</p>
        </nav>
      </div>
      <aside class="document-detail" aria-label="文献详情">
        <p v-if="!selected" class="muted">请选择文献。</p>
        <template v-else>
          <h3>{{ selected.title }}</h3>
          <p class="muted">{{ selected.page_count ? `${selected.page_count} 页 · ` : '' }}{{ membership(selected) }}</p>
          <div class="document-actions">
            <div class="document-primary-actions">
            <a v-if="selected.pdf_available" class="secondary-button" :href="readerHref({ paperId: selected.paper_id })"
              target="_blank" rel="noopener noreferrer"><BookOpenText :size="16" /> 打开PDF</a>
            <button v-if="page?.build_enabled" type="button" class="primary-button" :disabled="busy || !!selectedPending || !selected.pdf_available || build?.operation === 'delete' && !!inProgress"
              @click="startBuild">{{ selectedPending ? '已在队列' : processing ? '加入索引队列' : selected.indexed ? '重新构建索引' : '构建索引' }}</button>
            </div>
            <button v-if="selected.indexed" type="button" class="danger-button" :disabled="busy" title="仅移除索引，保留 PDF" @click="removeSelected(true)"><Trash2 :size="16" /> 删除索引</button>
            <button type="button" class="danger-button" :disabled="busy" @click="removeSelected(false)"><Trash2 :size="16" /> 删除文献</button>
          </div>
          <p v-if="!selected.pdf_available" class="muted">此文献没有可读取的本地原文。</p>
          <div v-if="build && !inProgress && build.paper_id === selected.paper_id" class="build-state" role="status">
            <strong>{{ build.operation === 'delete' || build.operation === 'delete_index' ? '删除未完成，请重试' : stageLabel[build.stage] }}</strong>
          </div>
        </template>
      </aside>
    </div>
  </section>
</template>
