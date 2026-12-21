import { useState } from 'react'
import { skillsLabel } from '../lib/skillpick'
import {
  conversationMeta,
  isFinal,
  isFolded,
  loadFolded,
  saveFolded,
  SOURCE_LABEL,
  STATUS_WORDS,
  type Workspace,
  type WorkspaceSession,
} from '../lib/runs'

type Props = {
  workspaces: Workspace[]
  openId: string | null
  /** pick mode (Clean up): a checkbox per conversation instead of opening it */
  picking: boolean
  picked: Set<string>
  onTogglePick(session: string): void
  onOpen(id: string): void
  onNew(space: Workspace): void
  onAdd(path: string): Promise<void>
  onRemove(path: string): void
  /** conversations that finished since the owner looked: a dot on their row */
  unread?: Set<string>
}

const KIND_HINT: Record<string, string> = {
  project: 'A project from the Projects tab: the agent works on its own branch of each repo and you merge or discard the result, unless you chose to work in place or only to plan',
  automated: 'Runs NOVA started itself: schedules, reviews, memory passes and its own checks',
}

/** The Runs sidebar: each workspace with its conversations, folded as the owner left it. */
export function WorkspaceTree({ workspaces, openId, picking, picked, onTogglePick, onOpen, onNew, onAdd, onRemove, unread }: Props) {
  const [folded, setFolded] = useState(loadFolded)
  const [adding, setAdding] = useState(false)
  const [path, setPath] = useState('')
  const [addError, setAddError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const toggle = (key: string) => {
    const next = { ...folded, [key]: !isFolded(key, folded) }
    setFolded(next)
    saveFolded(next)
  }

  return (
    <>
      <ul className="ws-tree" aria-label="Workspaces">
        {workspaces.map((space) => {
          const shut = isFolded(space.key, folded)
          const count = space.sessions.length + space.more
          return (
            <li key={space.key} className="ws">
              <div className="ws-head">
                <button type="button" className="ws-fold" aria-expanded={!shut} onClick={() => toggle(space.key)}>
                  <span className="ws-name">{space.name}</span>
                  {space.kind === 'folder' ? (
                    space.shown && <span className="ws-path" title={`Folder ${space.path}: the agent works straight in it`}>{space.shown}</span>
                  ) : (
                    <span className="ws-path" title={KIND_HINT[space.kind]}>{space.kind === 'project' ? 'project' : 'started by NOVA'}</span>
                  )}
                  <span className="ws-count">{count}</span>
                </button>
                {space.kind !== 'automated' && (
                  <button type="button" className="ws-new" aria-label={`New chat in ${space.name}`} title={`New chat in ${space.name}`} onClick={() => onNew(space)}>
                    +
                  </button>
                )}
              </div>
              {!shut && (
                <>
                  {space.sessions.length === 0 ? (
                    <p className="ws-empty">
                      No conversations yet. The + starts one {space.kind === 'project' ? 'on this project' : 'in this folder'}.
                      {space.kind === 'folder' && space.path && space.more === 0 && (
                        <button type="button" className="link" onClick={() => onRemove(space.path!)}>Remove workspace</button>
                      )}
                    </p>
                  ) : (
                    <ul className="ws-sessions">
                      {space.sessions.map((s) => (
                        <li key={s.session}>
                          {picking ? (
                            <label className="runs-pick" data-off={!isFinal(s.latest) || undefined}>
                              <input
                                type="checkbox"
                                checked={picked.has(s.session)}
                                disabled={!isFinal(s.latest)}
                                onChange={() => onTogglePick(s.session)}
                              />
                              <SessionRow s={s} automated={space.kind === 'automated'} unread={unread?.has(s.session)} />
                            </label>
                          ) : (
                            <button
                              type="button"
                              aria-current={openId && s.ids.includes(openId) ? 'true' : undefined}
                              onClick={() => onOpen(s.latest.id)}
                            >
                              <SessionRow s={s} automated={space.kind === 'automated'} unread={unread?.has(s.session)} />
                            </button>
                          )}
                        </li>
                      ))}
                    </ul>
                  )}
                  {space.more > 0 && <p className="ws-empty">{space.more} older: use Find a past session</p>}
                </>
              )}
            </li>
          )
        })}
      </ul>
      {adding ? (
        <form
          className="ws-add"
          onSubmit={async (event) => {
            event.preventDefault()
            if (!path.trim()) return
            setBusy(true)
            setAddError(null)
            try {
              await onAdd(path.trim())
              setPath('')
              setAdding(false)
            } catch (e) {
              setAddError((e as Error).message)
            } finally {
              setBusy(false)
            }
          }}
        >
          <label className="visually-hidden" htmlFor="ws-add-path">Folder path</label>
          <input id="ws-add-path" value={path} placeholder="~/projects/something" autoFocus onChange={(e) => setPath(e.target.value)} />
          <button type="submit" className="composer-send" disabled={busy || !path.trim()}>Add</button>
          <button type="button" className="quiet" onClick={() => { setAdding(false); setAddError(null) }}>Cancel</button>
          {addError && <p className="answer-error">{addError}</p>}
          <p className="ws-hint">
            Adds the folder to this list so you can start chats in it. Nothing changes on disk. For several repos
            that change together, make a project in the Projects tab instead.
          </p>
        </form>
      ) : (
        <button type="button" className="quiet ws-add-open" onClick={() => setAdding(true)}>Add workspace</button>
      )}
      <details className="ws-help">
        <summary>What is a workspace?</summary>
        <p>A workspace groups your conversations by where the agent worked, so you can find them and go on with them.</p>
        <p><b>A folder</b> is a place on disk. The agent works straight in it: what it changes is changed at once.</p>
        <p>
          <b>A project</b> is a set of repos you named in the Projects tab. The agent works on its own branch of each,
          and you merge or discard the result, so your checkouts stay as they are until you decide. (Not when you
          tick Work in place or only plan: then it works in your checkouts, without branches.)
        </p>
        <p><b>Automated</b> holds what NOVA started itself: schedules, reviews, memory passes and its own checks.</p>
      </details>
    </>
  )
}

/** A conversation in the tree: status of its latest run, what it was about, and when it last ran. */
function SessionRow({ s, automated, unread }: { s: WorkspaceSession; automated: boolean; unread?: boolean }) {
  return (
    <>
      <span className="run-status" data-status={s.latest.status}>{STATUS_WORDS[s.latest.status]}</span>
      <span className="runs-title">
        {unread && <span className="ws-unread" role="img" aria-label="Unread" />}
        {s.skill ? `${skillsLabel(s.skill)}: ${s.title}` : s.title}
      </span>
      <span className="runs-meta">
        {automated && s.source && SOURCE_LABEL[s.source] && <span className="runs-source">{SOURCE_LABEL[s.source]}</span>}
        {conversationMeta(s)}
      </span>
    </>
  )
}
