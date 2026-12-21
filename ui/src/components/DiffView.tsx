import { useMemo, useState } from 'react'
import { diffLineCount, parseDiff, sameLine, type DiffFile, type DiffLine, type LineComment } from '../lib/diff'

/** The owner's line comments for the next message; without `add` the diff can only be read. */
export type Review = { comments: LineComment[]; add?(comment: LineComment): void; remove(comment: LineComment): void }

const OPEN_LINES = 800 // a longer diff starts with its files folded

const STATE_WORDS = { changed: '', added: 'new', deleted: 'deleted', renamed: 'renamed' } as const

function Line({ scope, repo, path, line, review }: { scope: string; repo: string; path: string; line: DiffLine; review: Review }) {
  const [writing, setWriting] = useState(false)
  const [draft, setDraft] = useState('')
  const removed = line.kind === 'del'
  const at = { scope, repo, path, line: (removed ? line.old : line.new) ?? 0, removed }
  const notes = review.comments.filter((c) => sameLine(c, at))
  const numbers = (
    <>
      <span>{line.old ?? ''}</span>
      <span>{line.new ?? ''}</span>
    </>
  )
  const add = () => {
    if (!draft.trim()) return
    review.add?.({ ...at, code: line.text, text: draft.trim() })
    setDraft('')
    setWriting(false)
  }
  return (
    <>
      <div className="diff-line" data-kind={line.kind}>
        {review.add ? (
          <button type="button" className="diff-nums" title="Comment on this line" aria-label={`Comment on ${removed ? 'removed ' : ''}line ${at.line}`} onClick={() => setWriting(true)}>
            {numbers}
          </button>
        ) : <span className="diff-nums">{numbers}</span>}
        <code>{line.kind === 'add' ? '+' : line.kind === 'del' ? '−' : ' '}{line.text}</code>
      </div>
      {notes.map((c, i) => (
        <p key={i} className="diff-note">
          <span>{c.text}</span>
          <button type="button" className="quiet" onClick={() => review.remove(c)}>Remove</button>
        </p>
      ))}
      {writing && (
        <form className="diff-note diff-note-form" onSubmit={(e) => { e.preventDefault(); e.stopPropagation(); add() }}>
          <textarea
            autoFocus
            rows={2}
            value={draft}
            aria-label={`Comment on ${removed ? 'removed ' : ''}line ${at.line} of ${path}`}
            placeholder="What should the agent do about this line?"
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Escape') setWriting(false)
              if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) add()
            }}
          />
          <button type="submit" className="quiet" disabled={!draft.trim()}>Add comment</button>
          <button type="button" className="quiet" onClick={() => setWriting(false)}>Cancel</button>
        </form>
      )}
    </>
  )
}

function FileDiff({ scope, repo, file, review, startOpen }: { scope: string; repo: string; file: DiffFile; review: Review; startOpen: boolean }) {
  const [open, setOpen] = useState(startOpen)
  const [opened, setOpened] = useState(startOpen) // once opened the body stays mounted, so a draft survives folding
  const notes = review.comments.filter((c) => c.scope === scope && c.repo === repo && c.path === file.path).length
  return (
    <details className="diff-file" open={open} onToggle={(e) => {
      const now = e.currentTarget.open
      setOpen(now)
      if (now) setOpened(true)
    }}>
      <summary>
        <span className="diff-path">{file.from ? `${file.from} → ${file.path}` : file.path}</span>
        {STATE_WORDS[file.state] && <span className="diff-state">{STATE_WORDS[file.state]}</span>}
        {notes > 0 && <span className="diff-state">{notes} {notes === 1 ? 'comment' : 'comments'}</span>}
        <span className="changes-count"><i className="changes-add">+{file.added}</i> <i className="changes-del">−{file.removed}</i></span>
      </summary>
      {opened && (
        <div className="diff-body" hidden={!open}>
          {file.binary && <p className="run-note">A binary file: no lines to show.</p>}
          {!file.binary && file.hunks.length === 0 && <p className="run-note">No line changed.</p>}
          {file.hunks.map((hunk, h) => (
            <div key={h} className="diff-hunk">
              <div className="diff-line" data-kind="hunk"><span className="diff-nums" /><code>{hunk.header}</code></div>
              {hunk.lines.map((line, i) => <Line key={i} scope={scope} repo={repo} path={file.path} line={line} review={review} />)}
            </div>
          ))}
        </div>
      )}
    </details>
  )
}

/** A repo's diff file by file, with line numbers; a click on a line's number leaves a comment for the agent. */
export function DiffView({ text, repo, review, scope = '' }: { text: string; repo: string; review: Review; /** a run id when this is one message's diff */ scope?: string }) {
  const files = useMemo(() => parseDiff(text), [text])
  if (!files.length) return <p className="run-note">No changes to show.</p>
  const startOpen = diffLineCount(files) <= OPEN_LINES
  return (
    <div className="diff">
      {review.add && <p className="run-note">Click a line number to comment on that line; your comments go with your next message.</p>}
      {files.map((file) => <FileDiff key={file.path} scope={scope} repo={repo} file={file} review={review} startOpen={startOpen} />)}
    </div>
  )
}
