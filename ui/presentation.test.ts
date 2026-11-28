import assert from 'node:assert/strict'
import { test } from 'node:test'
import { presentAnswer } from './presentation.ts'
import { answerParts } from './reading.ts'
import type { Citation } from './api.ts'

test('校验后正文只增长，Unicode、段落和引用展示与最终一致', async () => {
  const answer = '介绍😀内容。'.repeat(8) + ' [E2]\n\n另一段' + '解释'.repeat(30) + ' [E1] [E3]'
  const citations = [
    {citation_id:'E2', paper_id:'A'}, {citation_id:'E1', paper_id:'B'}, {citation_id:'E3', paper_id:'B'},
  ] as Citation[]
  const shown: string[] = []
  await presentAnswer(answer, new AbortController().signal, text => shown.push(text), async () => {}, true)
  let previous = ''
  const final = answerParts(answer, citations).map(part => part.text).join('')
  for (const text of shown) {
    assert.ok(answer.startsWith(text))
    assert.equal(Buffer.from(text, 'utf8').toString('utf8'), text)
    const rendered = answerParts(text, citations).map(part => part.text).join('')
    assert.ok(rendered.startsWith(previous))
    assert.ok(final.startsWith(rendered))
    previous = rendered
  }
  assert.equal(shown.at(-1), answer)
})

test('结果已经完成后停止展示直接显示完整结果', async () => {
  const controller = new AbortController()
  const answer = '已核查回答。'.repeat(40)
  const shown: string[] = []
  await presentAnswer(answer, controller.signal, text => shown.push(text), async () => controller.abort(), true)
  assert.equal(shown.length, 2)
  assert.equal(shown.at(-1), answer)
})

test('不播放动画时一次显示结果，超长回答的帧数有界', async () => {
  const shown: string[] = []
  await presentAnswer('回答', new AbortController().signal, text => shown.push(text), async () => {}, false)
  assert.deepEqual(shown, ['回答'])
  let frames = 0
  await presentAnswer('文'.repeat(12000), new AbortController().signal, () => {}, async () => { frames++ }, true)
  assert.ok(frames <= 180)
})
