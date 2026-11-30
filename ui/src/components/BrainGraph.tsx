import ForceGraph3D from '3d-force-graph'
import { forwardRef, useEffect, useImperativeHandle, useRef, useState } from 'react'
import SpriteText from 'three-spritetext'
import type { Graph, GraphLink, GraphNode } from '../lib/api'
import type { Focus } from '../lib/focus'
import { withAlpha, type ColorOf } from '../lib/palette'

export type BrainGraphHandle = {
  /** The only way the answer path moves the camera or lights nodes. */
  focus(focus: Focus): void
  /** A node that was just remembered: born beside its neighbour, lit, flown to. */
  addNode(node: GraphNode, links: GraphLink[]): void
  flyTo(id: string): void
  clear(): void
  fit(): void
}

type Props = {
  graph: Graph
  colorOf: ColorOf
  /** The theme's colours for what the graph draws itself: lit nodes, labels, links. */
  ink: Ink
  /** Dim everything outside this kind+group (the legend's filter). */
  only: { kind: string; group: string | null } | null
  hidden: boolean
  onSelect(id: string | null): void
}

export type Ink = { accent: string; label: string; link: string }

type Positioned = GraphNode & { x?: number; y?: number; z?: number }

const FLIGHT_MS = 1400
const VIEW_DISTANCE = 260
// labels keep one size on screen; only the best-connected notes are named at rest
const LABEL_HEIGHT = 0.017
const NAMED_AT_REST = 6

function escapeHtml(text: string): string {
  return text.replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`)
}

function sizeOf(node: GraphNode): number {
  if (node.kind === 'note') return Math.min(6 + node.degree * 0.5, 26)
  if (node.kind === 'skill') return 2
  if (node.kind === 'hub') return 0.5
  return 1.3
}

export const BrainGraph = forwardRef<BrainGraphHandle, Props>(function BrainGraph(
  { graph, colorOf, ink, only, hidden, onSelect },
  ref,
) {
  const host = useRef<HTMLDivElement>(null)
  const instance = useRef<any>(null)
  const lit = useRef<Set<string>>(new Set())
  const labels = useRef<Map<string, any>>(new Map())
  const named = useRef<Set<string>>(new Set())
  const touched = useRef(false)
  const pendingFit = useRef(false)
  const onlyRef = useRef(only)
  const inkRef = useRef(ink)
  const colorOfRef = useRef(colorOf)
  const onSelectRef = useRef(onSelect)
  const [failed, setFailed] = useState(false)
  onSelectRef.current = onSelect

  const calm = () => window.matchMedia('(prefers-reduced-motion: reduce)').matches

  const repaint = () => {
    const g = instance.current
    if (!g) return
    // re-setting an accessor makes the library re-evaluate it for every node
    g.nodeColor(g.nodeColor()).linkColor(g.linkColor())
    for (const [id, label] of labels.current) {
      const on = lit.current.has(id)
      label.visible = on || (named.current.has(id) && lit.current.size === 0)
      label.color = on ? inkRef.current.accent : withAlpha(inkRef.current.label, 0.85)
    }
  }

  const find = (id: string): Positioned | undefined =>
    instance.current?.graphData().nodes.find((n: Positioned) => n.id === id)

  const flyTo = (id: string) => {
    const g = instance.current
    const node = find(id)
    if (!g || !node || node.x === undefined) return
    touched.current = true
    g.controls().autoRotate = false
    const reach = Math.hypot(node.x, node.y ?? 0, node.z ?? 0) || 1
    const ratio = 1 + VIEW_DISTANCE / reach
    g.cameraPosition(
      { x: node.x * ratio, y: (node.y ?? 0) * ratio, z: (node.z ?? 0) * ratio },
      node,
      calm() ? 0 : FLIGHT_MS,
    )
  }

  useImperativeHandle(ref, () => ({
    focus(focus) {
      if (focus.mode === 'none') return
      lit.current = new Set(focus.lit)
      repaint()
      if (focus.mode === 'fly') flyTo(focus.target)
    },
    addNode(node, links) {
      const g = instance.current
      if (!g) return
      const data = g.graphData()
      if (data.nodes.some((n: Positioned) => n.id === node.id)) return
      const known = new Set(data.nodes.map((n: Positioned) => n.id))
      const usable = links.filter((l) => known.has(l.target))
      const beside = usable.length ? find(usable[0].target) : undefined
      const born: Positioned = {
        ...node,
        x: (beside?.x ?? 0) + 6,
        y: (beside?.y ?? 0) + 6,
        z: (beside?.z ?? 0) + 6,
      }
      g.graphData({ nodes: [...data.nodes, born], links: [...data.links, ...usable] })
      lit.current = new Set([node.id])
      repaint()
      // let the layout take one breath before the camera goes there
      window.setTimeout(() => flyTo(node.id), calm() ? 0 : 500)
    },
    flyTo(id) {
      lit.current = new Set([id])
      repaint()
      flyTo(id)
    },
    clear() {
      lit.current = new Set()
      repaint()
    },
    fit() {
      instance.current?.zoomToFit(calm() ? 0 : 800, 60)
    },
  }))

  useEffect(() => {
    const el = host.current
    if (!el) return
    let g: any
    try {
      g = new ForceGraph3D(el, {
        controlType: 'orbit',
        rendererConfig: { antialias: true, alpha: true },
      })
    } catch {
      setFailed(true)
      return
    }
    instance.current = g
    touched.current = false
    labels.current = new Map()
    named.current = new Set(
      graph.nodes
        .filter((n) => n.kind === 'note')
        .sort((a, b) => b.degree - a.degree)
        .slice(0, NAMED_AT_REST)
        .map((n) => n.id),
    )
    // lets a browser test read where the camera is, to prove what moved it
    ;(el as any).__camera = () => g.cameraPosition()

    const colour = (node: Positioned) => {
      const base = colorOfRef.current(node)
      if (lit.current.has(node.id)) return inkRef.current.accent
      const filter = onlyRef.current
      const outside =
        filter && node.kind !== 'hub' &&
        (node.kind !== filter.kind || (filter.group !== null && node.group !== filter.group))
      if (outside) return withAlpha(base, 0.08)
      // while an answer is lit, everything else steps back
      return lit.current.size ? withAlpha(base, 0.22) : base
    }

    g.backgroundColor('rgba(0,0,0,0)')
      .showNavInfo(false)
      .enableNodeDrag(false)
      .nodeId('id')
      .nodeVal(sizeOf)
      .nodeRelSize(2.4)
      .nodeOpacity(0.92)
      .nodeResolution(12)
      .nodeColor(colour)
      // the label is set with innerHTML by the library, and titles come from notes
      .nodeLabel((node: Positioned) => (node.kind === 'hub' ? '' : escapeHtml(node.title)))
      .nodeThreeObjectExtend(true)
      .nodeThreeObject((node: Positioned) => {
        if (node.kind !== 'note') return undefined as any
        const label = new SpriteText(node.title, LABEL_HEIGHT, withAlpha(inkRef.current.label, 0.85))
        label.fontFace = 'Atkinson Hyperlegible Next Variable, sans-serif'
        label.fontWeight = '500'
        // a fixed size on screen: readable from afar, never a billboard up close
        label.material.sizeAttenuation = false
        label.material.depthWrite = false
        label.material.depthTest = false
        label.center.set(0.5, 1.9)
        label.visible = named.current.has(node.id)
        labels.current.set(node.id, label)
        return label
      })
      .linkColor((link: any) => {
        const a = typeof link.source === 'object' ? link.source.id : link.source
        const b = typeof link.target === 'object' ? link.target.id : link.target
        if (lit.current.has(a) && lit.current.has(b)) return withAlpha(inkRef.current.accent, 0.9)
        return withAlpha(inkRef.current.link, lit.current.size ? 0.06 : 0.2)
      })
      .linkWidth(0)
      .onNodeClick((node: Positioned) => {
        if (node.kind === 'hub') return
        lit.current = new Set([node.id])
        repaint()
        flyTo(node.id)
        onSelectRef.current(node.id)
      })
      .onBackgroundClick(() => {
        lit.current = new Set()
        repaint()
        onSelectRef.current(null)
      })
      .warmupTicks(80)
      .cooldownTime(4500)
      .onEngineStop(() => {
        // frame the whole brain once it has settled, unless the owner or an answer already moved the view
        if (touched.current) return
        if (!el.clientWidth) {
          // settled while another room was open: frame it when the graph is shown again
          pendingFit.current = true
          return
        }
        touched.current = true
        g.zoomToFit(calm() ? 0 : 700, 90)
      })
      .graphData({
        nodes: graph.nodes.map((n) => ({ ...n })),
        links: graph.links.map((l) => ({ ...l })),
      })

    // notes push each other apart so their names have room; facts stay close to their hub
    g.d3Force('charge')?.strength((node: Positioned) => (node.kind === 'note' ? -240 : -32))
    g.d3Force('link')?.distance((link: any) =>
      link.target?.kind === 'hub' ? 26 : link.source?.kind === 'note' && link.target?.kind === 'note' ? 78 : 44,
    )
    g.cameraPosition({ x: 0, y: 0, z: 620 })

    const controls = g.controls()
    controls.autoRotate = !calm()
    controls.autoRotateSpeed = 0.28
    const stopRotation = () => {
      touched.current = true
      controls.autoRotate = false
    }
    controls.addEventListener('start', stopRotation)

    const resize = new ResizeObserver(() => {
      if (el.clientWidth && el.clientHeight) g.width(el.clientWidth).height(el.clientHeight)
    })
    resize.observe(el)

    return () => {
      resize.disconnect()
      controls.removeEventListener('start', stopRotation)
      g.pauseAnimation()
      g._destructor?.()
      el.replaceChildren()
      instance.current = null
    }
    // the graph is built once per loaded graph; later changes arrive through the handle
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [graph])

  useEffect(() => {
    onlyRef.current = only
    repaint()
  }, [only])

  useEffect(() => {
    // a new theme: same graph, new colours
    inkRef.current = ink
    colorOfRef.current = colorOf
    repaint()
  }, [ink, colorOf])

  useEffect(() => {
    const g = instance.current
    if (!g) return
    if (hidden) {
      g.pauseAnimation()
      return
    }
    g.resumeAnimation()
    const el = host.current
    if (el?.clientWidth) g.width(el.clientWidth).height(el.clientHeight)
    if (pendingFit.current && !touched.current) {
      pendingFit.current = false
      touched.current = true
      g.zoomToFit(0, 90)
    }
  }, [hidden])

  if (failed) {
    const byGroup = new Map<string, GraphNode[]>()
    for (const node of graph.nodes) {
      if (node.kind === 'hub') continue
      byGroup.set(node.group, [...(byGroup.get(node.group) ?? []), node])
    }
    return (
      <div className="graph-fallback">
        <p>
          This browser could not start 3D graphics, so the brain is shown as a list. Everything else
          works the same.
        </p>
        {[...byGroup.entries()].map(([group, nodes]) => (
          <section key={group}>
            <h3>{group}</h3>
            <ul>
              {nodes.slice(0, 40).map((node) => (
                <li key={node.id}>
                  <button type="button" onClick={() => onSelect(node.id)}>{node.title}</button>
                </li>
              ))}
            </ul>
          </section>
        ))}
      </div>
    )
  }

  return <div ref={host} className="graph-canvas" aria-label="3D graph of notes, facts and skills" />
})
