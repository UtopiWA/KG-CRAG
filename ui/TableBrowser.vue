<script setup lang="ts">
import { computed, ref } from 'vue'
import { readerHref } from './reading'

const props = defineProps<{ paperId: string }>()
interface Table { caption?: string; columns: string[]; rows: string[][] }
const page = ref(1)
const tables = ref<Table[]>([])
const chosen = ref(0)
const message = ref('')
const busy = ref(false)
const table = computed(() => tables.value[chosen.value])
const rows = computed(() => table.value?.rows ?? [])
async function load() {
  if (busy.value) return
  busy.value = true
  message.value = ''
  try {
    const query = new URLSearchParams({
      paper_id: props.paperId, page: String(page.value),
    })
    const response = await fetch('/v1/library/documents/by-id/tables?' + query)
    const data = await response.json()
    if (!response.ok) throw new Error(data.error?.message ?? data.detail ?? '读取表格失败')
    tables.value = data.tables
    chosen.value = 0
    if (!tables.value.length) message.value = '此页没有识别到可靠的表格。'
  } catch (error) { message.value = error instanceof Error ? error.message : '读取表格失败' }
  finally { busy.value = false }
}
</script>

<template>
  <details class="table-browser">
    <summary>浏览原文表格</summary>
    <form @submit.prevent="load()">
      <label>PDF 页码 <input v-model.number="page" type="number" min="1" max="500" required /></label>
      <button class="secondary-button" :disabled="busy">读取本页表格</button>
    </form>
    <p v-if="message" role="status">{{ message }}</p>
    <template v-if="tables.length">
      <label>表格 <select v-model.number="chosen">
        <option v-for="(item, i) in tables" :key="i" :value="i">{{ item.caption || `表格 ${i + 1}` }}</option>
      </select></label>
      <div v-if="table" class="table-controls">
        <a :href="readerHref({ paperId, page })" target="_blank" rel="noopener noreferrer">查看原表</a>
      </div>
      <div class="table-scroll"><table v-if="table"><thead><tr><th>行</th><th v-for="(name, i) in table.columns" :key="i">{{ name }}</th></tr></thead>
        <tbody><tr v-for="(row, i) in rows" :key="i"><td>{{ i + 1 }}</td><td v-for="(cell, j) in row" :key="j">{{ cell }}</td></tr></tbody>
      </table></div>
    </template>
  </details>
</template>
