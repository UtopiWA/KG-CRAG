import assert from 'node:assert/strict'
import { test } from 'node:test'
import { TranscriptFollow, researchDepths } from './scrolling.ts'

test('用户向上浏览暂停跟随，内容增长不擅自恢复，主动回底可恢复', () => {
  const follow = new TranscriptFollow()
  follow.update({scrollTop: 1000, scrollHeight: 1500, clientHeight: 500})
  follow.pause()
  follow.update({scrollTop: 990, scrollHeight: 1500, clientHeight: 500})
  assert.equal(follow.following, false)
  follow.update({scrollTop: 990, scrollHeight: 1600, clientHeight: 500})
  assert.equal(follow.following, false)
  follow.update({scrollTop: 1100, scrollHeight: 1600, clientHeight: 500})
  assert.equal(follow.following, true)
  follow.pause()
  follow.resume()
  follow.update({scrollTop: 100, scrollHeight: 600, clientHeight: 500})
  assert.equal(follow.following, true)
})

test('三档标签和请求值一一对应', () => {
  assert.deepEqual(researchDepths.map(item => item.value), ['quick', 'standard', 'deep'])
  assert.deepEqual(researchDepths.map(item => item.label), ['快速', '标准', '深入'])
})
