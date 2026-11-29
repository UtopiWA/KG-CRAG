import assert from 'node:assert/strict'
import { test } from 'node:test'
import type { QueryResult, RetrievalStep } from './api.ts'
import { retrievalSteps } from './retrieval.ts'

test('保留完整实际查询、不同渠道和网页补查顺序', () => {
  const long = 'query '.repeat(150) + 'final condition'
  const steps: RetrievalStep[] = [
    {sequence:0,phase:'initial',action:'initial',status:'succeeded',target_facet_ids:[],queries:[{channel:'dense',query:long,status:'empty'},{channel:'sparse',query:'keyword',status:'empty'}]},
    {sequence:1,phase:'supplemental',action:'web_search',status:'succeeded',target_facet_ids:['f1'],queries:[{channel:'web',query:'web query',status:'succeeded'}]},
  ]
  const result = {retrieval_steps:steps} as QueryResult
  assert.deepEqual(retrievalSteps(result), steps)
  assert.ok(retrievalSteps(result)[0].queries[0].query?.endsWith('final condition'))
  assert.equal(retrievalSteps(result)[1].queries[0].channel, 'web')
})

test('旧来源总表不冒充首次查询，旧动作不推测实际渠道', () => {
  const result = {retrieval_path:['hybrid','web'],actions:[{sequence:1,action:'adjust',status:'succeeded',reason:'old',target_facet_ids:[],dense_query:'not actually dense'}]} as unknown as QueryResult
  const steps = retrievalSteps(result)
  assert.equal(steps.length, 1)
  assert.equal(steps[0].phase, 'supplemental')
  assert.deepEqual(steps[0].queries, [])
  assert.equal(steps[0].reason, 'legacy_query_record')
})

test('最终要点覆盖不能填充首次实际查询', () => {
  const result = {facets:[{facet_id:'f1',label:'ANSWER_TARGET',status:'covered'}],actions:[],retrieval_steps:[]} as unknown as QueryResult
  assert.deepEqual(retrievalSteps(result), [])
  result.retrieval_steps = [{sequence:0,phase:'initial',action:'initial',status:'succeeded',target_facet_ids:[],queries:[{channel:'dense',query:'ACTUAL_QUERY',status:'succeeded'}]}]
  assert.equal(retrievalSteps(result)[0].queries[0].query, 'ACTUAL_QUERY')
  assert.equal(result.facets[0].label, 'ANSWER_TARGET')
})
