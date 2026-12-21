import { useEffect, useState } from 'react'
import { sessionApi, type Me } from '../lib/session'
import { voiceApi, voiceLabel, voiceLine, type VoiceChoices, type VoiceLang, type VoiceStatus } from '../lib/voice'
import { THEMES, type Menu, type Theme } from '../lib/themes'

type Props = {
  theme: string
  menu: Menu
  runContext: boolean
  runReview: boolean
  runTabs: boolean
  onTheme(id: string): void
  onMenu(menu: Menu): void
  onRunContext(on: boolean): void
  onRunReview(on: boolean): void
  onRunTabs(on: boolean): void
}

/** A small picture of the theme: its background, a panel, text, the accent and a few graph colours. */
function Preview({ theme }: { theme: Theme }) {
  const t = theme.tokens
  return (
    <svg className="theme-preview" viewBox="0 0 160 84" aria-hidden="true">
      <rect width="160" height="84" fill={t.void} />
      <rect width="34" height="84" fill={t.dusk} />
      <rect x="6" y="10" width="22" height="4" rx="2" fill={t.gold} />
      <rect x="6" y="22" width="18" height="3" rx="1.5" fill={t.starlight} />
      <rect x="6" y="30" width="14" height="3" rx="1.5" fill={t.haze} />
      <rect x="6" y="38" width="16" height="3" rx="1.5" fill={t.haze} />
      {theme.graph.notes.slice(0, 5).map((c, i) => (
        <circle key={c + i} cx={62 + i * 18} cy={30 + (i % 2) * 16} r={6 - (i % 3)} fill={c} />
      ))}
      <circle cx={142} cy={26} r="4" fill={t.gold} />
      <rect x="44" y="60" width="104" height="14" rx="4" fill={t.dusk} stroke={t['rim-strong']} />
      <rect x="128" y="62" width="18" height="10" rx="3" fill={t.gold} />
      <rect x="50" y="65" width="40" height="3" rx="1.5" fill={t.starlight} />
    </svg>
  )
}

function ThemeGroup({ title, family, current, onTheme }: { title: string; family: Theme['family']; current: string; onTheme(id: string): void }) {
  return (
    <section className="settings-group">
      <h2>{title}</h2>
      <div className="theme-grid" role="radiogroup" aria-label={title}>
        {THEMES.filter((t) => t.family === family).map((theme) => (
          <button
            key={theme.id}
            type="button"
            role="radio"
            aria-checked={theme.id === current}
            className="theme-card"
            onClick={() => onTheme(theme.id)}
          >
            <Preview theme={theme} />
            <span className="theme-name">
              {theme.name}
              {theme.scheme === 'light' && <span className="theme-tag">light</span>}
            </span>
            <span className="theme-hint">{theme.hint}</span>
          </button>
        ))}
      </div>
    </section>
  )
}

export function SettingsRoom({ theme, menu, runContext, runReview, runTabs, onTheme, onMenu, onRunContext, onRunReview, onRunTabs }: Props) {
  return (
    <div className="settings">
      <header>
        <h1>Settings</h1>
        <p>Saved in this browser. A theme changes every colour, the 3D brain included.</p>
      </header>

      <ThemeGroup title="Inspired by science fiction" family="inspired" current={theme} onTheme={onTheme} />
      <ThemeGroup title="Free choice" family="free" current={theme} onTheme={onTheme} />

      <section className="settings-group">
        <h2>Menu</h2>
        <div className="settings-choice" role="radiogroup" aria-label="Menu">
          {(
            [
              ['wide', 'Full menu', 'Page names, recent conversations and status'],
              ['icons', 'Icons only', 'More room for the brain and the runs'],
            ] as const
          ).map(([id, label, hint]) => (
            <button key={id} type="button" role="radio" aria-checked={menu === id} onClick={() => onMenu(id)}>
              <b>{label}</b>
              <span>{hint}</span>
            </button>
          ))}
        </div>
      </section>

      <section className="settings-group">
        <h2>Runs</h2>
        <button type="button" role="switch" aria-checked={runContext} className="quiet" onClick={() => onRunContext(!runContext)}>
          Context panel {runContext ? 'on' : 'off'}
        </button>
        <p>Beside a run it shows how full the agent’s context is, the tokens and cost, and what filled it.</p>
        <button type="button" role="switch" aria-checked={runReview} className="quiet" onClick={() => onRunReview(!runReview)}>
          Diff review {runReview ? 'on' : 'off'}
        </button>
        <p>In a project run the changes are shown file by file with line numbers, each message shows what it alone changed, and a click on a line number leaves a comment that goes to the agent with your next message.</p>
        <button type="button" role="switch" aria-checked={runTabs} className="quiet" onClick={() => onRunTabs(!runTabs)}>
          Conversation tabs {runTabs ? 'on' : 'off'}
        </button>
        <p>The conversations you opened stay as tabs above the thread, and a dot marks a conversation that finished since you last looked. In the list on the left you can pin a conversation to the top of its workspace or hide it in a folded group.</p>
      </section>

      <VoiceGroup />

      <ThisDevice />
    </div>
  )
}

/** Signed in over the LAN: say so, and offer to sign out (a page on this machine needs no login). */
function ThisDevice() {
  const [me, setMe] = useState<Me | null>(null)
  useEffect(() => {
    sessionApi.me().then(setMe, () => setMe(null))
  }, [])
  if (!me?.remote) return null
  return (
    <section className="settings-group">
      <h2>This device</h2>
      <p>You are signed in to NOVA over the home network.</p>
      <div className="run-actions">
        <button type="button" className="quiet" onClick={async () => { await sessionApi.signOut(); location.assign('/login') }}>
          Sign out
        </button>
      </div>
    </section>
  )
}

/** Voice is off by default. One switch: on starts the speech worker and listens to this machine's
 * microphone for "hey NOVA"; the composer's mic button works too. Off: nothing runs, nothing is recorded. */
export function VoiceGroup() {
  const [status, setStatus] = useState<VoiceStatus | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [pending, setPending] = useState(false)
  const announce = () => window.dispatchEvent(new CustomEvent('nova-voice'))

  useEffect(() => {
    voiceApi.status().then(setStatus, (e: Error) => setError(e.message))
  }, [])
  // read again while it starts, and while listening is in error (it tries again by itself)
  const settled = !status?.enabled || status.state === 'error' || status.listening?.state === 'listening'
  useEffect(() => {
    if (settled) return
    const timer = window.setInterval(() => voiceApi.status().then((s) => { setStatus(s); announce() }, () => {}), 3000)
    return () => window.clearInterval(timer)
  }, [settled])

  const toggle = async () => {
    const enabled = !status?.enabled
    setPending(true)
    setError(null)
    if (enabled) setStatus((s) => (s ? { ...s, enabled, state: 'starting' } : s))
    try {
      setStatus(await voiceApi.set(enabled))
    } catch (e) {
      setError((e as Error).message)
      voiceApi.status().then(setStatus, () => {})
    } finally {
      setPending(false)
      announce()
    }
  }

  const on = !!status?.enabled
  const line = voiceLine(status)
  return (
    <section className="settings-group">
      <h2>Voice</h2>
      <button type="button" role="switch" aria-checked={on} className="quiet" disabled={!status || pending} onClick={toggle}>
        Voice {on ? 'on' : 'off'}
      </button>
      <p>
        On, this machine’s microphone is recorded all the time and listened to for “hey NOVA”: anything that does
        not start with “hey NOVA” is discarded at once. Answers come from its speakers, “stop” ends one, and the mic
        button on this page works too. A chime plays when listening starts. Uses about 1.1 GB of memory while on;
        off, nothing runs and nothing is recorded. The first switch-on downloads the speech models (about 0.6 GB).
      </p>
      {line && <p role="status" className={line.error ? 'answer-error' : undefined}>{line.text}</p>}
      {error && <p className="answer-error">{error}</p>}
      <VoicePicker ready={status?.state === 'ready'} onStatus={(s) => { setStatus(s); announce() }} />
    </section>
  )
}

const LANGS: { lang: VoiceLang; label: string }[] = [
  { lang: 'en', label: 'Voice' },
]

/** Which voice NOVA speaks with; a sample plays the current choice (only while voice is on). */
function VoicePicker({ ready, onStatus }: { ready: boolean; onStatus(s: VoiceStatus): void }) {
  const [choices, setChoices] = useState<VoiceChoices | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [note, setNote] = useState('')

  useEffect(() => {
    voiceApi.voices().then(setChoices, () => setChoices(null))
  }, [])
  if (!choices) return null

  const choose = async (lang: VoiceLang, id: string) => {
    setBusy(lang)
    setNote(ready ? 'Switching… (a new voice downloads once, about 60 MB)' : '')
    try {
      const done = await voiceApi.choose({ [lang]: id })
      setChoices({ ...choices, chosen: done.chosen })
      onStatus(done.status)
      setNote(ready ? 'Voice changed.' : 'Saved. It is used when voice is on.')
    } catch (e) {
      setNote((e as Error).message)
    } finally {
      setBusy(null)
    }
  }

  const sample = async (lang: VoiceLang) => {
    setBusy(`sample-${lang}`)
    setNote('')
    try {
      const url = URL.createObjectURL(await voiceApi.speak(choices.samples[lang]))
      const audio = new Audio(url)
      audio.onended = () => URL.revokeObjectURL(url)
      await audio.play()
    } catch (e) {
      setNote((e as Error).message)
    } finally {
      setBusy(null)
    }
  }

  return (
    <div className="voice-picker">
      {LANGS.map(({ lang, label }) => (
        <div key={lang} className="voice-pick">
          <label htmlFor={`voice-${lang}`}>{label}</label>
          <select id={`voice-${lang}`} value={choices.chosen[lang]} disabled={busy !== null}
            onChange={(e) => choose(lang, e.target.value)}>
            {choices.catalog[lang].map((v) => <option key={v.id} value={v.id}>{voiceLabel(v)}</option>)}
          </select>
          <button type="button" className="quiet" disabled={!ready || busy !== null}
            title={ready ? undefined : 'Switch voice on to hear a sample'} onClick={() => sample(lang)}>
            {busy === `sample-${lang}` ? 'Playing…' : 'Play a sample'}
          </button>
        </div>
      ))}
      <p className="voice-note" role="status">{note}</p>
    </div>
  )
}
