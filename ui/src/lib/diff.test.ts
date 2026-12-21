import { describe, expect, it } from 'vitest'
import { diffLineCount, loadComments, parseDiff, saveComments, withComments, type LineComment } from './diff'

const DIFF = `diff --git a/src/a.py b/src/a.py
index 1111111..2222222 100644
--- a/src/a.py
+++ b/src/a.py
@@ -3,3 +3,4 @@ def f():
 keep
--- old sql comment
+++ new line
+added
 tail
\\ No newline at end of file
@@ -20 +21 @@
-x
+y
diff --git a/new.txt b/new.txt
new file mode 100644
index 0000000..3333333
--- /dev/null
+++ b/new.txt
@@ -0,0 +1,2 @@
+one
+two
diff --git a/old name.md b/docs/name.md
similarity index 100%
rename from old name.md
rename to docs/name.md
diff --git a/pic.png b/pic.png
index 4444444..5555555 100644
Binary files a/pic.png and b/pic.png differ
diff --git a/gone.txt b/gone.txt
deleted file mode 100644
index 6666666..0000000
--- a/gone.txt
+++ /dev/null
@@ -1 +0,0 @@
-bye
`

describe('parseDiff', () => {
  const files = parseDiff(DIFF)

  it('finds every file with its state and counts', () => {
    expect(files.map((f) => [f.path, f.state, f.added, f.removed, f.binary])).toEqual([
      ['src/a.py', 'changed', 3, 2, false],
      ['new.txt', 'added', 2, 0, false],
      ['docs/name.md', 'renamed', 0, 0, false],
      ['pic.png', 'changed', 0, 0, true],
      ['gone.txt', 'deleted', 0, 1, false],
    ])
    expect(files[2].from).toBe('old name.md')
    expect(diffLineCount(files)).toBe(10)
  })

  it('numbers the lines, and reads "--- x" inside a hunk as a removed line', () => {
    const [first, second] = files[0].hunks
    expect(first.lines).toEqual([
      { kind: 'ctx', old: 3, new: 3, text: 'keep' },
      { kind: 'del', old: 4, new: null, text: '-- old sql comment' },
      { kind: 'add', old: null, new: 4, text: '++ new line' },
      { kind: 'add', old: null, new: 5, text: 'added' },
      { kind: 'ctx', old: 5, new: 6, text: 'tail' },
    ])
    expect(second.lines).toEqual([
      { kind: 'del', old: 20, new: null, text: 'x' },
      { kind: 'add', old: null, new: 21, text: 'y' },
    ])
  })

  it('drops the tab git puts after a path with a space', () => {
    const [file] = parseDiff('diff --git a/my file.txt b/my file.txt\n--- a/my file.txt\t\n+++ b/my file.txt\t\n@@ -1 +1 @@\n-a\n+b\n')
    expect(file.path).toBe('my file.txt')
  })

  it('returns nothing for no diff, and survives one cut mid-line', () => {
    expect(parseDiff('')).toEqual([])
    expect(parseDiff(DIFF.slice(0, 150))[0].path).toBe('src/a.py')
  })
})

describe('withComments', () => {
  const c = (over: Partial<LineComment> = {}): LineComment =>
    ({ scope: '', repo: 'nova', path: 'src/a.py', line: 5, removed: false, code: '    added', text: ' rename this ', ...over })

  it('leaves a message without comments alone', () => {
    expect(withComments('hello', [])).toBe('hello')
  })

  it('adds each comment with its file, line and the line itself', () => {
    expect(withComments('Please fix.', [c(), c({ line: 4, removed: true, code: '', text: 'why gone?' })])).toBe(
      'Please fix.\n\nComments on the changes:\n- nova/src/a.py, line 5 (`added`): rename this\n- nova/src/a.py, removed line 4: why gone?',
    )
  })

  it('stands alone without words, and shortens a long line', () => {
    const sent = withComments('  ', [c({ code: 'x'.repeat(300) })])
    expect(sent.startsWith('Comments on the changes:\n- nova/src/a.py, line 5 (`xxx')).toBe(true)
    expect(sent).toContain('…`): rename this')
    expect(sent.length).toBeLessThan(220)
  })
})

describe('kept comments', () => {
  const store = (initial: Record<string, string> = {}) => {
    const data = new Map(Object.entries(initial))
    return {
      getItem: (k: string) => data.get(k) ?? null,
      setItem: (k: string, v: string) => void data.set(k, v),
      removeItem: (k: string) => void data.delete(k),
      data,
    }
  }
  const note: LineComment = { scope: '', repo: 'cli', path: 'a.py', line: 3, removed: false, code: 'x', text: 'why?' }
  it('come back as saved, per conversation', () => {
    const s = store()
    saveComments('r-1', [note], s)
    expect(loadComments('r-1', s)).toEqual([note])
    expect(loadComments('r-2', s)).toEqual([])
  })
  it('remove the key when none are left', () => {
    const s = store()
    saveComments('r-1', [note], s)
    saveComments('r-1', [], s)
    expect(s.data.size).toBe(0)
  })
  it('ignore broken JSON, wrong shapes and a storage that throws', () => {
    expect(loadComments('r-1', store({ 'nova.runComments.r-1': '{oops' }))).toEqual([])
    expect(loadComments('r-1', store({ 'nova.runComments.r-1': '{"a":1}' }))).toEqual([])
    expect(loadComments('r-1', store({ 'nova.runComments.r-1': '[1, null, {"text":"t","path":"p","line":1}]' }))).toHaveLength(1)
    const broken = { getItem: () => { throw new Error('blocked') }, setItem: () => { throw new Error('blocked') }, removeItem: () => { throw new Error('blocked') } }
    expect(loadComments('r-1', broken)).toEqual([])
    expect(() => saveComments('r-1', [note], broken)).not.toThrow()
    expect(() => saveComments('r-1', [], broken)).not.toThrow()
  })
})
