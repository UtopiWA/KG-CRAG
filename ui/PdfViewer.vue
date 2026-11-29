<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ChevronLeft, ChevronRight, Maximize, Minimize, Minus, Plus } from 'lucide-vue-next'
import { getDocument as openPdf, GlobalWorkerOptions, TextLayer } from 'pdfjs-dist'
import type { PDFDocumentProxy, RenderTask } from 'pdfjs-dist'
import workerUrl from 'pdfjs-dist/build/pdf.worker.min.mjs?url'
import 'pdfjs-dist/web/pdf_viewer.css'
import { pdfUrl } from './library'
import type { ReaderTarget } from './reading'
import { matchingTextSpans } from './reading'

const props = defineProps<{ target: ReaderTarget }>()
GlobalWorkerOptions.workerSrc = workerUrl

const title = ref('PDF 阅读器')
const canvas = ref<HTMLCanvasElement>()
const textContainer = ref<HTMLDivElement>()
const surface = ref<HTMLDivElement>()
const page = ref(1)
const citationPage = ref(props.target.page)
const pageInput = ref(1)
const pageCount = ref(0)
const scale = ref(1)
const error = ref('')
const status = ref('正在读取 PDF…')
const highlightStatus = ref('')
const regions = ref<{ left: number; top: number; width: number; height: number }[]>([])
interface TableRegion {
  text: string
  bbox?: { x0: number; y0: number; x1: number; y1: number }
}
const regionCache = new Map<number, TableRegion[]>()
const fullscreenSupported = document.fullscreenEnabled
const fullscreen = ref(Boolean(document.fullscreenElement))
const fullscreenError = ref('')
let pdf: PDFDocumentProxy | undefined
let documentTask: ReturnType<typeof openPdf> | undefined
let renderTask: RenderTask | undefined
let textLayer: TextLayer | undefined
let rendering = 0
let destroyed = false
const pageUnavailable = computed(() => props.target.citation && (
  props.target.page == null || props.target.page < 1 || props.target.page > pageCount.value
))

function syncFullscreen() {
  fullscreen.value = Boolean(document.fullscreenElement)
}

async function toggleFullscreen() {
  fullscreenError.value = ''
  try {
    if (fullscreen.value) await document.exitFullscreen()
    else await document.documentElement.requestFullscreen()
  } catch {
    fullscreenError.value = '浏览器未能切换全屏，可以继续在本标签页阅读。'
  }
}

function goTo(number: number) {
  if (!Number.isInteger(number) || number < 1 || number > pageCount.value) {
    pageInput.value = page.value
    return
  }
  page.value = number
  pageInput.value = number
}

async function renderPage() {
  regions.value = []
  const token = ++rendering
  renderTask?.cancel()
  textLayer?.cancel()
  const source = pdf
  if (!source) return
  status.value = '正在渲染页面…'
  try {
    const current = await source.getPage(page.value)
    if (token !== rendering || !canvas.value || !textContainer.value || !surface.value) return
    const viewport = current.getViewport({ scale: scale.value })
    const ratio = Math.min(window.devicePixelRatio || 1, 2,
      Math.sqrt(8_000_000 / (viewport.width * viewport.height)),
      8192 / Math.max(viewport.width, viewport.height))
    const context = canvas.value.getContext('2d')
    if (!context) throw new Error('Canvas unavailable')
    canvas.value.width = Math.floor(viewport.width * ratio)
    canvas.value.height = Math.floor(viewport.height * ratio)
    canvas.value.style.width = `${viewport.width}px`
    canvas.value.style.height = `${viewport.height}px`
    surface.value.style.setProperty('--scale-factor', String(viewport.scale))
    surface.value.style.setProperty('--total-scale-factor', String(viewport.scale))
    textContainer.value.replaceChildren()
    renderTask = current.render({ canvas: canvas.value, canvasContext: context, viewport,
      transform: [ratio, 0, 0, ratio, 0, 0] })
    textLayer = new TextLayer({ textContentSource: current.streamTextContent(), container: textContainer.value, viewport })
    await Promise.all([renderTask.promise, textLayer.render()])
    if (token === rendering) {
      status.value = ''
      highlightStatus.value = ''
      if (props.target.quote && page.value === citationPage.value) {
        const spans = [...textContainer.value.querySelectorAll<HTMLSpanElement>('span')]
        const matches = matchingTextSpans(spans.map(span => span.textContent || ''), props.target.quote)
        for (const index of matches) spans[index]?.classList.add('evidence-highlight')
        highlightStatus.value = matches.length ? '已高亮引用原文。' : '本页未匹配到引用摘录，可继续核对原文。'
        spans[matches[0] ?? -1]?.scrollIntoView({ block: 'center' })
        if (!matches.length) {
          try {
            const located = await fetch('/v1/library/documents/by-id/locate', {
              method: 'POST', headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ paper_id: props.target.paperId, page: page.value, quote: props.target.quote }),
            })
            if (token !== rendering) return
            if (located.ok) {
              const location = await located.json()
              if (token !== rendering) return
              if (location.page && location.page !== page.value) {
                citationPage.value = location.page
                goTo(location.page)
                return
              }
              if (location.regions?.length) {
                regions.value = location.regions.map((box: NonNullable<TableRegion['bbox']>) => {
                  const rectangle = viewport.convertToViewportRectangle([
                    box.x0, current.view[3]! - box.y1, box.x1, current.view[3]! - box.y0,
                  ]) as [number, number, number, number]
                  return {
                    left: Math.min(rectangle[0], rectangle[2]), top: Math.min(rectangle[1], rectangle[3]),
                    width: Math.abs(rectangle[2] - rectangle[0]), height: Math.abs(rectangle[3] - rectangle[1]),
                  }
                })
                highlightStatus.value = '已定位引用原文区域。'
                return
              }
            }
            let tables = regionCache.get(page.value)
            if (!tables) {
              const query = new URLSearchParams({ paper_id: props.target.paperId, page: String(page.value) })
              const response = await fetch('/v1/library/documents/by-id/tables?' + query)
              if (!response.ok) return
              tables = (await response.json()).tables as TableRegion[]
              if (regionCache.size >= 8) regionCache.delete(regionCache.keys().next().value!)
              regionCache.set(page.value, tables)
            }
            if (token !== rendering) return
            const normalize = (text: string) => text.normalize('NFKC').replace(/\s/g, '').toLowerCase()
            const quote = normalize(props.target.quote.replace(/(?:…|\.{3})\s*$/, ''))
            const table = tables.find(item => quote.length >= 8 && normalize(item.text).includes(quote))
            if (table?.bbox) {
              const { x0, y0, x1, y1 } = table.bbox
              const height = current.view[3]!
              const rectangle = viewport.convertToViewportRectangle([x0, height - y1, x1, height - y0])
              const [a, b, c, d] = rectangle as [number, number, number, number]
              regions.value = [{ left: Math.min(a, c), top: Math.min(b, d), width: Math.abs(c - a), height: Math.abs(d - b) }]
              highlightStatus.value = '已高亮引用表格区域。'
            }
          } catch { /* 匹配失败时继续保留原文阅读。 */ }
        }
      }
    }
  } catch {
    if (token === rendering) {
      status.value = ''
      error.value = '此页暂时无法渲染。'
    }
  }
}

watch([page, scale], () => {
  error.value = ''
  void renderPage()
})

onMounted(async () => {
  document.addEventListener('fullscreenchange', syncFullscreen)
  try {
    const availability = await fetch('/v1/library/documents/by-id?' + new URLSearchParams({ paper_id: props.target.paperId, citation: String(!!props.target.citation) }))
    if (destroyed) return
    if (availability.status === 410) {
      status.value = ''
      error.value = '文献或其索引已删除，引用已失效。历史回答仍然保留。'
      return
    }
    if (availability.ok) {
      const item = await availability.json()
      title.value = item.title
      document.title = `${item.title} · PDF 阅读`
    }
    documentTask = openPdf({
      url: pdfUrl(props.target.paperId, props.target.citation), isEvalSupported: false, useSystemFonts: true, maxImageSize: 16_777_216,
    })
    const loaded = await documentTask.promise
    if (destroyed) return
    pdf = loaded
    pageCount.value = loaded.numPages
    if (!pageUnavailable.value) goTo(props.target.page ?? 1)
    await nextTick()
    if (rendering === 0) await renderPage()
  } catch (cause) {
    if (!destroyed) {
      status.value = ''
      error.value = (cause as {status?:number} | undefined)?.status === 410 ? '该文献已删除，引用已失效。历史回答仍然保留。' : '找不到已校验的本地 PDF，或文件暂时无法读取。'
    }
  }
})

onBeforeUnmount(() => {
  destroyed = true
  document.removeEventListener('fullscreenchange', syncFullscreen)
  rendering++
  renderTask?.cancel()
  textLayer?.cancel()
  void documentTask?.destroy().catch(() => {})
})
</script>

<template>
  <main class="pdf-reader" aria-labelledby="pdf-title">
    <header><a href="/" class="secondary-button">工作台</a><h1 id="pdf-title">{{ title }}</h1></header>
    <div v-if="pageCount" class="pdf-toolbar">
      <button type="button" class="icon-button" aria-label="上一页" :disabled="page <= 1" @click="goTo(page - 1)"><ChevronLeft :size="19" /></button>
      <form @submit.prevent="goTo(Number(pageInput))"><input v-model.number="pageInput" aria-label="PDF 页码" type="number" min="1" :max="pageCount" @change="goTo(Number(pageInput))" /><span> / {{ pageCount }}</span></form>
      <button type="button" class="icon-button" aria-label="下一页" :disabled="page >= pageCount" @click="goTo(page + 1)"><ChevronRight :size="19" /></button>
      <button type="button" class="icon-button" aria-label="缩小" :disabled="scale <= .35" @click="scale = Math.max(.35, scale - .15)"><Minus :size="17" /></button>
      <span>{{ Math.round(scale * 100) }}%</span>
      <button type="button" class="icon-button" aria-label="放大" :disabled="scale >= 2" @click="scale = Math.min(2, scale + .15)"><Plus :size="17" /></button>
      <button v-if="fullscreenSupported" type="button" class="secondary-button pdf-fullscreen" @click="toggleFullscreen">
        <component :is="fullscreen ? Minimize : Maximize" :size="17" /> {{ fullscreen ? '退出全屏' : '全屏' }}
      </button>
    </div>
    <p v-if="fullscreenError" class="pdf-notice" role="status">{{ fullscreenError }}</p>
    <p v-if="highlightStatus" class="pdf-notice" role="status">{{ highlightStatus }}</p>
    <p v-if="pageCount && pageUnavailable" class="pdf-notice">此引用没有可用页码，已打开文献首页。</p>
    <p v-if="error" class="pdf-notice" role="alert">{{ error }}</p>
    <p v-else-if="status" class="pdf-notice" role="status">{{ status }}</p>
    <div v-if="pageCount" class="pdf-scroll">
      <div ref="surface" class="pdf-surface"><canvas ref="canvas" :aria-label="`PDF 第 ${page} 页`"></canvas><div ref="textContainer" class="textLayer"></div>
        <div v-for="(region, i) in regions" :key="i" class="pdf-evidence-region"
          :style="{ left: region.left + 'px', top: region.top + 'px', width: region.width + 'px', height: region.height + 'px' }"></div>
      </div>
    </div>
  </main>
</template>
