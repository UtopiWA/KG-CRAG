import assert from 'node:assert/strict'
import { test } from 'node:test'
import { libraryPageCount, libraryPageOffset, libraryPageSize, parseLibraryPage } from './pagination.ts'

test('文献分页每页十篇，含末页不足十篇和空库', () => {
  assert.equal(libraryPageSize, 10)
  assert.equal(libraryPageCount(0), 1)
  assert.equal(libraryPageCount(10), 1)
  assert.equal(libraryPageCount(11), 2)
  assert.equal(libraryPageCount(110), 11)
  assert.equal(libraryPageOffset(1), 0)
  assert.equal(libraryPageOffset(11), 100)
})

test('跳页只接受当前范围内的整数页码', () => {
  assert.equal(parseLibraryPage('01', 11), 1)
  assert.equal(parseLibraryPage('11', 11), 11)
  for (const input of ['', '0', '12', '-1', '1.5', '1e1', 'abc', '9'.repeat(400)]) {
    assert.equal(parseLibraryPage(input, 11), undefined)
  }
})
