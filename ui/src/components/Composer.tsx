import { forwardRef, useEffect, useRef, useState } from 'react'
import { voiceApi } from '../lib/voice'
import type { Scope } from '../lib/scope'

type Props = {
  busy: boolean
  examples: string[]
  runnerAlive: boolean | null
  onSend(text: string, mode?: 'ask' | 'run'): void
  onStop(): void
  onFocus(): void
  /** What this visit searches. Changing it does not write the configuration file. */
  scope: Scope
  /** The value in nova.toml. A new visit starts here. */
  savedScope: Scope
  vaultNotes: number
  excluded: string[]
  warning: string | null
  onScope(scope: Scope): void
  /** Write the current choice into nova.toml so the next visit starts there. */
  onSaveScope(): void
  scopeError: string | null
  voiceReady: boolean
  /** A question that was spoken: App sends it and speaks the answer back. */
  onVoiceQuestion(text: string): void
  /** Set while NOVA reads an answer aloud. */
  speaking: boolean
  onStopSpeaking(): void
  speakError: string | null
}

const MAX_RECORDING_S = 60

export const Composer = forwardRef<HTMLInputElement, Props>(function Composer(
  { busy, examples, runnerAlive, onSend, onStop, onFocus, scope, savedScope, vaultNotes, excluded, warning, onScope, onSaveScope, scopeError, voiceReady, onVoiceQuestion, speaking, onStopSpeaking, speakError },
  ref,
) {
  const [text, setText] = useState('')
  const [mic, setMic] = useState<'idle' | 'recording' | 'hearing'>('idle')
  const [seconds, setSeconds] = useState(0)
  const [micNote, setMicNote] = useState<string | null>(null)
  const recorder = useRef<MediaRecorder | null>(null)
  const tracks = useRef<MediaStream | null>(null)

  useEffect(
    () => () => {
      // leaving the page while recording: let go of the microphone
      const rec = recorder.current
      if (rec) {
        rec.onstop = null
        rec.onerror = null
        if (rec.state !== 'inactive') rec.stop()
      }
      tracks.current?.getTracks().forEach((t) => t.stop())
    },
    [],
  )

  useEffect(() => {
    if (mic !== 'recording') return
    const timer = window.setInterval(() => setSeconds((s) => s + 1), 1000)
    return () => window.clearInterval(timer)
  }, [mic])
  useEffect(() => {
    if (mic === 'recording' && seconds >= MAX_RECORDING_S) recorder.current?.stop()
  }, [mic, seconds])
  useEffect(() => {
    if (!micNote) return
    const timer = window.setTimeout(() => setMicNote(null), 3000)
    return () => window.clearTimeout(timer)
  }, [micNote])

  const talk = async () => {
    if (mic === 'recording') {
      recorder.current?.stop()
      return
    }
    if (mic !== 'idle' || busy) return
    setMicNote(null)
    let stream: MediaStream
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true })
    } catch (error) {
      const name = (error as DOMException).name
      setMicNote(name === 'NotFoundError' || name === 'OverconstrainedError' ? 'No microphone found' : 'Microphone blocked by the browser')
      return
    }
    tracks.current = stream
    const release = () => stream.getTracks().forEach((t) => t.stop())
    const preferred = 'audio/webm;codecs=opus'
    let rec: MediaRecorder
    try {
      rec = new MediaRecorder(stream, MediaRecorder.isTypeSupported(preferred) ? { mimeType: preferred } : undefined)
    } catch {
      release()
      setMicNote('Could not start recording')
      return
    }
    const parts: Blob[] = []
    rec.ondataavailable = (e) => e.data.size && parts.push(e.data)
    rec.onerror = () => {
      rec.onstop = null
      release()
      setMic('idle')
      setMicNote('Recording failed')
    }
    rec.onstop = async () => {
      release()
      setMic('hearing')
      try {
        const heard = await voiceApi.hear(new Blob(parts, { type: rec.mimeType }))
        if (heard.text.trim()) onVoiceQuestion(heard.text.trim())
        else setMicNote("Didn't catch that")
      } catch (error) {
        setMicNote((error as Error).message)
      } finally {
        setMic('idle')
      }
    }
    recorder.current = rec
    setSeconds(0)
    try {
      rec.start()
    } catch {
      release()
      setMicNote('Could not start recording')
      return
    }
    setMic('recording')
  }

  const submit = (mode: 'ask' | 'run' = 'ask') => {
    const trimmed = text.trim()
    if (!trimmed || busy) return
    onSend(trimmed, mode)
    setText('')
  }

  return (
    <div className="composer">
      <form
        onSubmit={(event) => {
          event.preventDefault()
          submit()
        }}
      >
        <label className="visually-hidden" htmlFor="ask">
          Ask NOVA
        </label>
        <input
          id="ask"
          ref={ref}
          value={text}
          maxLength={4000}
          autoComplete="off"
          placeholder={scope === 'vault' ? 'Ask about anything in your vault' : 'Ask NOVA, or press / to focus'}
          onChange={(event) => setText(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) {
              event.preventDefault()
              submit('run')
            }
          }}
          onFocus={onFocus}
        />
        {busy ? (
          <button type="button" className="composer-stop" onClick={onStop}>
            Stop
          </button>
        ) : (
          <>
            {voiceReady && (
              <button
                type="button"
                className="composer-run composer-mic"
                data-recording={mic === 'recording'}
                disabled={mic === 'hearing'}
                aria-label={mic === 'recording' ? `Stop ${seconds} s and send` : mic === 'hearing' ? undefined : 'Talk to NOVA'}
                onClick={talk}
              >
                {mic === 'recording' ? (
                  <>
                    <span className="mic-dot" aria-hidden="true" /> Stop {seconds} s
                  </>
                ) : mic === 'hearing' ? (
                  'Hearing…'
                ) : (
                  'Mic'
                )}
              </button>
            )}
            <button type="submit" className="composer-send" disabled={!text.trim()}>
              Ask
            </button>
            <button
              type="button"
              className="composer-run"
              disabled={!text.trim() || runnerAlive === false}
              title={runnerAlive === false ? 'The runner is not running. Start it with: uv run nova runner' : 'Start an agent run with this text (Ctrl+Enter)'}
              onClick={() => submit('run')}
            >
              Run
            </button>
          </>
        )}
      </form>
      <p className="composer-voice" role="status">
        {(micNote || speakError || speaking) && (
          <>
          {speaking && !micNote && (
            <>
              Speaking…{' '}
              <button type="button" className="quiet" onClick={onStopSpeaking}>
                Stop
              </button>
            </>
          )}
          {(micNote || speakError) && <span className="composer-warning">{micNote ?? speakError}</span>}
          </>
        )}
      </p>
      <div className="composer-scope">
        <div role="radiogroup" aria-label="What NOVA searches">
          <button type="button" role="radio" aria-checked={scope === 'brain'} onClick={() => onScope('brain')}>
            AI Brain
          </button>
          <button
            type="button"
            role="radio"
            aria-checked={scope === 'vault'}
            title={
              vaultNotes > 0
                ? `AI Brain plus ${vaultNotes} more notes${excluded.length ? `; never read: ${excluded.join(', ')}` : ''}`
                : 'Folders outside AI Brain are not indexed yet. Save as default indexes them.'
            }
            onClick={() => onScope('vault')}
          >
            Whole vault
          </button>
        </div>
        {scope !== savedScope && (
          <button type="button" className="quiet" onClick={onSaveScope}>
            Save as default
          </button>
        )}
        {(warning || scopeError) && <p className="composer-warning">{scopeError ?? warning}</p>}
      </div>
      {examples.length > 0 && (
        <p className="composer-examples">
          <span>Try</span>
          {examples.map((example) => (
            <button key={example} type="button" onClick={() => setText(example)}>
              {example}
            </button>
          ))}
        </p>
      )}
    </div>
  )
})
