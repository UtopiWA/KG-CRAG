import test from 'node:test'
import assert from 'node:assert/strict'
import { graphProgress, relationLabels } from './knowledge.ts'
import type { GraphCampaign } from './knowledge.ts'

test('graph progress is bounded and handles unplanned state', () => {
  const campaign = { completed_windows: 50, planned_windows: 100 } as GraphCampaign
  assert.equal(graphProgress(campaign), 50)
  assert.equal(graphProgress({ ...campaign, completed_windows: 120 }), 100)
  assert.equal(graphProgress({ ...campaign, completed_windows: 0, planned_windows: 0 }), 0)
  assert.equal(relationLabels.HAS_LIMITATION, '存在局限')
})
