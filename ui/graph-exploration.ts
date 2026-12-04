import type { GraphNode, GraphRelation, Neighborhood } from './knowledge.ts'

export type ExpansionLayers = Record<string, Neighborhood>
export interface GraphPosition extends GraphNode { x: number; y: number }
export interface GraphCamera { x: number; y: number; size: number }

// 从初始结果出发遍历展开层，循环或共享邻居不等于分支所有权。
function collect(base: Neighborhood, layers: ExpansionLayers) {
  const nodes = new Map(base.nodes.slice(0, 60).map(n => [n.id, n]))
  const edges = new Map(base.relations.slice(0, 150).map(r => [r.claim_id, r]))
  const queue = [...nodes.keys()], visited = new Set<string>(), active = new Set<string>()
  let truncated = base.truncated
  while (queue.length) {
    const id = queue.shift()!
    if (visited.has(id)) continue
    visited.add(id)
    const layer = layers[id]
    if (!layer) continue
    active.add(id); truncated ||= layer.truncated
    const candidates = new Map(layer.nodes.map(n => [n.id, n]))
    for (const edge of layer.relations) {
      if (edges.has(edge.claim_id)) continue
      const missing = [edge.subject_id, edge.object_id].filter(key => !nodes.has(key))
      if (nodes.size + new Set(missing).size > 60 || edges.size >= 150) { truncated = true; continue }
      if (missing.some(key => !candidates.has(key))) continue
      for (const key of missing) { nodes.set(key, candidates.get(key)!); queue.push(key) }
      edges.set(edge.claim_id, edge)
    }
  }
  return { graph: { nodes: [...nodes.values()], relations: [...edges.values()], truncated }, active }
}
export function expandedGraph(base: Neighborhood, layers: ExpansionLayers): Neighborhood { return collect(base, layers).graph }
export function collapseBranch(base: Neighborhood, layers: ExpansionLayers, id: string): ExpansionLayers {
  const remaining = { ...layers }; delete remaining[id]
  const { active } = collect(base, remaining)
  return Object.fromEntries(Object.entries(remaining).filter(([key]) => active.has(key)))
}

function angleFor(id: string) { let hash = 0; for (const c of id) hash = (hash * 31 + c.charCodeAt(0)) >>> 0; return hash / 0xffffffff * Math.PI * 2 }

export function graphPositions(nodes: GraphNode[], relations: GraphRelation[], focus = '', previous: ReadonlyMap<string, GraphPosition> = new Map()): GraphPosition[] {
  if (!nodes.length) return []
  const neighbors = new Map(nodes.map(n => [n.id, new Set<string>()]))
  for (const r of relations) { neighbors.get(r.subject_id)?.add(r.object_id); neighbors.get(r.object_id)?.add(r.subject_id) }
  const ordered = [...nodes].sort((a, b) => Number(b.id === focus) - Number(a.id === focus) || (neighbors.get(b.id)?.size ?? 0) - (neighbors.get(a.id)?.size ?? 0) || a.id.localeCompare(b.id))
  const root = ordered[0].id, distances = new Map([[root, 0]]), queue = [root]
  while (queue.length) { const id = queue.shift()!; for (const next of [...neighbors.get(id)!].sort()) if (neighbors.has(next) && !distances.has(next)) { distances.set(next, distances.get(id)! + 1); queue.push(next) } }
  const levels = new Map<number, GraphNode[]>()
  for (const node of ordered) { const depth = distances.get(node.id) ?? 3; levels.set(depth, [...(levels.get(depth) ?? []), node]) }
  const positioned = new Map<string, GraphPosition>()
  for (const node of ordered) if (previous.has(node.id)) positioned.set(node.id, { ...node, x: previous.get(node.id)!.x, y: previous.get(node.id)!.y })
  for (const [depth, level] of levels) for (const [index, node] of level.entries()) {
    if (positioned.has(node.id)) continue
    const anchors = [...neighbors.get(node.id)!].map(id => previous.get(id)).filter(p => p !== undefined)
    const angle = anchors.length ? angleFor(node.id) : index / level.length * Math.PI * 2 - Math.PI / 2
    const radius = anchors.length ? 200 : Math.max(depth * 230, level.length * 30)
    const x = anchors.length ? anchors.reduce((sum, p) => sum + p.x, 0) / anchors.length : 0
    const y = anchors.length ? anchors.reduce((sum, p) => sum + p.y, 0) / anchors.length : 0
    positioned.set(node.id, { ...node, x: node.id === root && !previous.size ? 0 : x + Math.cos(angle) * radius, y: node.id === root && !previous.size ? 0 : y + Math.sin(angle) * radius })
  }
  const points = ordered.map(n => positioned.get(n.id)!)
  const fixed = new Set(previous.size ? [...previous.keys()] : [root])
  // 图规模最多60节点；仅新节点参与有限迭代，避免每次展开都把原布局打乱。
  for (let step = 0; step < 100; step++) {
    const force = new Map(points.map(p => [p.id, { x: 0, y: 0 }]))
    for (let i = 0; i < points.length; i++) for (let j = i + 1; j < points.length; j++) {
      const a = points[i], b = points[j], dx = a.x - b.x || .01, dy = a.y - b.y || .01, distance = Math.hypot(dx, dy)
      const power = Math.min(25, 14000 / (distance * distance) + Math.max(0, 175 - distance) * .25)
      force.get(a.id)!.x += dx / distance * power; force.get(a.id)!.y += dy / distance * power
      force.get(b.id)!.x -= dx / distance * power; force.get(b.id)!.y -= dy / distance * power
    }
    for (const r of relations) {
      const a = positioned.get(r.subject_id), b = positioned.get(r.object_id)
      if (!a || !b || a === b) continue
      const dx = b.x - a.x, dy = b.y - a.y, distance = Math.max(1, Math.hypot(dx, dy)), power = (distance - 230) * .008
      force.get(a.id)!.x += dx / distance * power; force.get(a.id)!.y += dy / distance * power
      force.get(b.id)!.x -= dx / distance * power; force.get(b.id)!.y -= dy / distance * power
    }
    for (const p of points) if (!fixed.has(p.id)) { const f = force.get(p.id)!; p.x += Math.max(-12, Math.min(12, f.x)); p.y += Math.max(-12, Math.min(12, f.y)) }
  }
  return points
}

export function zoomCamera(view: GraphCamera, factor: number, anchor: { x: number; y: number }, fitSize: number): GraphCamera {
  const size = Math.min(fitSize * 2, Math.max(fitSize / 6, view.size / factor)), ratio = size / view.size
  return { x: anchor.x - (anchor.x - view.x) * ratio, y: anchor.y - (anchor.y - view.y) * ratio, size }
}
export function graphBudgetError(value: unknown, minimum: number, maximum: number): string {
  if (typeof value !== 'number' || !Number.isFinite(value)) return '请输入有效的 Token 上限。'
  if (value < minimum || value > maximum) return `请输入 ${minimum}～${maximum} 万之间的 Token 上限。`
  return ''
}

export function graphLabelVisibility(points: GraphPosition[], fontSize: number, focus = ''): Set<string> {
  const boxes: { left: number; right: number; top: number; bottom: number }[] = [], visible = new Set<string>()
  for (const p of [...points].sort((a, b) => Number(b.id === focus) - Number(a.id === focus))) {
    const width = Math.min(p.name.length, 23) * fontSize * .6 + fontSize
    const box = { left: p.x - width / 2, right: p.x + width / 2, top: p.y + 26, bottom: p.y + 26 + fontSize * 1.4 }
    if (boxes.some(b => box.left < b.right && box.right > b.left && box.top < b.bottom && box.bottom > b.top)) continue
    boxes.push(box); visible.add(p.id)
  }
  return visible
}
