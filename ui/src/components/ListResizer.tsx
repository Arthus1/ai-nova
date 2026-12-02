import { useEffect, useRef, useState, type CSSProperties, type PointerEvent as ReactPointerEvent } from 'react'
import { clampListWidth, LIST_DEFAULT, LIST_MIN, loadListWidth, saveListWidth } from '../lib/listWidth'

/** A page's list beside what is open: its width is dragged on the line between them (or set with the arrow keys
 * there), kept in this browser under `key`, and clamped to the room. `watch`: re-measure when it changes (the
 * room may not exist on every tab). Put `room` and `style` on the room, `list` on the list, `separator` between. */
export function useListResize(key: string, label: string, watch: unknown = null) {
  const room = useRef<HTMLDivElement>(null)
  const list = useRef<HTMLDivElement>(null)
  const [saved, setSaved] = useState<number | null>(() => loadListWidth(key))
  const roomWidth = () => room.current?.getBoundingClientRect().width ?? window.innerWidth
  const resizeTo = (px: number | null) => {
    const next = px === null ? null : clampListWidth(px, roomWidth())
    setSaved(next)
    saveListWidth(key, next)
  }
  const startDrag = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (event.button !== 0) return
    event.preventDefault()
    const left = room.current?.getBoundingClientRect().left ?? 0
    const handle = event.currentTarget
    handle.setPointerCapture(event.pointerId)
    const move = (e: PointerEvent) => setSaved(clampListWidth(e.clientX - left, roomWidth()))
    const stop = (e: PointerEvent) => {
      handle.removeEventListener('pointermove', move)
      handle.removeEventListener('pointerup', stop)
      handle.removeEventListener('pointercancel', stop)
      resizeTo(e.clientX - left)
    }
    handle.addEventListener('pointermove', move)
    handle.addEventListener('pointerup', stop)
    handle.addEventListener('pointercancel', stop)
  }
  // the room's and the list's real widths: a saved width is clamped to the room it is shown in, and the
  // separator reports the list's real width (the default is set by CSS per screen size)
  const [sizes, setSizes] = useState({ room: 0, list: LIST_DEFAULT })
  useEffect(() => {
    const el = room.current
    if (!el || typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(() =>
      setSizes({ room: el.getBoundingClientRect().width, list: list.current?.getBoundingClientRect().width ?? LIST_DEFAULT }),
    )
    observer.observe(el)
    return () => observer.disconnect()
  }, [watch])
  const fitted = saved === null ? null : sizes.room ? clampListWidth(saved, sizes.room) : saved
  const width = Math.round(fitted ?? sizes.list)

  const separator = (
    <div
      className="list-resize"
      role="separator"
      aria-orientation="vertical"
      aria-label={label}
      aria-valuemin={LIST_MIN}
      aria-valuenow={width}
      aria-valuemax={sizes.room ? clampListWidth(Infinity, sizes.room) : undefined}
      tabIndex={0}
      title="Drag to resize; double-click to reset"
      onPointerDown={startDrag}
      onDoubleClick={() => resizeTo(null)}
      onKeyDown={(e) => {
        if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
          e.preventDefault()
          resizeTo(width + (e.key === 'ArrowRight' ? 32 : -32))
        } else if (e.key === 'Home') {
          e.preventDefault()
          resizeTo(null)
        }
      }}
    />
  )
  return {
    room, list, separator,
    wide: (fitted ?? 0) >= 420,
    style: fitted === null ? undefined : ({ '--list-w': `${fitted}px` } as CSSProperties),
  }
}
