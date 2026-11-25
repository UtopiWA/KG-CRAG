import { createApp, defineAsyncComponent } from 'vue'
import App from './App.vue'
import { readerTarget } from './reading'
import './style.css'

const reader = defineAsyncComponent(() => import('./PdfViewer.vue'))
let app: ReturnType<typeof createApp> | undefined
let reading: string | undefined

function mount() {
  const target = readerTarget(window.location.hash)
  const next = target ? window.location.hash : undefined
  if (app && next === reading) return
  app?.unmount()
  reading = next
  document.title = target ? 'PDF 阅读 · KG-CRAG' : 'KG-CRAG 文献问答工作台'
  app = target ? createApp(reader, { target }) : createApp(App)
  app.mount('#app')
}

mount()
window.addEventListener('hashchange', mount)
