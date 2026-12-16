import { useEffect, useState } from 'react'
import type { ConversationSummary } from '../lib/api'
import { roomOn, type Modules } from '../lib/modules'
import { clampMenuWidth, MENU_WIDTH, type Menu } from '../lib/themes'

export type Room = 'overview' | 'brain' | 'conversation' | 'runs' | 'backlog' | 'skills' | 'home' | 'kitchen' | 'settings'

type Props = {
  room: Room
  menu: Menu
  menuWidth: number
  notes: number
  activeRuns: number
  /** active runs Jev says need a look */
  needLook?: number
  drafts: number
  recent: ConversationSummary[]
  openConversation: string | null
  online: boolean
  modules: Modules
  brainLine: string
  onRoom(room: Room): void
  onNewConversation(): void
  onOpenConversation(id: string): void
  onMenu(menu: Menu): void
  /** Dragging the edge: a new width, or icons only when dragged very narrow. */
  onResize(menu: Menu, width?: number): void
}

const RECENT = 6
const ICONS_BELOW = 10 // rem: dragged narrower than this, the menu folds to icons

function rootRem(): number {
  return Number.parseFloat(getComputedStyle(document.documentElement).fontSize) || 16
}

/** The menu's right edge: drag it, double-click it for the standard width, or use the arrow keys. */
function ResizeEdge({ menu, width, onResize }: { menu: Menu; width: number; onResize: Props['onResize'] }) {
  const startDrag = (event: React.PointerEvent<HTMLDivElement>) => {
    if (event.button !== 0) return
    event.preventDefault()
    const edge = event.currentTarget
    edge.setPointerCapture(event.pointerId)
    document.body.classList.add('resizing')
    const move = (e: PointerEvent) => {
      const rem = e.clientX / rootRem()
      if (rem < ICONS_BELOW) onResize('icons')
      else onResize('wide', clampMenuWidth(rem))
    }
    const end = () => {
      edge.removeEventListener('pointermove', move)
      edge.removeEventListener('pointerup', end)
      edge.removeEventListener('pointercancel', end)
      document.body.classList.remove('resizing')
    }
    edge.addEventListener('pointermove', move)
    edge.addEventListener('pointerup', end)
    edge.addEventListener('pointercancel', end)
  }
  return (
    <div
      className="side-edge"
      role="separator"
      aria-orientation="vertical"
      aria-label="Menu width"
      aria-valuemin={MENU_WIDTH.min}
      aria-valuemax={MENU_WIDTH.max}
      aria-valuenow={menu === 'wide' ? width : MENU_WIDTH.min}
      aria-valuetext={menu === 'wide' ? `${width} rem` : 'icons only'}
      tabIndex={0}
      title="Drag to resize. Double-click for the standard width."
      onPointerDown={startDrag}
      onDoubleClick={() => onResize('wide', MENU_WIDTH.standard)}
      onKeyDown={(event) => {
        if (event.key === 'ArrowRight') onResize('wide', menu === 'wide' ? clampMenuWidth(width + 1) : MENU_WIDTH.min)
        else if (event.key === 'ArrowLeft') {
          if (menu === 'wide' && width <= MENU_WIDTH.min) onResize('icons')
          else if (menu === 'wide') onResize('wide', clampMenuWidth(width - 1))
        } else return
        event.preventDefault()
      }}
    />
  )
}

const ROOMS: { id: Room; label: string; icon: string }[] = [
  // a gauge: the state of everything
  { id: 'overview', label: 'Overview', icon: 'M4 18a8 8 0 1 1 16 0M12 18l4-6M7 14.5h1.5M15.5 14.5H17M12 10v1.5' },
  // three linked bodies
  { id: 'brain', label: 'Brain', icon: 'M6 7a2 2 0 1 0 0-.01M18 5a2 2 0 1 0 0-.01M14 18a2 2 0 1 0 0-.01M7.8 7.4l8.3-1.9M7 8.8l5.9 7.6M17.2 6.9l-2.5 9.2' },
  // lines of talk
  { id: 'conversation', label: 'Conversations', icon: 'M4 6h16M4 11h11M4 16h14M4 21h7' },
  // a checklist with a play mark
  { id: 'runs', label: 'Runs', icon: 'M4 6l2 2 3-3M4 13l2 2 3-3M12 6h8M12 13h8M5 19.5v-3l3 1.5z' },
  { id: 'backlog', label: 'Backlog', icon: 'M4 5h16v4H4zM6 13h12M6 17h9M6 21h5' },
  // a puzzle piece: a skill slots into the agent
  { id: 'skills', label: 'Skills', icon: 'M5 9h3a2 2 0 1 1 4 0h3v3a2 2 0 1 1 0 4v3H5v-3a2 2 0 1 0 0-4z' },
  // a house
  { id: 'home', label: 'Home', icon: 'M4 11l8-7 8 7M6 9.5V20h12V9.5M10 20v-5h4v5' },
  // a pot with a lid
  { id: 'kitchen', label: 'Kitchen', icon: 'M5 10h14v7a3 3 0 0 1-3 3H8a3 3 0 0 1-3-3zM3 10h18M10 7h4M12 3v2M2 13h3M19 13h3' },
  // sliders
  { id: 'settings', label: 'Settings', icon: 'M4 7h9M17 7h3M4 17h3M11 17h9M15 5v4M9 15v4' },
]

function Icon({ d }: { d: string }) {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path d={d} />
    </svg>
  )
}

/** The left menu: pages, a new conversation, the latest conversations, and whether NOVA is up. */
export function Sidebar(props: Props) {
  const { room, menu, notes, activeRuns, recent, openConversation, online, brainLine } = props
  const wide = menu === 'wide'
  const count = (id: Room) =>
    id === 'brain' && notes ? notes : id === 'conversation' && recent.length ? recent.length : null

  // the version the running core reports, not the one this page was built from
  const [version, setVersion] = useState('')
  useEffect(() => {
    fetch('/api/health').then((r) => (r.ok ? r.json() : null)).then((h) => setVersion(h?.version ?? ''), () => {})
  }, [])

  return (
    <nav className="side" data-menu={menu} aria-label="NOVA">
      <div className="side-mark">
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <path d="M12 1.5l2.3 8.2 8.2 2.3-8.2 2.3-2.3 8.2-2.3-8.2-8.2-2.3 8.2-2.3z" />
        </svg>
        <div className="side-name">
          <b>NOVA{version && <small className="data" title="The version NOVA is running">v{version}</small>}</b>
          <span>Personal intelligence</span>
        </div>
      </div>

      <button type="button" className="side-new" onClick={props.onNewConversation} title="New conversation (Ctrl K)">
        <Icon d="M12 5v14M5 12h14" />
        <span className="side-label">New conversation</span>
        <kbd>Ctrl K</kbd>
      </button>

      <h2 className="side-heading">Workspace</h2>
      <ul className="side-rooms">
        {ROOMS.filter(({ id }) => roomOn(id, props.modules)).map(({ id, label, icon }) => (
          <li key={id}>
            <button
              type="button"
              aria-current={room === id ? 'page' : undefined}
              aria-label={label}
              title={wide ? undefined : label}
              onClick={() => props.onRoom(id)}
            >
              <Icon d={icon} />
              <span className="side-label">{label}</span>
              {id === 'runs' && activeRuns > 0 ? (
                <span className="side-badge" data-alert={(props.needLook ?? 0) > 0 || undefined}
                  aria-label={`${activeRuns} active${props.needLook ? `, ${props.needLook} need a look` : ''}`}>{activeRuns}</span>
              ) : id === 'skills' && props.drafts > 0 ? (
                <span className="side-badge" aria-label={`${props.drafts} drafts waiting`}>{props.drafts}</span>
              ) : (
                count(id) !== null && <span className="side-count data">{count(id)}</span>
              )}
            </button>
          </li>
        ))}
      </ul>

      {recent.length > 0 && (
        <section className="side-recent" aria-labelledby="side-recent-title">
          <h2 className="side-heading" id="side-recent-title">Recent conversations</h2>
          <ul>
            {recent.slice(0, RECENT).map((c) => (
              <li key={c.id}>
                <button
                  type="button"
                  aria-current={room === 'conversation' && openConversation === c.id ? 'true' : undefined}
                  onClick={() => props.onOpenConversation(c.id)}
                >
                  {c.title || 'Untitled'}
                </button>
              </li>
            ))}
          </ul>
        </section>
      )}

      <footer className="side-foot">
        <p className="side-status" data-online={online} title={wide ? undefined : online ? 'NOVA is online' : 'NOVA is offline'}>
          <i aria-hidden="true" />
          <span className="side-label">
            <b>{online ? 'NOVA is online' : "NOVA's core is not answering"}</b>
            <span>{online ? brainLine : 'Start it: uv run nova serve'}</span>
          </span>
        </p>
        <button
          type="button"
          className="side-fold"
          aria-label={wide ? 'Show icons only' : 'Show the full menu'}
          title={wide ? 'Show icons only' : 'Show the full menu'}
          onClick={() => props.onMenu(wide ? 'icons' : 'wide')}
        >
          <Icon d={wide ? 'M15 6l-6 6 6 6' : 'M9 6l6 6-6 6'} />
        </button>
      </footer>
      <ResizeEdge menu={menu} width={props.menuWidth} onResize={props.onResize} />
    </nav>
  )
}
