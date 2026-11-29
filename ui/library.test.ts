import assert from 'node:assert/strict'
import { test } from 'node:test'
import { cancelQueuedBuild, createBuild, deleteDocument, deleteIndex, pdfUrl, listDocuments, stageLabel, uploadPdf, waitingBuilds } from './library.ts'
import { listConversations, renameConversation } from './api.ts'
import type { UploadProgress, Build, LibraryPage } from './library.ts'

test('目录快照滞后时排除已晋升运行项，同时保留真实等待项和原始快照', () => {
  const task = (id: string, stage: Build['stage']): Build => ({build_id:id, paper_id:id, stage, candidate_snapshot:null, retryable:false})
  const page: LibraryPage = {items:[], total:0, previous_snapshot:null, build_enabled:true, index_status:'available', active_build:task('old','dense'), build_queue:[task('next','queued'), task('last','queued')]}
  assert.deepEqual(waitingBuilds(page, task('next','dense')).map(job=>job.build_id), ['last'])
  assert.equal(page.build_queue!.length, 2)
  assert.equal(waitingBuilds(page, task('next','queued')).length, 2)
  const advanced = {...page, active_build:task('next','dense'), build_queue:[task('next','queued')]}
  assert.deepEqual(waitingBuilds(advanced, task('old','ready')), [])
  assert.deepEqual(waitingBuilds(undefined, undefined), [])
  assert.deepEqual(waitingBuilds(page, task('next','ready')).map(job=>job.build_id), ['last'])
})

test('仅删除索引使用独立接口，引用 PDF 明确标记校验而普通浏览不受影响', async context => {
  const previous = globalThis.fetch
  context.after(() => { globalThis.fetch = previous })
  globalThis.fetch = async (input, options) => {
    assert.equal(String(input), '/v1/library/documents/by-id/index?paper_id=paper-one')
    assert.equal(options?.method, 'DELETE')
    return new Response(JSON.stringify({build_id:'job', operation:'delete_index', stage:'queued'}), {status:202})
  }
  assert.equal((await deleteIndex('paper-one')).operation, 'delete_index')
  assert.ok(pdfUrl('paper-one', true).endsWith('&citation=true'))
  assert.ok(!pdfUrl('paper-one').includes('citation'))
})

class Transfer {
  static latest: Transfer
  upload: {onprogress?: (event: {loaded: number; total: number; lengthComputable: boolean}) => void; onload?: () => void} = {}
  onload?: () => void
  onerror?: () => void
  ontimeout?: () => void
  onabort?: () => void
  timeout = 0
  status = 200
  responseText = '{"paper_id":"paper-one","title":"Paper"}'
  url = ''
  constructor() { Transfer.latest = this }
  open(method: string, url: string) { assert.equal(method, 'POST'); this.url = url }
  setRequestHeader(name: string, value: string) { assert.equal(name, 'Content-Type'); assert.equal(value, 'application/pdf') }
  send(_file: File) {}
}

test('普通构建自动发布且能够展示发布阶段', async context => {
  const previous = globalThis.fetch
  context.after(() => { globalThis.fetch = previous })
  globalThis.fetch = async (input, options) => {
    assert.equal(String(input), '/v1/library/builds')
    assert.deepEqual(JSON.parse(String(options?.body)), {paper_id:'paper-one', auto_activate:true})
    return new Response(JSON.stringify({build_id:'job', stage:'queued', auto_activate:true}), {status:202})
  }
  assert.equal((await createBuild('paper-one')).auto_activate, true)
  assert.equal(stageLabel.activating, '正在完成索引')
})

test('取消排队仅调用对应持久任务的 DELETE', async context => {
  const previous = globalThis.fetch
  context.after(() => { globalThis.fetch = previous })
  globalThis.fetch = async (input, options) => {
    assert.equal(String(input), '/v1/library/builds/queued-job')
    assert.equal(options?.method, 'DELETE')
    return new Response(JSON.stringify({build_id:'queued-job',stage:'cancelled'}))
  }
  assert.equal((await cancelQueuedBuild('queued-job')).stage, 'cancelled')
})

test('搜索参数正确编码，重命名使用 PATCH 而不创建新会话', async context => {
  const previous = globalThis.fetch
  context.after(() => { globalThis.fetch = previous })
  const calls: {url: string; method?: string; body?: unknown}[] = []
  globalThis.fetch = async (input, options) => {
    calls.push({url:String(input), method:options?.method, body:options?.body})
    return new Response(JSON.stringify({items:[], title:'Renamed'}))
  }
  await listDocuments(0, 10, 'RAG & PDF')
  await listConversations('topic + question')
  await renameConversation('abc', 'Renamed')
  assert.equal(new URL(calls[0].url, 'http://local').searchParams.get('q'), 'RAG & PDF')
  assert.equal(new URL(calls[1].url, 'http://local').searchParams.get('q'), 'topic + question')
  assert.equal(calls[2].method, 'PATCH')
  assert.equal(calls[2].body, JSON.stringify({title:'Renamed'}))
})

test('删除使用后台任务接口，保留受控文献编号', async context => {
  const previous = globalThis.fetch
  context.after(() => { globalThis.fetch = previous })
  globalThis.fetch = async (input, options) => {
    assert.equal(String(input), '/v1/library/documents/by-id?paper_id=arxiv%3A2311.12983')
    assert.equal(options?.method, 'DELETE')
    return new Response(JSON.stringify({build_id:'job', operation:'delete', stage:'queued'}), {status:202})
  }
  assert.equal((await deleteDocument('arxiv:2311.12983')).operation, 'delete')
})

test('异步上传显示字节进度和校验阶段，收到服务结果后完成', async context => {
  const previous = globalThis.XMLHttpRequest
  globalThis.XMLHttpRequest = Transfer as unknown as typeof XMLHttpRequest
  context.after(() => { globalThis.XMLHttpRequest = previous })
  const progress: UploadProgress[] = []
  const work = uploadPdf({name:'my paper.pdf'} as File, state => progress.push(state))
  const transfer = Transfer.latest
  assert.ok(transfer.url.includes('filename=my+paper.pdf'))
  assert.equal(transfer.timeout, 125_000)
  transfer.upload.onprogress?.({loaded: 50, total: 100, lengthComputable: true})
  transfer.upload.onload?.()
  assert.deepEqual(progress, [{phase:'uploading', percent:50}, {phase:'validating', percent:100}])
  transfer.onload?.()
  assert.equal((await work).paper_id, 'paper-one')
})

test('上传超限只显示固定错误，超时可重试', async context => {
  const previous = globalThis.XMLHttpRequest
  globalThis.XMLHttpRequest = Transfer as unknown as typeof XMLHttpRequest
  context.after(() => { globalThis.XMLHttpRequest = previous })
  const work = uploadPdf({name:'large.pdf'} as File)
  const transfer = Transfer.latest
  transfer.status = 413
  transfer.responseText = '{"error":{"code":"validation_error","message":"PRIVATE"}}'
  transfer.onload?.()
  await assert.rejects(work, {message:'提交的内容超过大小限制。'})
  const slow = uploadPdf({name:'slow.pdf'} as File)
  Transfer.latest.ontimeout?.()
  await assert.rejects(slow, {code:'timeout', retryable:true})
})
