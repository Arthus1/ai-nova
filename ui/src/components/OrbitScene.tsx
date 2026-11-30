import { Canvas, useFrame, type ThreeEvent } from '@react-three/fiber'
import { useMemo, useRef } from 'react'
import * as THREE from 'three'
import SpriteText from 'three-spritetext'
import { GROUPS, type Connection, type State } from '../lib/connections'

export type OrbitColors = { ok: string; warn: string; down: string; off: string; orbit: string; label: string; accent: string }

type Props = {
  connections: Connection[]
  selected: string | null
  hovered: string | null
  colors: OrbitColors
  still: boolean
  onSelect(id: string): void
  onHover(id: string | null): void
}

// Brains close to the core, agent tools furthest out; each orbit tilted its own way, like a gyroscope.
const ORBITS = [
  { radius: 2.0, tilt: [1.18, 0, -0.22], speed: 0.07 },
  { radius: 2.75, tilt: [1.26, 0, 0.16], speed: -0.05 },
  { radius: 3.35, tilt: [1.12, 0, -0.08], speed: 0.04 },
  { radius: 4.0, tilt: [1.3, 0, 0.2], speed: -0.03 },
] as const

const PROBLEM = new Set<State>(['down', 'warn'])

/** A soft round light, drawn once and shared by every glow sprite. */
function glowTexture(): THREE.Texture {
  const size = 128
  const canvas = document.createElement('canvas')
  canvas.width = canvas.height = size
  const g = canvas.getContext('2d')!
  const gradient = g.createRadialGradient(size / 2, size / 2, 0, size / 2, size / 2, size / 2)
  gradient.addColorStop(0, 'rgba(255,255,255,1)')
  gradient.addColorStop(0.25, 'rgba(255,255,255,0.45)')
  gradient.addColorStop(1, 'rgba(255,255,255,0)')
  g.fillStyle = gradient
  g.fillRect(0, 0, size, size)
  const texture = new THREE.CanvasTexture(canvas)
  texture.colorSpace = THREE.SRGBColorSpace
  return texture
}

function Ring({ radius, color }: { radius: number; color: string }) {
  const geometry = useMemo(() => {
    const points = Array.from({ length: 129 }, (_, i) => {
      const a = (i / 128) * Math.PI * 2
      return new THREE.Vector3(Math.cos(a) * radius, 0, Math.sin(a) * radius)
    })
    return new THREE.BufferGeometry().setFromPoints(points)
  }, [radius])
  return (
    <lineLoop geometry={geometry}>
      <lineBasicMaterial color={color} transparent opacity={0.55} />
    </lineLoop>
  )
}

function Node({ c, angle, radius, colors, glow, lit, onSelect, onHover, still }: {
  c: Connection; angle: number; radius: number; colors: OrbitColors; glow: THREE.Texture; lit: boolean; still: boolean
  onSelect(id: string): void; onHover(id: string | null): void
}) {
  const halo = useRef<THREE.Sprite>(null)
  const problem = PROBLEM.has(c.state)
  const color = colors[c.state]
  const size = problem ? 0.15 : 0.1
  const position: [number, number, number] = [Math.cos(angle) * radius, 0, Math.sin(angle) * radius]
  const label = useMemo(() => {
    const text = new SpriteText(c.name, 0.24, colors.label)
    text.fontFace = 'Atkinson Hyperlegible Next Variable, system-ui, sans-serif'
    text.fontWeight = '600'
    text.material.depthWrite = false
    text.center.set(0.5, -1.05) // drawn above its light on screen, whatever the orbit's tilt
    return text
  }, [c.name, colors.label])

  useFrame(({ clock }) => {
    if (!halo.current) return
    const base = lit ? 1.25 : problem ? 1 : 0.62
    const beat = problem && !still ? 1 + 0.28 * Math.sin(clock.elapsedTime * (c.state === 'down' ? 4 : 2)) : 1
    halo.current.scale.setScalar(base * beat)
  })

  const enter = (e: ThreeEvent<PointerEvent>) => {
    e.stopPropagation()
    onHover(c.id)
    document.body.style.cursor = 'pointer'
  }
  const leave = () => {
    onHover(null)
    document.body.style.cursor = ''
  }
  return (
    <group position={position}>
      <sprite ref={halo}>
        <spriteMaterial map={glow} color={color} transparent depthWrite={false} blending={THREE.AdditiveBlending}
          opacity={c.state === 'off' ? 0.25 : 0.9} />
      </sprite>
      <mesh onPointerOver={enter} onPointerOut={leave} onClick={(e) => { e.stopPropagation(); onSelect(c.id) }}>
        <sphereGeometry args={[lit ? size * 1.35 : size, 20, 20]} />
        {/* off on purpose: a faint shell, so it reads as "not in use" rather than a light */}
        <meshBasicMaterial color={color} transparent={c.state === 'off'} opacity={c.state === 'off' ? 0.35 : 1}
          wireframe={c.state === 'off'} />
      </mesh>
      {lit && (
        <mesh rotation={[Math.PI / 2, 0, 0]}>
          <torusGeometry args={[size * 2.3, 0.012, 8, 40]} />
          <meshBasicMaterial color={colors.accent} />
        </mesh>
      )}
      {(problem || lit) && <primitive object={label} />}
    </group>
  )
}

function Orbit({ index, items, colors, glow, selected, hovered, still, onSelect, onHover }: {
  index: number; items: Connection[]; colors: OrbitColors; glow: THREE.Texture; selected: string | null
  hovered: string | null; still: boolean; onSelect(id: string): void; onHover(id: string | null): void
}) {
  const spin = useRef<THREE.Group>(null)
  const { radius, tilt, speed } = ORBITS[index]
  const paused = items.some((c) => c.id === hovered || c.id === selected) // hold still while you look
  useFrame((_, delta) => {
    if (spin.current && !still && !paused) spin.current.rotation.y += speed * delta
  })
  return (
    <group rotation={tilt as unknown as [number, number, number]}>
      <Ring radius={radius} color={colors.orbit} />
      <group ref={spin} rotation={[0, index * 0.9, 0]}>
        {items.map((c, i) => (
          <Node key={c.id} c={c} radius={radius} angle={(i / items.length) * Math.PI * 2} colors={colors} glow={glow}
            lit={c.id === selected || c.id === hovered} still={still} onSelect={onSelect} onHover={onHover} />
        ))}
      </group>
    </group>
  )
}

/** Every connection as a light orbiting NOVA: brains close in, agent tools furthest out. */
export default function OrbitScene({ connections, selected, hovered, colors, still, onSelect, onHover }: Props) {
  const glow = useMemo(glowTexture, [])
  const groups = GROUPS.map((g) => connections.filter((c) => c.group === g))
  return (
    <Canvas className="orbit-canvas" frameloop={still ? 'demand' : 'always'} dpr={[1, 2]}
      camera={{ position: [0, 1.8, 11.6], fov: 42 }} gl={{ alpha: true, antialias: true }}
      onCreated={({ camera }) => camera.lookAt(0, 0, 0)} onPointerMissed={() => onHover(null)}>
      {groups.map((items, i) => items.length > 0 && (
        <Orbit key={GROUPS[i]} index={i} items={items} colors={colors} glow={glow} selected={selected}
          hovered={hovered} still={still} onSelect={onSelect} onHover={onHover} />
      ))}
    </Canvas>
  )
}
