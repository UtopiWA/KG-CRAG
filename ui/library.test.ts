import assert from 'node:assert/strict'
import { test } from 'node:test'
import { uploadPdf } from './library.ts'
import type { UploadProgress } from './library.ts'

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
