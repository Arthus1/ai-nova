import { useCallback, useEffect, useRef, useState } from 'react'
import {
  HOLD_MS, homeApi, isOn, isUnavailable, serviceWord, tileState, withHolds,
  type Camera, type Device, type Direction, type Hold, type HomeAction, type HomeStatus,
} from '../lib/home'

const POLL_MS = 6000

// one stroke icon per tile kind
const GLYPH: Record<string, string> = {
  light: 'M9 18h6M10 21h4M12 3a6 6 0 0 0-3.5 10.9c.6.5 1 1.2 1 2.1h5c0-.9.4-1.6 1-2.1A6 6 0 0 0 12 3z',
  switch: 'M12 3v8M6.3 6.3a8 8 0 1 0 11.4 0',
  fan: 'M12 12a3 3 0 1 0 0-.01M12 9c0-4 1-6 3-6s2 3-3 6M15 12c4 0 6 1 6 3s-3 2-6-3M12 15c0 4-1 6-3 6s-2-3 3-6M9 12c-4 0-6-1-6-3s3-2 6 3',
  climate: 'M10 14.5V5a2 2 0 1 1 4 0v9.5a4 4 0 1 1-4 0zM12 9v8',
}

function Glyph({ d, size = 18 }: { d: string; size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7"
      strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={d} /></svg>
  )
}

function ConnectCard({ status, onConnected }: { status: HomeStatus; onConnected(): void }) {
  const [url, setUrl] = useState(status.url)
  const [token, setToken] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const submit = async (e: React.FormEvent) => {
    e.preventDefault()
    setBusy(true)
    setError(null)
    try {
      await homeApi.connect(url, token)
      onConnected()
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setBusy(false)
    }
  }
  return (
    <form className="home-connect" onSubmit={submit}>
      <h2>Connect Home Assistant</h2>
      {status.configured && status.error && <p className="answer-error">{status.error}</p>}
      <p className="run-note">
        In Home Assistant: Profile, Security, Long-lived access tokens, Create. The token stays in NOVA's core; the
        page and agents never see it.
      </p>
      <label>Address <input value={url} onChange={(e) => setUrl(e.target.value)} /></label>
      <label>Token <input type="password" value={token} onChange={(e) => setToken(e.target.value)} autoComplete="off" /></label>
      {error && <p className="answer-error" role="alert">{error}</p>}
      <div className="run-actions">
        <button type="submit" className="composer-send" disabled={busy || !token.trim()}>Connect</button>
      </div>
    </form>
  )
}

function DeviceTile({ device, busy, onToggle }: { device: Device; busy: boolean; onToggle(): void }) {
  const on = isOn(device)
  const off = isUnavailable(device)
  const { text, idle } = tileState(device)
  return (
    <button type="button" role="switch" aria-checked={on} className="home-tile" data-on={on} data-off={off} data-idle={idle}
      aria-busy={busy} disabled={busy || off} onClick={onToggle}
      title={idle ? `${device.entity_id}: switched on, but nothing behind it draws power` : device.entity_id}>
      <span className="home-tile-icon"><Glyph d={GLYPH[device.domain] ?? GLYPH.switch} /></span>
      <span className="home-tile-name">{device.name}</span>
      <span className="home-tile-state">{text}{device.area ? ` · ${device.area}` : ''}</span>
      {idle && <span className="home-tile-note">nothing draws power</span>}
    </button>
  )
}

/** Wait for the browser's ICE candidates so the offer carries them (no trickle back to HA). */
function iceGathered(pc: RTCPeerConnection, ms: number): Promise<void> {
  if (pc.iceGatheringState === 'complete') return Promise.resolve()
  return new Promise((resolve) => {
    const t = setTimeout(resolve, ms)
    pc.addEventListener('icegatheringstatechange', () => {
      if (pc.iceGatheringState === 'complete') {
        clearTimeout(t)
        resolve()
      }
    })
  })
}

const ARROWS: { dir: Direction; rotate: number }[] = [
  { dir: 'up', rotate: -90 }, { dir: 'right', rotate: 0 }, { dir: 'down', rotate: 90 }, { dir: 'left', rotate: 180 },
]
const PTZ_MAX_STEPS = 12 // in case the release is missed

/** Click an arrow to nudge one step, hold to keep stepping; one step at a time, so it cannot run away. */
function PtzPad({ entityId, onError }: { entityId: string; onError(message: string): void }) {
  const held = useRef(false)
  const running = useRef(false)
  const [active, setActive] = useState<Direction | null>(null)
  const start = async (dir: Direction) => {
    held.current = true
    if (running.current) return
    running.current = true
    setActive(dir)
    try {
      for (let i = 0; i < PTZ_MAX_STEPS && held.current; i++) {
        try {
          await homeApi.ptz(entityId, dir)
        } catch (e) {
          onError((e as Error).message)
          break
        }
      }
    } finally {
      running.current = false
      setActive(null)
    }
  }
  const stop = () => { held.current = false }
  return (
    <div className="home-ptz">
      {ARROWS.map(({ dir, rotate }) => (
        <button key={dir} type="button" aria-label={`Move ${dir}`} data-dir={dir} data-active={active === dir}
          onPointerDown={(e) => { e.preventDefault(); e.currentTarget.setPointerCapture(e.pointerId); void start(dir) }}
          onPointerUp={stop} onPointerCancel={stop} onLostPointerCapture={stop}
          onKeyDown={(e) => { if ((e.key === 'Enter' || e.key === ' ') && !e.repeat) void start(dir) }}
          onKeyUp={stop} onBlur={stop}>
          <span style={{ transform: `rotate(${rotate}deg)`, display: 'inline-flex' }}><Glyph d="M5 12h14M13 6l6 6-6 6" size={16} /></span>
        </button>
      ))}
      <span className="home-ptz-dot" aria-hidden="true" />
    </div>
  )
}

/** A still picture (every 10 s) with live video on demand over WebRTC. */
function CameraTile({ camera }: { camera: Camera }) {
  const [live, setLive] = useState(false)
  const [playing, setPlaying] = useState(false)
  const [message, setMessage] = useState<string | null>(null)
  const [snapOk, setSnapOk] = useState(true)
  const [frame, setFrame] = useState(0)
  const [hasAudio, setHasAudio] = useState(false)
  const [muted, setMuted] = useState(true)
  const [privacyHold, setPrivacyHold] = useState<boolean | null>(null) // Tuya confirms a few seconds late
  const [privacyBusy, setPrivacyBusy] = useState(false)
  const videoRef = useRef<HTMLVideoElement>(null)
  const screenRef = useRef<HTMLDivElement>(null)
  const privacy = privacyHold ?? camera.privacy

  useEffect(() => {
    if (live || privacy) return
    const id = setInterval(() => setFrame((f) => f + 1), 10000)
    return () => clearInterval(id)
  }, [live, privacy])

  useEffect(() => {
    const video = videoRef.current
    if (!live || !video) return
    let cancelled = false
    let session: string | null = null
    const pc = new RTCPeerConnection()
    const media = new MediaStream()
    video.srcObject = media
    pc.addTransceiver('video', { direction: 'recvonly' })
    pc.addTransceiver('audio', { direction: 'recvonly' })
    pc.ontrack = (e) => {
      media.addTrack(e.track)
      if (e.track.kind === 'audio') setHasAudio(true)
    }
    pc.onconnectionstatechange = () => {
      if (!cancelled && (pc.connectionState === 'failed' || pc.connectionState === 'closed')) {
        setMessage('Stream stopped')
        setLive(false)
      }
    }
    void (async () => {
      try {
        await pc.setLocalDescription(await pc.createOffer())
        await iceGathered(pc, 2000)
        const started = await homeApi.liveStart(camera.entity_id, pc.localDescription?.sdp ?? '')
        session = started.id
        if (cancelled) return
        await pc.setRemoteDescription({ type: 'answer', sdp: started.answer })
        for (const c of started.candidates ?? []) await pc.addIceCandidate(c).catch(() => {})
        void video.play().catch(() => {})
      } catch (err) {
        if (cancelled) return
        setMessage((err as Error).message || 'Could not start the stream')
        setLive(false)
      }
    })()
    return () => {
      cancelled = true
      pc.close()
      video.srcObject = null
      video.muted = true
      setPlaying(false)
      setHasAudio(false)
      setMuted(true)
      // the session id may only arrive after this; close it whenever it does
      const close = () => { if (session) void homeApi.liveStop(session) }
      close()
      setTimeout(close, 20000)
    }
  }, [live, camera.entity_id])

  const togglePrivacy = async () => {
    if (!camera.privacy_entity) return
    const next = !privacy
    setMessage(null)
    setPrivacyHold(next)
    setPrivacyBusy(true)
    if (next) setLive(false)
    try {
      await homeApi.act(camera.privacy_entity, next ? 'turn_on' : 'turn_off')
      setTimeout(() => setPrivacyHold(null), HOLD_MS)
      if (!next) for (const ms of [2500, 6000]) setTimeout(() => setFrame((f) => f + 1), ms) // it wakes up slowly
    } catch (e) {
      setPrivacyHold(null)
      setMessage((e as Error).message)
    } finally {
      setPrivacyBusy(false)
    }
  }

  const overlay = privacy ? 'Privacy mode on' : live && !playing ? 'Connecting…' : !live && !snapOk ? 'No picture' : null
  return (
    <figure className="home-camera">
      <div className="home-screen" ref={screenRef}>
        {!privacy && (
          <img src={homeApi.snapshotUrl(camera.entity_id, frame)} alt={`${camera.name}, still picture`}
            onLoad={() => setSnapOk(true)} onError={() => setSnapOk(false)} data-hidden={(live && playing) || !snapOk} />
        )}
        <video ref={videoRef} muted playsInline onPlaying={() => setPlaying(true)} data-hidden={!(live && playing)} />
        {overlay && <p className="home-overlay">{overlay}</p>}
        {live && playing && <span className="home-live">LIVE</span>}
        {live && playing && camera.ptz && <PtzPad entityId={camera.entity_id} onError={setMessage} />}
      </div>
      <figcaption>
        <span className="home-camera-name">{camera.name}<small>{message ?? camera.area ?? 'Camera'}</small></span>
        <span className="home-camera-buttons">
          {camera.privacy_entity && (
            <button type="button" role="switch" aria-checked={privacy} className="quiet" disabled={privacyBusy}
              onClick={() => void togglePrivacy()} title={privacy ? 'Turn privacy mode off' : 'Turn privacy mode on'}>
              {privacy ? 'Private' : 'Privacy'}
            </button>
          )}
          {live && playing && hasAudio && (
            <button type="button" className="quiet" aria-pressed={!muted} onClick={() => {
              const video = videoRef.current
              if (!video) return
              video.muted = !video.muted // set directly: React does not keep `muted` in sync
              setMuted(video.muted)
              if (!video.muted) void video.play().catch(() => {})
            }}>{muted ? 'Sound on' : 'Sound off'}</button>
          )}
          {live && playing && (
            <button type="button" className="quiet" onClick={() => void (document.fullscreenElement
              ? document.exitFullscreen() : screenRef.current?.requestFullscreen())?.catch(() => setMessage('Fullscreen not available'))}>
              Fullscreen
            </button>
          )}
          {!privacy && (
            <button type="button" className={live ? 'composer-stop' : 'composer-send'}
              onClick={() => { setMessage(null); setLive(!live) }}>{live ? 'Stop' : 'Live'}</button>
          )}
        </span>
      </figcaption>
    </figure>
  )
}

function Activity({ actions }: { actions: HomeAction[] }) {
  if (actions.length === 0) return <p className="rail-empty">Nothing has been switched through NOVA yet.</p>
  return (
    <ul className="home-activity">
      {actions.map((a) => (
        <li key={a.id} data-ok={a.ok === 1}>
          <time className="data">{a.created_at.replace('T', ' ').slice(0, 16)}</time>
          <span>{a.actor === 'ui' ? 'You' : 'An agent'} {a.ok ? serviceWord(a.service) : `tried ${serviceWord(a.service)}`}
            {' '}<span className="data">{a.entity_id}</span></span>
          <span className="run-note">{a.ok ? (a.message ?? '') : `refused: ${a.message ?? ''}`}</span>
        </li>
      ))}
    </ul>
  )
}

/** Home Assistant through NOVA: switches, cameras and what was done. */
export function HomeRoom() {
  const [status, setStatus] = useState<HomeStatus | null>(null)
  const [devices, setDevices] = useState<Device[] | null>(null)
  const [cameras, setCameras] = useState<Camera[]>([])
  const [actions, setActions] = useState<HomeAction[]>([])
  const [busy, setBusy] = useState<Set<string>>(new Set())
  const [error, setError] = useState<string | null>(null)
  const holds = useRef(new Map<string, Hold>())

  const loadTiles = useCallback(async () => {
    try {
      const tiles = await homeApi.tiles()
      setCameras(tiles.cameras)
      setDevices(withHolds(tiles.devices, holds.current, Date.now()))
    } catch {
      // the status line says why
    }
    homeApi.actions(20).then((a) => setActions(a.actions), () => {})
  }, [])

  const tick = useCallback(async () => {
    const s = await homeApi.status().catch(() => null)
    setStatus(s)
    if (s?.connected) await loadTiles()
  }, [loadTiles])

  useEffect(() => {
    void tick()
    const id = setInterval(() => void tick(), POLL_MS) // a fresh request each time: nothing to reconnect
    return () => clearInterval(id)
  }, [tick])

  const toggle = async (device: Device) => {
    const on = isOn(device)
    holds.current.set(device.entity_id, { on: !on, until: Date.now() + HOLD_MS })
    setBusy((b) => new Set(b).add(device.entity_id))
    setDevices((list) => list?.map((d) => (d.entity_id === device.entity_id ? { ...d, state: on ? 'off' : 'on' } : d)) ?? null)
    setError(null)
    try {
      await homeApi.act(device.entity_id, on ? 'turn_off' : 'turn_on')
      setTimeout(() => void loadTiles(), 1500) // the answer is usually still the old state: re-read
      setTimeout(() => void loadTiles(), 4000)
    } catch (e) {
      holds.current.delete(device.entity_id)
      setDevices((list) => list?.map((d) => (d.entity_id === device.entity_id ? device : d)) ?? null)
      setError((e as Error).message || `Could not switch ${device.name}`)
    } finally {
      setBusy((b) => {
        const next = new Set(b)
        next.delete(device.entity_id)
        return next
      })
    }
  }

  const onCount = devices?.filter(isOn).length ?? 0
  const offline = devices?.filter(isUnavailable).length ?? 0
  return (
    <div className="home">
      <header className="skills-head">
        <h2 className="home-title">{status?.location || 'Home'}</h2>
        {status?.connected && devices && (
          <p className="run-note">{onCount} of {devices.length} on{offline ? ` · ${offline} unavailable in Home Assistant` : ''}</p>
        )}
      </header>
      <div className="home-body">
        {!status && <p className="rail-empty" aria-busy="true">Asking Home Assistant…</p>}
        {status && !status.connected && <ConnectCard status={status} onConnected={() => void tick()} />}
        {error && <p className="answer-error" role="alert">{error}</p>}
        {status?.connected && (
          <>
            {cameras.length > 0 && (
              <section>
                <h3>Cameras</h3>
                <div className="home-cameras">{cameras.map((c) => <CameraTile key={c.entity_id} camera={c} />)}</div>
              </section>
            )}
            <section>
              <h3>Devices</h3>
              {devices && devices.length === 0
                ? <p className="rail-empty">No Tuya devices found in Home Assistant.</p>
                : (
                  <div className="home-tiles">
                    {devices?.map((d) => (
                      <DeviceTile key={d.entity_id} device={d} busy={busy.has(d.entity_id)} onToggle={() => void toggle(d)} />
                    ))}
                  </div>
                )}
            </section>
            <section>
              <h3>Activity</h3>
              <Activity actions={actions} />
            </section>
            <p className="run-note">
              Home Assistant {status.version} at <span className="data">{status.url}</span>.{' '}
              <button type="button" className="link-button" onClick={async () => {
                if (!window.confirm('Disconnect Home Assistant? NOVA forgets the token.')) return
                await homeApi.disconnect().catch((e: Error) => setError(e.message))
                void tick()
              }}>Disconnect</button>
            </p>
          </>
        )}
      </div>
    </div>
  )
}
