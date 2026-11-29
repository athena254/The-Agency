import {
  useId,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent,
  type PointerEvent,
} from 'react'
import {
  forceCenter,
  forceCollide,
  forceLink,
  forceManyBody,
  forceSimulation,
  type SimulationLinkDatum,
  type SimulationNodeDatum,
} from 'd3-force'
import type {
  ForgeEdgeConfidence,
  ForgeRepositoryMapEdge,
  ForgeRepositoryMapNode,
} from '../api/forgeRecords'

/*
 * React 19 type packages no longer publish a global JSX namespace, but this
 * component's public contract is declared with `JSX.Element`. This shim keeps
 * that exact signature valid; it does not change how JSX itself is compiled.
 */
declare global {
  namespace JSX {
    type Element = import('react').ReactElement
  }
}

export interface ForgeRepositoryMapGraphProps {
  results: ForgeRepositoryMapNode[]
  edges: ForgeRepositoryMapEdge[]
  selectedNode: string | null
  onSelect: (id: string) => void
  view: 'base' | 'candidate'
  attempt: number
  className?: string
}

const TICK_COUNT = 120
const CENTER_X = 420
const CENTER_Y = 300
const LAYER_GAP = 118
const LINK_DISTANCE = 96
const COLLIDE_RADIUS = 30
const NODE_RADIUS = 9
const VIEW_PADDING = 36
const MIN_VIEW_WIDTH = 600
const MIN_VIEW_HEIGHT = 380
const MAX_LABEL_CHARS = 20
const MIN_SCALE = 0.5
const MAX_SCALE = 3
const ZOOM_STEP = 0.25

const CONFIDENCE_LABEL: Record<ForgeEdgeConfidence, string> = {
  extracted: 'Extracted',
  inferred: 'Inferred',
  unknown: 'Unconfirmed',
}
const CONFIDENCE_ORDER: ForgeEdgeConfidence[] = ['extracted', 'inferred', 'unknown']

interface GraphNode extends SimulationNodeDatum {
  id: string
  label: string
  kind: string
  hop: number
  x: number
  y: number
  outDegree: number
  inDegree: number
}

interface GraphLink extends SimulationLinkDatum<GraphNode> {
  source: string | GraphNode
  target: string | GraphNode
  confidence: ForgeEdgeConfidence
}

interface RenderedEdge {
  key: string
  x1: number
  y1: number
  x2: number
  y2: number
  confidence: ForgeEdgeConfidence
}

interface GraphLayout {
  nodes: GraphNode[]
  edges: RenderedEdge[]
  minX: number
  minY: number
  width: number
  height: number
  rootId: string
  maxHop: number
}

interface ViewState {
  x: number
  y: number
  scale: number
}

function clamp(value: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, value))
}

function truncateLabel(value: string): string {
  const text = value.replace(/\s+/g, ' ').trim()
  if (!text) return 'unnamed'
  return text.length > MAX_LABEL_CHARS ? `${text.slice(0, MAX_LABEL_CHARS - 1)}…` : text
}

function clientToSvg(svg: SVGSVGElement, clientX: number, clientY: number): { x: number; y: number } {
  if (typeof svg.getScreenCTM === 'function') {
    const matrix = svg.getScreenCTM()
    if (matrix && typeof DOMPoint !== 'undefined') {
      const point = new DOMPoint(clientX, clientY).matrixTransform(matrix.inverse())
      if (Number.isFinite(point.x) && Number.isFinite(point.y)) return { x: point.x, y: point.y }
    }
  }
  const rect = svg.getBoundingClientRect()
  const view = svg.viewBox?.baseVal
  const viewWidth = view?.width || rect.width || 1
  const viewHeight = view?.height || rect.height || 1
  return {
    x: (view?.x ?? 0) + ((clientX - rect.left) / rect.width || 1) * viewWidth,
    y: (view?.y ?? 0) + ((clientY - rect.top) / rect.height || 1) * viewHeight,
  }
}

/**
 * Deterministic layout: BFS hop distance seeds radial layers, then a stopped
 * simulation is advanced a fixed number of ticks. No timer is ever started.
 */
function computeLayout(
  results: ForgeRepositoryMapNode[],
  edges: ForgeRepositoryMapEdge[],
  selectedNode: string | null,
): GraphLayout | null {
  if (results.length === 0) return null

  const ids = results.map((result) => result.id)
  const known = new Set(ids)
  const adjacency = new Map<string, string[]>()
  const outDegree = new Map<string, number>()
  const inDegree = new Map<string, number>()
  for (const id of ids) {
    adjacency.set(id, [])
    outDegree.set(id, 0)
    inDegree.set(id, 0)
  }

  const usableEdges = edges.filter(
    (edge) => known.has(edge.source) && known.has(edge.target) && edge.source !== edge.target,
  )
  for (const edge of usableEdges) {
    adjacency.get(edge.source)?.push(edge.target)
    adjacency.get(edge.target)?.push(edge.source)
    outDegree.set(edge.source, (outDegree.get(edge.source) ?? 0) + 1)
    inDegree.set(edge.target, (inDegree.get(edge.target) ?? 0) + 1)
  }

  let root: string | undefined = selectedNode && known.has(selectedNode) ? selectedNode : undefined
  if (!root) {
    let bestDegree = -1
    for (const id of ids) {
      const degree = (outDegree.get(id) ?? 0) + (inDegree.get(id) ?? 0)
      if (degree > bestDegree) {
        bestDegree = degree
        root = id
      }
    }
  }
  const rootId = root ?? ids[0] ?? ''

  // Hop distance over the relationship topology (traversed both ways so that
  // incoming clues are layered next to their subject).
  const hops = new Map<string, number>([[rootId, 0]])
  const queue: string[] = [rootId]
  for (let cursor = 0; cursor < queue.length; cursor += 1) {
    const current = queue[cursor]
    const nextHop = (hops.get(current) ?? 0) + 1
    for (const neighbor of adjacency.get(current) ?? []) {
      if (!hops.has(neighbor)) {
        hops.set(neighbor, nextHop)
        queue.push(neighbor)
      }
    }
  }
  let maxHop = 0
  for (const hop of hops.values()) maxHop = Math.max(maxHop, hop)

  const layers = new Map<number, string[]>()
  for (const id of ids) {
    const hop = hops.get(id) ?? maxHop + 1
    const bucket = layers.get(hop)
    if (bucket) bucket.push(id)
    else layers.set(hop, [id])
  }
  const seeds = new Map<string, { x: number; y: number }>()
  for (const hop of Array.from(layers.keys()).sort((a, b) => a - b)) {
    const bucket = layers.get(hop) ?? []
    const rotation = hop * 0.37
    bucket.forEach((id, index) => {
      const angle = rotation + (index / bucket.length) * Math.PI * 2
      const radius = hop === 0 ? 0 : hop * LAYER_GAP
      seeds.set(id, {
        x: CENTER_X + Math.cos(angle) * radius,
        y: CENTER_Y + Math.sin(angle) * radius,
      })
    })
  }

  const nodes: GraphNode[] = results.map((result) => {
    const seed = seeds.get(result.id) ?? { x: CENTER_X, y: CENTER_Y }
    return {
      id: result.id,
      label: truncateLabel(result.label),
      kind: result.kind,
      hop: hops.get(result.id) ?? maxHop + 1,
      x: seed.x,
      y: seed.y,
      outDegree: outDegree.get(result.id) ?? 0,
      inDegree: inDegree.get(result.id) ?? 0,
    }
  })

  const links: GraphLink[] = usableEdges.map((edge) => ({
    source: edge.source,
    target: edge.target,
    confidence: edge.confidence,
  }))

  const simulation = forceSimulation<GraphNode, GraphLink>(nodes)
    .force(
      'link',
      forceLink<GraphNode, GraphLink>(links)
        .id((node) => node.id)
        .distance(LINK_DISTANCE)
        .strength(0.55),
    )
    .force('charge', forceManyBody<GraphNode>().strength(-320).distanceMax(700))
    .force('center', forceCenter<GraphNode>(CENTER_X, CENTER_Y))
    .force('collide', forceCollide<GraphNode>().radius(COLLIDE_RADIUS).strength(0.9))
    .stop()
  for (let tick = 0; tick < TICK_COUNT; tick += 1) simulation.tick()

  const byId = new Map(nodes.map((node) => [node.id, node]))
  const resolve = (value: string | number | GraphNode): GraphNode | undefined =>
    typeof value === 'object' ? value : byId.get(String(value))
  const edgesToRender: RenderedEdge[] = []
  links.forEach((link, index) => {
    const source = resolve(link.source)
    const target = resolve(link.target)
    if (!source || !target) return
    const dx = target.x - source.x
    const dy = target.y - source.y
    const length = Math.hypot(dx, dy)
    if (length === 0) return
    const ux = dx / length
    const uy = dy / length
    edgesToRender.push({
      key: `${source.id}->${target.id}-${index}`,
      x1: source.x + ux * NODE_RADIUS,
      y1: source.y + uy * NODE_RADIUS,
      x2: target.x - ux * (NODE_RADIUS + 5),
      y2: target.y - uy * (NODE_RADIUS + 5),
      confidence: link.confidence,
    })
  })

  let minX = Infinity
  let minY = Infinity
  let maxX = -Infinity
  let maxY = -Infinity
  for (const node of nodes) {
    const halfWidth = Math.max(NODE_RADIUS + 2, (node.label.length * 6) / 2)
    minX = Math.min(minX, node.x - halfWidth)
    maxX = Math.max(maxX, node.x + halfWidth)
    minY = Math.min(minY, node.y - NODE_RADIUS - 12)
    maxY = Math.max(maxY, node.y + NODE_RADIUS + 12)
  }
  const centerX = (minX + maxX) / 2
  const centerY = (minY + maxY) / 2
  const width = Math.max(maxX - minX + VIEW_PADDING * 2, MIN_VIEW_WIDTH)
  const height = Math.max(maxY - minY + VIEW_PADDING * 2, MIN_VIEW_HEIGHT)

  return {
    nodes,
    edges: edgesToRender,
    minX: centerX - width / 2,
    minY: centerY - height / 2,
    width,
    height,
    rootId,
    maxHop,
  }
}

export function ForgeRepositoryMapGraph(props: ForgeRepositoryMapGraphProps): JSX.Element {
  const { results, edges, selectedNode, onSelect, view, attempt, className } = props
  const layout = useMemo(
    () => computeLayout(results, edges, selectedNode),
    [results, edges, selectedNode],
  )
  const [viewState, setViewState] = useState<ViewState>({ x: 0, y: 0, scale: 1 })
  const svgRef = useRef<SVGSVGElement>(null)
  const dragRef = useRef<{
    pointerId: number
    clientX: number
    clientY: number
    x: number
    y: number
  } | null>(null)
  const markerId = `mc-graph-arrow-${useId().replace(/[^A-Za-z0-9_-]/g, '')}`

  const rootClass = className ? `mc-graph ${className}` : 'mc-graph'

  if (!layout) {
    return (
      <div data-testid="forgeRepoMapGraph" className={rootClass}>
        <p className="mc-caption">No nodes are published for this repository map view and attempt.</p>
      </div>
    )
  }

  const zoomBy = (delta: number) => {
    setViewState((current) => ({
      ...current,
      scale: clamp(current.scale + delta, MIN_SCALE, MAX_SCALE),
    }))
  }
  const resetView = () => setViewState({ x: 0, y: 0, scale: 1 })

  const onSurfacePointerDown = (event: PointerEvent<SVGRectElement>) => {
    if (event.button !== 0) return
    const svg = svgRef.current
    if (!svg) return
    dragRef.current = {
      pointerId: event.pointerId,
      clientX: event.clientX,
      clientY: event.clientY,
      x: viewState.x,
      y: viewState.y,
    }
    svg.setPointerCapture?.(event.pointerId)
  }
  const onSvgPointerMove = (event: PointerEvent<SVGSVGElement>) => {
    const drag = dragRef.current
    if (!drag || drag.pointerId !== event.pointerId) return
    const svg = svgRef.current
    if (!svg) return
    const start = clientToSvg(svg, drag.clientX, drag.clientY)
    const now = clientToSvg(svg, event.clientX, event.clientY)
    setViewState((current) => ({
      ...current,
      x: drag.x + (now.x - start.x),
      y: drag.y + (now.y - start.y),
    }))
  }
  const endPan = (event: PointerEvent<SVGSVGElement>) => {
    if (dragRef.current?.pointerId !== event.pointerId) return
    dragRef.current = null
    svgRef.current?.releasePointerCapture?.(event.pointerId)
  }
  const onNodeKeyDown = (event: KeyboardEvent<SVGGElement>, id: string) => {
    if (event.key !== 'Enter' && event.key !== ' ') return
    event.preventDefault()
    onSelect(id)
  }

  const viewCenterX = layout.minX + layout.width / 2
  const viewCenterY = layout.minY + layout.height / 2
  const transform = `translate(${viewState.x} ${viewState.y}) translate(${viewCenterX} ${viewCenterY}) scale(${viewState.scale}) translate(${-viewCenterX} ${-viewCenterY})`
  const rootLabel = layout.nodes.find((node) => node.id === layout.rootId)?.label ?? layout.rootId
  const description =
    `Repository map graph, ${view} view, attempt ${attempt}: ${layout.nodes.length} nodes and ` +
    `${layout.edges.length} relationships, up to ${layout.maxHop} hops from ${rootLabel}.`

  return (
    <div data-testid="forgeRepoMapGraph" className={rootClass}>
      <div className="mc-graph-controls">
        <button type="button" className="mc-btn mc-graph-zoom-btn" aria-label="Zoom in" onClick={() => zoomBy(ZOOM_STEP)}>+</button>
        <button type="button" className="mc-btn mc-graph-zoom-btn" aria-label="Zoom out" onClick={() => zoomBy(-ZOOM_STEP)}>−</button>
        <button type="button" className="mc-btn" onClick={resetView}>Reset</button>
        <span className="mc-caption">Drag to pan · select a node to inspect it</span>
      </div>

      <div className="mc-graph-viewport">
        <svg
          ref={svgRef}
          className="mc-graph-svg"
          aria-labelledby="mc-graph-title"
          viewBox={`${layout.minX} ${layout.minY} ${layout.width} ${layout.height}`}
          preserveAspectRatio="xMidYMid meet"
          onPointerMove={onSvgPointerMove}
          onPointerUp={endPan}
          onPointerCancel={endPan}
        >
          <title id="mc-graph-title">{description}</title>
          <defs>
            <marker
              id={markerId}
              viewBox="0 -5 10 10"
              refX="10"
              refY="0"
              markerWidth="6"
              markerHeight="6"
              orient="auto"
            >
              <path d="M0,-5 L10,0 L0,5 Z" className="mc-graph-arrow" />
            </marker>
          </defs>
          <rect
            className="mc-graph-surface"
            x={layout.minX}
            y={layout.minY}
            width={layout.width}
            height={layout.height}
            onPointerDown={onSurfacePointerDown}
          />
          <g className="mc-graph-content" transform={transform}>
            <g aria-hidden="true">
              {layout.edges.map((edge) => (
                <g key={edge.key}>
                  <line
                    className={`mc-graph-edge ${edge.confidence}`}
                    x1={edge.x1}
                    y1={edge.y1}
                    x2={edge.x2}
                    y2={edge.y2}
                    markerEnd={`url(#${markerId})`}
                  />
                  <text
                    className="mc-graph-edge-label"
                    x={(edge.x1 + edge.x2) / 2}
                    y={(edge.y1 + edge.y2) / 2 - 5}
                    textAnchor="middle"
                  >
                    {CONFIDENCE_LABEL[edge.confidence]}
                  </text>
                </g>
              ))}
            </g>
            <g>
              {layout.nodes.map((node) => {
                const isSelected = node.id === selectedNode
                return (
                  <g
                    key={node.id}
                    className={isSelected ? 'mc-graph-node is-selected' : 'mc-graph-node'}
                    role="button"
                    tabIndex={0}
                    aria-pressed={isSelected}
                    aria-label={
                      `${node.label}, ${node.kind}. ${node.outDegree} outgoing and ` +
                      `${node.inDegree} incoming relationships` +
                      `${isSelected ? ', selected' : ''}. Activate to inspect.`
                    }
                    onClick={() => onSelect(node.id)}
                    onKeyDown={(event) => onNodeKeyDown(event, node.id)}
                  >
                    <circle cx={node.x} cy={node.y} r={NODE_RADIUS} />
                    <text
                      className="mc-graph-label"
                      x={node.x}
                      y={node.y - NODE_RADIUS - 5}
                      textAnchor="middle"
                      aria-hidden="true"
                    >
                      {node.label}
                    </text>
                  </g>
                )
              })}
            </g>
          </g>
        </svg>
      </div>

      <div className="mc-graph-legend" aria-label="Relationship confidence legend">
        {CONFIDENCE_ORDER.map((confidence) => (
          <span key={confidence} className="mc-graph-legend-item">
            <span className={`mc-graph-legend-line ${confidence}`} aria-hidden="true" />
            {CONFIDENCE_LABEL[confidence]}
          </span>
        ))}
        <span className="mc-graph-legend-item">Arrow shows direction</span>
      </div>
    </div>
  )
}
