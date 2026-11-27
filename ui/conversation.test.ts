import assert from 'node:assert/strict'
import { test } from 'node:test'
import { questionTime, showQuestionTime } from './conversation.ts'

test('提问时间在首轮、五分钟间隔或跨本地日期出现，旧时间安全略过', () => {
  const first = new Date(2026, 10, 28, 12, 0).toISOString()
  const near = new Date(2026, 10, 28, 12, 4, 59).toISOString()
  const later = new Date(2026, 10, 28, 12, 5).toISOString()
  assert.equal(showQuestionTime(first), true)
  assert.equal(showQuestionTime(near, first), false)
  assert.equal(showQuestionTime(later, first), true)
  assert.equal(showQuestionTime(new Date(2026, 10, 29, 0, 1).toISOString(), new Date(2026, 10, 28, 23, 59).toISOString()), true)
  assert.equal(showQuestionTime(null, first), false)
  assert.equal(showQuestionTime('invalid', first), false)
  assert.equal(showQuestionTime(first, 'invalid'), true)
  assert.equal(questionTime('invalid'), undefined)
  assert.ok(questionTime(first)?.includes('12:00'))
})
