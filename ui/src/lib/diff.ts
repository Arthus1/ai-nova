// A unified diff (git diff --no-color) as files, hunks and numbered lines; and the owner's comments on lines.

export type DiffLine = { kind: 'add' | 'del' | 'ctx'; old: number | null; new: number | null; text: string }
export type DiffHunk = { header: string; lines: DiffLine[] }
export type DiffFile = {
  path: string
  /** the old path of a renamed file */
  from: string | null
  state: 'changed' | 'added' | 'deleted' | 'renamed'
  binary: boolean
  added: number
  removed: number
  hunks: DiffHunk[]
}

const HUNK = /^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@/
// git ends a path that has a space with a tab, and quotes one with unusual characters
const unquote = (path: string) => {
  const clean = path.replace(/\t$/, '')
  return clean.startsWith('"') && clean.endsWith('"') ? clean.slice(1, -1) : clean
}

export function parseDiff(text: string): DiffFile[] {
  const files: DiffFile[] = []
  let file: DiffFile | null = null
  let hunk: DiffHunk | null = null
  let oldLeft = 0 // lines the current hunk still owes, so a removed "-- x" is not read as a file header
  let newLeft = 0
  let oldNo = 0
  let newNo = 0
  for (const line of text.split('\n')) {
    if (file && hunk && (oldLeft > 0 || newLeft > 0)) {
      const mark = line[0]
      const body = line.slice(1)
      if (mark === '+') {
        hunk.lines.push({ kind: 'add', old: null, new: newNo++, text: body })
        file.added++
        newLeft--
      } else if (mark === '-') {
        hunk.lines.push({ kind: 'del', old: oldNo++, new: null, text: body })
        file.removed++
        oldLeft--
      } else if (mark !== '\\') {
        hunk.lines.push({ kind: 'ctx', old: oldNo++, new: newNo++, text: body })
        oldLeft--
        newLeft--
      }
      continue
    }
    if (line.startsWith('diff --git ')) {
      const at = line.lastIndexOf(' b/')
      file = { path: at < 0 ? line.slice(11) : unquote(line.slice(at + 3)), from: null, state: 'changed', binary: false, added: 0, removed: 0, hunks: [] }
      files.push(file)
      hunk = null
      continue
    }
    if (!file) continue
    const match = HUNK.exec(line)
    if (match) {
      oldNo = Number(match[1])
      newNo = Number(match[3])
      oldLeft = match[2] === undefined ? 1 : Number(match[2])
      newLeft = match[4] === undefined ? 1 : Number(match[4])
      hunk = { header: line, lines: [] }
      file.hunks.push(hunk)
    } else if (line.startsWith('new file mode')) file.state = 'added'
    else if (line.startsWith('deleted file mode')) file.state = 'deleted'
    else if (line.startsWith('rename from ')) {
      file.state = 'renamed'
      file.from = unquote(line.slice(12))
    } else if (line.startsWith('rename to ')) file.path = unquote(line.slice(10))
    else if (line.startsWith('+++ b/')) file.path = unquote(line.slice(6))
    else if (line.startsWith('Binary files ') || line === 'GIT binary patch') file.binary = true
  }
  return files
}

export const diffLineCount = (files: DiffFile[]) => files.reduce((n, f) => n + f.hunks.reduce((m, h) => m + h.lines.length, 0), 0)

/** A comment the owner left on one line of a diff; it goes to the agent with the next message. `scope` is the
 * diff it was made in (a run id, or '' for the whole change): the same line number is another line elsewhere. */
export type LineComment = { scope: string; repo: string; path: string; line: number; removed: boolean; code: string; text: string }

export const sameLine = (a: LineComment, b: Pick<LineComment, 'scope' | 'repo' | 'path' | 'line' | 'removed'>) =>
  a.scope === b.scope && a.repo === b.repo && a.path === b.path && a.line === b.line && a.removed === b.removed

type Storage = { getItem(key: string): string | null; setItem(key: string, value: string): void; removeItem(key: string): void }
const defaultStorage = (): Storage | undefined => (typeof localStorage === 'undefined' ? undefined : localStorage)
const commentsKey = (conversation: string) => `nova.runComments.${conversation}`

/** The comments left on a conversation (by its first run id) and not sent yet; broken storage gives none. */
export function loadComments(conversation: string, storage: Storage | undefined = defaultStorage()): LineComment[] {
  try {
    const saved = JSON.parse(storage?.getItem(commentsKey(conversation)) ?? '[]')
    return Array.isArray(saved)
      ? saved.filter((c) => c && typeof c.text === 'string' && typeof c.path === 'string' && typeof c.line === 'number')
      : []
  } catch {
    return []
  }
}

/** Keeps them across a reload; an empty list removes the key. */
export function saveComments(conversation: string, comments: LineComment[], storage: Storage | undefined = defaultStorage()): void {
  try {
    if (comments.length) storage?.setItem(commentsKey(conversation), JSON.stringify(comments))
    else storage?.removeItem(commentsKey(conversation))
  } catch {
    // blocked storage: the comments last until reload
  }
}

const CODE_MAX = 120

/** The message as the agent gets it: the owner's words, then each comment with its file, line and the line's text. */
export function withComments(text: string, comments: LineComment[]): string {
  if (!comments.length) return text
  const lines = comments.map((c) => {
    const code = c.code.trim()
    const quoted = code ? ` (\`${code.length > CODE_MAX ? `${code.slice(0, CODE_MAX)}…` : code}\`)` : ''
    return `- ${c.repo}/${c.path}, ${c.removed ? 'removed line' : 'line'} ${c.line}${quoted}: ${c.text.trim()}`
  })
  const block = `Comments on the changes:\n${lines.join('\n')}`
  return text.trim() ? `${text.trim()}\n\n${block}` : block
}
