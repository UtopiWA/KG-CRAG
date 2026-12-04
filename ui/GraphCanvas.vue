<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { Minus, Plus, Maximize2 } from 'lucide-vue-next'
import { graphPositions, relationLabels } from './knowledge'
import type { Neighborhood, GraphNode, GraphRelation } from './knowledge'
const props = defineProps<{ graph: Neighborhood; selected?: string }>()
const emit = defineEmits<{ node: [GraphNode]; relation: [GraphRelation] }>()
const positions = computed(() => graphPositions(props.graph.nodes, props.graph.relations))
const indexed = computed(() => new Map(positions.value.map(p => [p.id, p])))
const scale = ref(1), pan = ref({ x: 0, y: 0 })
const extent = computed(() => Math.max(360, ...positions.value.map(p => Math.max(Math.abs(p.x), Math.abs(p.y)) + 100)))
const viewBox = computed(() => { const size = extent.value * 2 / scale.value; return `${-size / 2 + pan.value.x} ${-size / 2 + pan.value.y} ${size} ${size}` })
function reset() { scale.value = 1; pan.value = { x: 0, y: 0 } }
watch(() => props.graph.nodes.map(n => n.id).join(), reset)
function zoom(amount: number) { scale.value = Math.min(4, Math.max(.6, scale.value * amount)) }
let drag: { x: number; y: number } | undefined
function down(event: PointerEvent) { if ((event.target as Element).closest('[role="button"]')) return; drag = { x: event.clientX, y: event.clientY }; (event.currentTarget as Element).setPointerCapture(event.pointerId) }
function move(event: PointerEvent) { if (!drag) return; const rect = (event.currentTarget as Element).getBoundingClientRect(); const factor = extent.value * 2 / scale.value / Math.min(rect.width, rect.height); pan.value = { x: pan.value.x - (event.clientX - drag.x) * factor, y: pan.value.y - (event.clientY - drag.y) * factor }; drag = { x: event.clientX, y: event.clientY } }
function color(kind: string) { return ({ Method: '#3475dc', Model: '#7859c4', Dataset: '#218783', Benchmark: '#218783', Task: '#bb7b28' } as Record<string, string>)[kind] ?? '#6886b5' }
const edges = computed(() => {
  const grouped = new Map<string, GraphRelation[]>()
  for (const r of props.graph.relations) { const key = `${r.subject_id}|${r.relation}|${r.object_id}`; grouped.set(key, [...(grouped.get(key) ?? []), r]) }
  return [...grouped].map(([key, rows]) => ({ key, rows, source: indexed.value.get(rows[0].subject_id), target: indexed.value.get(rows[0].object_id) })).filter(e => e.source && e.target)
})
</script>
<template>
  <div class="graph-canvas">
    <div class="graph-canvas-tools"><button class="icon-button" aria-label="放大图谱" @click="zoom(1.2)"><Plus :size="17" /></button><button class="icon-button" aria-label="缩小图谱" @click="zoom(1 / 1.2)"><Minus :size="17" /></button><button class="icon-button" aria-label="适应图谱" @click="reset"><Maximize2 :size="17" /></button></div>
    <svg :viewBox="viewBox" aria-label="局部关系图" @pointerdown="down" @pointermove="move" @pointerup="drag = undefined" @pointercancel="drag = undefined">
      <defs><marker id="graph-arrow" markerWidth="8" markerHeight="8" refX="28" refY="3" orient="auto" markerUnits="userSpaceOnUse"><path d="M0,0 L0,6 L7,3 z" fill="#9eafd0" /></marker></defs>
      <g v-for="edge in edges" :key="edge.key" role="button" tabindex="0" :aria-label="`${edge.rows[0].subject} ${relationLabels[edge.rows[0].relation]} ${edge.rows[0].object}`" class="graph-edge" :class="{ selected: edge.rows.some(r => r.claim_id === selected) }" @click="emit('relation', edge.rows[0])" @keydown.enter="emit('relation', edge.rows[0])">
        <line :x1="edge.source!.x" :y1="edge.source!.y" :x2="edge.target!.x" :y2="edge.target!.y" marker-end="url(#graph-arrow)" />
        <text :x="(edge.source!.x + edge.target!.x) / 2" :y="(edge.source!.y + edge.target!.y) / 2 - 6">{{ relationLabels[edge.rows[0].relation] }}{{ edge.rows.length > 1 ? ` · ${edge.rows.length}` : '' }}</text>
      </g>
      <g v-for="node in positions" :key="node.id" :transform="`translate(${node.x}, ${node.y})`" role="button" tabindex="0" :aria-label="`查看实体 ${node.name}`" class="graph-node" @click="emit('node', node)" @keydown.enter="emit('node', node)">
        <circle r="23" :fill="color(node.kind)" /><text y="44">{{ node.name.length > 23 ? node.name.slice(0, 22) + '…' : node.name }}</text><title>{{ node.name }}</title>
      </g>
    </svg>
    <div class="graph-legend"><span><i style="background:#3475dc"></i>方法</span><span><i style="background:#7859c4"></i>模型</span><span><i style="background:#218783"></i>数据集 / 基准</span><span><i style="background:#6886b5"></i>其他</span></div>
  </div>
</template>
