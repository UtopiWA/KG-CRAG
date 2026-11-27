<script setup lang="ts">
import { computed, ref } from 'vue'
import { readerHref } from './reading'

const props = defineProps<{ paperId: string }>()
interface Table { caption?: string; columns: string[]; rows: string[][] }
const page = ref(1)
const tables = ref<Table[]>([])
const chosen = ref(0)
const column = ref(0)
const first = ref(1)
const second = ref(2)
const order = ref<number[]>([])
const message = ref('')
const busy = ref(false)
const table = computed(() => tables.value[chosen.value])
const rows = computed(() => order.value.length
  ? order.value.map(i => table.value?.rows[i] ?? []) : table.value?.rows ?? [])
async function load(operation = 'none') {
  if (busy.value) return
  busy.value = true
  message.value = ''
  try {
    const query = new URLSearchParams({
      paper_id: props.paperId, page: String(page.value), operation,
      table: String(chosen.value), column: String(column.value),
      first: String(first.value - 1), second: String(second.value - 1),
    })
    const response = await fetch('/v1/library/documents/by-id/tables?' + query)
    const data = await response.json()
    if (!response.ok) throw new Error(data.error?.message ?? data.detail ?? '读取表格失败')
    tables.value = data.tables
    order.value = data.calculation?.row_order ?? []
    if (operation === 'none') { chosen.value = 0; column.value = 0 }
    if (data.calculation?.difference != null) {
      message.value = `差值（第 ${first.value} 行减第 ${second.value} 行）为 ${data.calculation.difference}${data.calculation.unit}`
    } else if (!tables.value.length) message.value = '此页没有识别到可靠的网格表格。'
  } catch (error) { message.value = error instanceof Error ? error.message : '读取表格失败' }
  finally { busy.value = false }
}
</script>

<template>
  <details class="table-browser">
    <summary>浏览与比较表格</summary>
    <form @submit.prevent="load()">
      <label>PDF 页码 <input v-model.number="page" type="number" min="1" max="500" required /></label>
      <button class="secondary-button" :disabled="busy">读取本页表格</button>
    </form>
    <p v-if="message" role="status">{{ message }}</p>
    <template v-if="tables.length">
      <label>表格 <select v-model.number="chosen" @change="order = []; column = 0">
        <option v-for="(item, i) in tables" :key="i" :value="i">{{ item.caption || `表格 ${i + 1}` }}</option>
      </select></label>
      <div v-if="table" class="table-controls">
        <label>指标列 <select v-model.number="column"><option v-for="(name, i) in table.columns" :key="i" :value="i">{{ name }}</option></select></label>
        <button class="secondary-button" :disabled="busy" @click="load('sort')">按数值降序</button>
        <label>第一行 <input v-model.number="first" type="number" min="1" :max="table.rows.length" /></label>
        <label>第二行 <input v-model.number="second" type="number" min="1" :max="table.rows.length" /></label>
        <button class="secondary-button" :disabled="busy" @click="load('difference')">计算差值</button>
        <a :href="readerHref({ paperId, page })" target="_blank" rel="noopener noreferrer">查看原表</a>
      </div>
      <div class="table-scroll"><table v-if="table"><thead><tr><th>行</th><th v-for="(name, i) in table.columns" :key="i">{{ name }}</th></tr></thead>
        <tbody><tr v-for="(row, i) in rows" :key="i"><td>{{ (order.length ? order[i]! : i) + 1 }}</td><td v-for="(cell, j) in row" :key="j">{{ cell }}</td></tr></tbody>
      </table></div>
    </template>
  </details>
</template>
