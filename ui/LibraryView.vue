<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { ArrowLeft, ArrowRight, BookOpenText, Database, FileText, UploadCloud } from 'lucide-vue-next'
import { RequestError } from './api'
import { activateSnapshot, createBuild, getDocument, listDocuments, loadBuild, stageLabel, uploadPdf } from './library'
import type { Build, LibraryDocument, LibraryPage, ReaderTarget } from './library'

const emit = defineEmits<{ preview: [target: ReaderTarget]; activated: [] }>()
const page = ref<LibraryPage>()
const selected = ref<LibraryDocument>()
const build = ref<Build>()
const offset = ref(0)
const size = 12
const loading = ref(true)
const busy = ref(false)
const error = ref('')
const fileInput = ref<HTMLInputElement>()
let polling: ReturnType<typeof setTimeout> | undefined
let selection = 0

const inProgress = computed(() => build.value && !['ready', 'failed', 'interrupted'].includes(build.value.stage))

function showError(cause: unknown) {
  error.value = cause instanceof RequestError ? cause.message : '文献库请求失败。'
}

async function refresh() {
  loading.value = true
  try {
    page.value = await listDocuments(offset.value, size)
  } catch (cause) {
    showError(cause)
  } finally {
    loading.value = false
  }
}

async function paginate(next: number) {
  offset.value = next
  error.value = ''
  await refresh()
}

async function observe(buildId: string, version: number) {
  try {
    const result = await loadBuild(buildId)
    if (version !== selection) return
    build.value = result
    if (inProgress.value) polling = setTimeout(() => void observe(buildId, version), 1500)
    else await refresh()
  } catch (cause) {
    if (version === selection) showError(cause)
  }
}

async function selectDocument(document: LibraryDocument) {
  const version = ++selection
  clearTimeout(polling)
  error.value = ''
  selected.value = document
  build.value = undefined
  try {
    const current = await getDocument(document.paper_id)
    if (version !== selection) return
    selected.value = current
    if (current.latest_build_id) await observe(current.latest_build_id, version)
  } catch (cause) {
    if (version === selection) showError(cause)
  }
}

async function importFile(event: Event) {
  const input = event.currentTarget as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  busy.value = true
  error.value = ''
  try {
    const document = await uploadPdf(file)
    offset.value = 0
    await refresh()
    await selectDocument(document)
  } catch (cause) {
    showError(cause)
  } finally {
    busy.value = false
  }
}

async function startBuild() {
  if (!selected.value) return
  const version = selection
  busy.value = true
  error.value = ''
  try {
    const result = await createBuild(selected.value.paper_id)
    if (version !== selection) return
    build.value = result
    await observe(result.build_id, version)
  } catch (cause) {
    showError(cause)
  } finally {
    busy.value = false
  }
}

async function activate(snapshot: string) {
  busy.value = true
  error.value = ''
  try {
    await activateSnapshot(snapshot)
    await refresh()
    if (selected.value) await selectDocument(selected.value)
    emit('activated')
  } catch (cause) {
    showError(cause)
  } finally {
    busy.value = false
  }
}

onMounted(refresh)
onBeforeUnmount(() => {
  selection++
  clearTimeout(polling)
})
</script>

<template>
  <section class="library-view" aria-labelledby="library-heading">
    <div class="library-heading">
      <div><h2 id="library-heading">文献库</h2><p class="muted">浏览论文原文，或将本地 PDF 加入问答索引。</p></div>
      <input ref="fileInput" type="file" accept="application/pdf,.pdf" aria-label="选择 PDF" hidden @change="importFile" />
      <button class="primary-button" type="button" :disabled="busy" @click="fileInput?.click()"><UploadCloud :size="17" /> 上传 PDF</button>
    </div>
    <div v-if="page" class="snapshot-bar">
      <Database :size="17" />
      <div><strong>当前索引</strong><span :title="page.active_snapshot ?? ''">{{ page.active_snapshot ? page.active_snapshot.slice(0, 12) : '暂无已启用索引' }}</span></div>
      <button v-if="page.previous_snapshot" class="secondary-button" type="button" :disabled="busy" @click="activate(page.previous_snapshot)">恢复上一版本</button>
    </div>
    <p v-if="error" class="library-error" role="alert">{{ error }}</p>
    <div class="library-grid">
      <div class="document-list">
        <p v-if="loading && !page" class="muted" role="status">正在读取文献…</p>
        <p v-else-if="!page?.items.length" class="muted">暂无文献。</p>
        <button v-for="document in page?.items" :key="document.paper_id" type="button" class="document-row"
          :aria-pressed="selected?.paper_id === document.paper_id" @click="selectDocument(document)">
          <span class="citation-icon"><FileText :size="16" /></span>
          <div><strong>{{ document.title }}</strong><span>{{ document.source === 'upload' ? '本地上传' : '项目语料' }}</span></div>
          <small>{{ document.searchable ? '可检索' : document.build_stage ? stageLabel[document.build_stage] : '未入索引' }}</small>
        </button>
        <div v-if="page && page.total > size" class="pagination">
          <button class="icon-button" type="button" aria-label="上一页文献" :disabled="offset === 0 || loading" @click="paginate(offset - size)"><ArrowLeft :size="17" /></button>
          <span>{{ offset + 1 }}–{{ Math.min(offset + size, page.total) }} / {{ page.total }}</span>
          <button class="icon-button" type="button" aria-label="下一页文献" :disabled="offset + size >= page.total || loading" @click="paginate(offset + size)"><ArrowRight :size="17" /></button>
        </div>
      </div>
      <aside class="document-detail" aria-label="文献详情">
        <p v-if="!selected" class="muted">选择一篇文献，查看原文和构建状态。</p>
        <template v-else>
          <h3>{{ selected.title }}</h3>
          <p class="muted">{{ selected.page_count ? `${selected.page_count} 页 · ` : '' }}{{ selected.searchable ? '在当前索引中' : '尚未进入当前索引' }}</p>
          <div class="document-actions">
            <button type="button" class="secondary-button" :disabled="!selected.pdf_available"
              @click="emit('preview', { paperId: selected.paper_id, title: selected.title, page: 1 })"><BookOpenText :size="16" /> 预览原文</button>
            <button type="button" class="primary-button" :disabled="!page?.build_enabled || busy || inProgress || !selected.pdf_available || selected.searchable"
              @click="startBuild">{{ build?.retryable ? '重试构建' : '构建索引' }}</button>
          </div>
          <p v-if="!selected.pdf_available" class="muted">此文献没有可读取的本地原文。</p>
          <p v-if="!page?.build_enabled" class="muted">已关闭实时问答。启用实时配置后可构建索引。</p>
          <div v-if="build" class="build-state" role="status">
            <strong>{{ build.stage === 'ready' && !selected.searchable ? '待启用' : stageLabel[build.stage] }}</strong>
            <p v-if="build.message">{{ build.message }}</p>
            <progress v-if="inProgress" aria-label="正在构建索引"></progress>
            <button v-if="build.stage === 'ready' && build.candidate_snapshot && !selected.searchable"
              type="button" class="primary-button" :disabled="busy" @click="activate(build.candidate_snapshot)">启用新索引</button>
          </div>
        </template>
      </aside>
    </div>
  </section>
</template>
