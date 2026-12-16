import { useEffect, useRef, useState, type ClipboardEvent, type DragEvent } from 'react'
import { attachProblem, fileSize, runsApi, type Attachment } from '../lib/runs'

/** A file on its way to the core, there, or refused. */
type Picked = { key: string; name: string; size: number; preview: string | null } & (
  | { state: 'uploading' }
  | { state: 'ready'; upload: Attachment }
  | { state: 'failed'; error: string }
)
let nextKey = 0

/** The files of one message (a new run, a reply or a resume): picked, dropped or pasted, uploaded at once. */
export function useAttachments() {
  const [files, setFiles] = useState<Picked[]>([])
  const [dropping, setDropping] = useState(false)
  const previews = useRef<string[]>([])

  useEffect(() => () => previews.current.forEach((url) => URL.revokeObjectURL(url)), [])

  const attach = (list: FileList | File[]) => {
    let count = files.filter((f) => f.state !== 'failed').length
    for (const file of Array.from(list)) {
      const key = `f${nextKey++}`
      const problem = attachProblem(file, count)
      const preview = !problem && file.type.startsWith('image/') ? URL.createObjectURL(file) : null
      if (preview) previews.current.push(preview)
      const base = { key, name: file.name || 'pasted image', size: file.size, preview }
      if (problem) {
        setFiles((now) => [...now, { ...base, state: 'failed', error: problem }])
        continue
      }
      count += 1
      setFiles((now) => [...now, { ...base, state: 'uploading' }])
      runsApi.upload(file).then(
        (upload) => setFiles((now) => now.map((f) => (f.key === key ? { ...base, state: 'ready', upload } : f))),
        (e: Error) => setFiles((now) => now.map((f) => (f.key === key ? { ...base, state: 'failed', error: e.message } : f))),
      )
    }
  }
  const remove = (key: string) => {
    const gone = files.find((f) => f.key === key)
    if (gone?.state === 'ready') void runsApi.removeUpload(gone.upload.id)
    setFiles((now) => now.filter((f) => f.key !== key))
  }

  return {
    files,
    attach,
    remove,
    /** Empty the list; the uploads stay (a run has them, or the runner sweeps them a day later). */
    clear: () => setFiles([]),
    /** Delete the uploads: the message is not going to be sent. */
    discard: () => {
      for (const f of files) if (f.state === 'ready') void runsApi.removeUpload(f.upload.id)
    },
    ids: files.flatMap((f) => (f.state === 'ready' ? [f.upload.id] : [])),
    uploading: files.some((f) => f.state === 'uploading'),
    dropping,
    onPaste: (event: ClipboardEvent) => {
      if (!event.clipboardData.files.length) return
      event.preventDefault()
      attach(event.clipboardData.files)
    },
    dropTarget: {
      onDragOver: (event: DragEvent) => {
        if (!event.dataTransfer.types.includes('Files')) return
        event.preventDefault()
        setDropping(true)
      },
      onDragLeave: (event: DragEvent) => {
        if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setDropping(false)
      },
      onDrop: (event: DragEvent) => {
        if (!event.dataTransfer.files.length) return
        event.preventDefault()
        setDropping(false)
        attach(event.dataTransfer.files)
      },
    },
  }
}
type Attachments = ReturnType<typeof useAttachments>

export function AttachButton({ attach }: Pick<Attachments, 'attach'>) {
  const picker = useRef<HTMLInputElement>(null)
  return (
    <>
      <button type="button" className="quiet" onClick={() => picker.current?.click()}>Attach files</button>
      <input ref={picker} type="file" multiple hidden onChange={(e) => {
        if (e.target.files) attach(e.target.files)
        e.target.value = ''
      }} />
    </>
  )
}

export function AttachList({ files, remove }: Pick<Attachments, 'files' | 'remove'>) {
  if (!files.length) return null
  return (
    <ul className="attach-list" aria-label="Attached files">
      {files.map((f) => (
        <li key={f.key} className="attach-chip" data-state={f.state}>
          {f.preview ? <img src={f.preview} alt="" /> : (
            <span className="attach-kind" aria-hidden="true">
              {f.state === 'ready' ? (f.upload.kind === 'pdf' ? 'PDF' : f.upload.kind === 'text' ? 'TXT' : 'IMG') : f.state === 'failed' ? '!' : '…'}
            </span>
          )}
          <span className="attach-name">{f.name}</span>
          <span className="attach-meta">
            {f.state === 'uploading' && 'uploading…'}
            {f.state === 'ready' && [fileSize(f.size), f.upload.pages ? `${f.upload.pages} ${f.upload.pages === 1 ? 'page' : 'pages'}` : '']
              .filter(Boolean).join(', ')}
            {f.state === 'failed' && f.error}
          </span>
          <button type="button" className="attach-remove" aria-label={`Remove ${f.name}`} onClick={() => remove(f.key)}>×</button>
        </li>
      ))}
    </ul>
  )
}
