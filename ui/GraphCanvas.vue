<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { Minus, Plus, Maximize2 } from 'lucide-vue-next'
import { relationLabels } from './knowledge'
import { graphLabelVisibility, graphPositions, zoomCamera } from './graph-exploration'
import type { GraphPosition } from './graph-exploration'
import type { Neighborhood, GraphNode, GraphRelation } from './knowledge'
const props = defineProps<{ graph: Neighborhood; layoutKey: number; selected?: string; activeNode?: string }>()
const emit = defineEmits<{ node: [GraphNode]; relation: [GraphRelation] }>()
const positions = shallowRef<GraphPosition[]>([]), camera = ref({ x: -360, y: -360, size: 720 })
const svgRef = ref<SVGSVGElement>(), viewportSize = ref(570)
let observer: ResizeObserver | undefined
onMounted(() => { const svg = svgRef.value!; const measure = () => { viewportSize.value = Math.max(1, Math.min(svg.clientWidth, svg.clientHeight)) }; measure(); observer = new ResizeObserver(measure); observer.observe(svg) })
onBeforeUnmount(() => observer?.disconnect())
const nodeFont = computed(() => Math.min(18 * camera.value.size / viewportSize.value, Math.max(13, 11 * camera.value.size / viewportSize.value)))
const hoveredNode = ref(''), hoveredEdge = ref('')
const kindLabels: Record<string, string> = { Paper: '论文', Method: '方法', Model: '模型', Dataset: '数据集', Benchmark: '基准', Task: '任务', Component: '组件', Experiment: '实验', Result: '结果', Limitation: '局限', Property: '特征', Author: '作者', Metric: '指标' }
const roleNames = computed(() => new Set(positions.value.filter(node => positions.value.some(other => other.id !== node.id && other.name.toLocaleLowerCase() === node.name.toLocaleLowerCase() && other.kind !== node.kind)).map(node => node.name)))
const indexed = computed(() => new Map(positions.value.map(p => [p.id, p])))
const fitted = computed(() => {
  const xs = positions.value.map(p => p.x), ys = positions.value.map(p => p.y)
  const minX = Math.min(0, ...xs), maxX = Math.max(0, ...xs), minY = Math.min(0, ...ys), maxY = Math.max(0, ...ys)
  const size = Math.max(600, maxX - minX + 260, maxY - minY + 180)
  return { x: (minX + maxX - size) / 2, y: (minY + maxY - size) / 2, size }
})
const viewBox = computed(() => `${camera.value.x} ${camera.value.y} ${camera.value.size} ${camera.value.size}`)
function reset() { camera.value = { ...fitted.value } }
let lastKey: number | undefined
watch(() => [props.layoutKey, props.graph.nodes, props.graph.relations] as const, () => {
  const initial = lastKey !== props.layoutKey || !positions.value.length
  positions.value = graphPositions(props.graph.nodes, props.graph.relations, '', initial ? new Map() : indexed.value)
  if (initial) reset()
  lastKey = props.layoutKey
}, { immediate: true })
function zoom(amount: number, anchor = { x: camera.value.x + camera.value.size / 2, y: camera.value.y + camera.value.size / 2 }) { camera.value = zoomCamera(camera.value, amount, anchor, fitted.value.size) }
function wheel(event: WheelEvent) {
  const svg = event.currentTarget as SVGSVGElement, matrix = svg.getScreenCTM()
  if (!matrix) return
  const point = svg.createSVGPoint(); point.x = event.clientX; point.y = event.clientY
  const anchor = point.matrixTransform(matrix.inverse())
  const delta = event.deltaY * (event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? svg.clientHeight : 1)
  zoom(Math.exp(-Math.max(-400, Math.min(400, delta)) * .002), anchor)
}
let drag: { x: number; y: number } | undefined
function down(event: PointerEvent) { if ((event.target as Element).closest('[role="button"]')) return; drag = { x: event.clientX, y: event.clientY }; (event.currentTarget as Element).setPointerCapture(event.pointerId) }
function move(event: PointerEvent) { if (!drag) return; const rect = (event.currentTarget as Element).getBoundingClientRect(); const factor = camera.value.size / Math.min(rect.width, rect.height); camera.value = { ...camera.value, x: camera.value.x - (event.clientX - drag.x) * factor, y: camera.value.y - (event.clientY - drag.y) * factor }; drag = { x: event.clientX, y: event.clientY } }
function color(kind: string) { return ({ Method: '#3475dc', Model: '#7859c4', Dataset: '#218783', Benchmark: '#218783', Task: '#bb7b28' } as Record<string, string>)[kind] ?? '#6886b5' }
const focus = computed(() => hoveredNode.value || props.activeNode || '')
const nodeLabels = computed(() => graphLabelVisibility(positions.value, nodeFont.value, focus.value))
const edges = computed(() => {
  const grouped = new Map<string, GraphRelation[]>()
  for (const r of props.graph.relations) { const key = `${r.subject_id}|${r.relation}|${r.object_id}`; grouped.set(key, [...(grouped.get(key) ?? []), r]) }
  const pairs = new Map<string, string[]>()
  for (const [key, rows] of grouped) { const pair = [rows[0].subject_id, rows[0].object_id].sort().join('|'); pairs.set(pair, [...(pairs.get(pair) ?? []), key].sort()) }
  return [...grouped].flatMap(([key, rows]) => {
    const source = indexed.value.get(rows[0].subject_id), target = indexed.value.get(rows[0].object_id)
    if (!source || !target) return []
    const dx = target.x - source.x, dy = target.y - source.y, length = Math.max(1, Math.hypot(dx, dy))
    const pair = pairs.get([source.id, target.id].sort().join('|'))!
    const offset = (pair.indexOf(key) - (pair.length - 1) / 2) * 40 * (source.id < target.id ? 1 : -1)
    const cx = (source.x + target.x) / 2 - dy / length * offset, cy = (source.y + target.y) / 2 + dx / length * offset
    const sx = source.x + dx / length * 27, sy = source.y + dy / length * 27, tx = target.x - dx / length * 30, ty = target.y - dy / length * 30
    return [{ key, rows, source, target, path: `M ${sx} ${sy} Q ${cx} ${cy} ${tx} ${ty}`, labelX: (source.x + target.x + 2 * cx) / 4, labelY: (source.y + target.y + 2 * cy) / 4 - 8 }]
  })
})
const labelKeys = computed(() => new Set(edges.value.filter(e => e.source.id === focus.value || e.target.id === focus.value).slice(0, 8).map(e => e.key)))
function relevant(source: string, target: string) { return !focus.value || [source, target].includes(focus.value) }
</script>
<template>
  <div class="graph-canvas">
    <div class="graph-canvas-tools"><button class="icon-button" aria-label="放大图谱" @click="zoom(1.2)"><Plus :size="17" /></button><button class="icon-button" aria-label="缩小图谱" @click="zoom(1 / 1.2)"><Minus :size="17" /></button><button class="icon-button" aria-label="适应图谱" @click="reset"><Maximize2 :size="17" /></button></div>
    <svg ref="svgRef" :viewBox="viewBox" aria-label="局部关系图" @wheel.prevent="wheel" @pointerdown="down" @pointermove="move" @pointerup="drag = undefined" @pointercancel="drag = undefined">
      <defs><marker id="graph-arrow" markerWidth="8" markerHeight="8" refX="7" refY="3" orient="auto" markerUnits="userSpaceOnUse"><path d="M0,0 L0,6 L7,3 z" fill="#9eafd0" /></marker></defs>
      <g v-for="edge in edges" :key="edge.key" role="button" tabindex="0" :aria-label="`${edge.rows[0].subject} ${relationLabels[edge.rows[0].relation]} ${edge.rows[0].object}`" class="graph-edge" :class="{ selected: edge.rows.some(r => r.claim_id === selected), dimmed: !relevant(edge.source.id, edge.target.id) }" @mouseenter="hoveredEdge = edge.key" @mouseleave="hoveredEdge = ''" @focus="hoveredEdge = edge.key" @blur="hoveredEdge = ''" @click="emit('relation', edge.rows[0])" @keydown.enter="emit('relation', edge.rows[0])">
        <path :d="edge.path" class="graph-edge-hit" /><path :d="edge.path" class="graph-edge-line" marker-end="url(#graph-arrow)" />
        <text v-show="edges.length <= 14 || labelKeys.has(edge.key) || hoveredEdge === edge.key || edge.rows.some(r => r.claim_id === selected)" :x="edge.labelX" :y="edge.labelY">{{ relationLabels[edge.rows[0].relation] }}{{ edge.rows.length > 1 ? ` · ${edge.rows.length}` : '' }}</text>
        <title>{{ edge.rows[0].subject }} → {{ relationLabels[edge.rows[0].relation] }} → {{ edge.rows[0].object }}</title>
      </g>
      <g v-for="node in positions" :key="node.id" :transform="`translate(${node.x}, ${node.y})`" role="button" tabindex="0" :aria-label="`查看实体 ${node.name}`" class="graph-node" @mouseenter="hoveredNode = node.id" @mouseleave="hoveredNode = ''" @focus="hoveredNode = node.id" @blur="hoveredNode = ''" @click="emit('node', node)" @keydown.enter="emit('node', node)">
        <circle r="23" :fill="color(node.kind)" /><text v-show="nodeLabels.has(node.id)" :y="26 + nodeFont" :style="{ fontSize: `${nodeFont}px` }">{{ node.name.length > 23 ? node.name.slice(0, 22) + '…' : node.name }}{{ roleNames.has(node.name) ? ` · ${kindLabels[node.kind] ?? node.kind}` : '' }}</text><title>{{ node.name }} · {{ kindLabels[node.kind] ?? node.kind }}</title>
      </g>
    </svg>
    <div class="graph-legend"><span><i style="background:#3475dc"></i>方法</span><span><i style="background:#7859c4"></i>模型</span><span><i style="background:#218783"></i>数据集 / 基准</span><span><i style="background:#6886b5"></i>其他</span></div>
  </div>
</template>
