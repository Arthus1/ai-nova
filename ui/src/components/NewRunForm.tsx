import { useEffect, useMemo, useState } from 'react'
import { AttachButton, AttachList, useAttachments } from './Attachments'
import { SkillPicker } from './SkillPicker'
import type { PickSkill } from '../lib/skillpick'
import { projectsApi, type Project } from '../lib/projects'
import { backendOptions, modelsFor, runsApi, type NewRun, type RunnerInfo } from '../lib/runs'

type Props = {
  runner: RunnerInfo | null
  ollamaModels: string[]
  llamacppModels?: string[]
  onStarted(id: string): void
  onCancel(): void
  /** A prompt to start from (Backlog's Start a run). */
  initialPrompt?: string
  /** Start in this folder (a workspace's New chat). */
  initialWorkspace?: string
  /** Start in this project (a project workspace's New chat). */
  initialProjectId?: string
}

export function NewRunForm({ runner, ollamaModels, llamacppModels, onStarted, onCancel, initialPrompt = '', initialWorkspace = '', initialProjectId = '' }: Props) {
  const [prompt, setPrompt] = useState(initialPrompt)
  const [chosen, setChosen] = useState<string[]>([])
  const [skills, setSkills] = useState<PickSkill[]>([])
  const [backend, setBackend] = useState('auto')
  const [model, setModel] = useState('')
  const [mode, setMode] = useState<'agent' | 'ask'>('agent')
  const [workspace, setWorkspace] = useState(initialWorkspace)
  const [where, setWhere] = useState<'folder' | 'project'>(initialProjectId ? 'project' : 'folder')
  const [projectList, setProjectList] = useState<Project[]>([])
  const [projectId, setProjectId] = useState(initialProjectId)
  const [inPlace, setInPlace] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const files = useAttachments()
  const cancel = () => {
    files.discard()
    onCancel()
  }

  useEffect(() => {
    runsApi.runSkills().then(setSkills, () => setSkills([]))
    projectsApi.list().then((list) => {
      setProjectList(list)
      setProjectId((id) => id || list[0]?.id || '')
    }, () => setProjectList([]))
  }, [])

  const options = useMemo(() => backendOptions(runner, 'Automatic (opencode, Claude if it fails)'), [runner])
  const models = useMemo(() => (backend === 'auto' ? [] : modelsFor(runner, backend, ollamaModels, llamacppModels)), [backend, runner, ollamaModels, llamacppModels])

  const submit = async () => {
    if (!prompt.trim() && !chosen.length) return
    setBusy(true)
    setError(null)
    const body: NewRun = {
      prompt: prompt.trim() || (chosen.length > 1 ? 'Do what the skills describe.' : 'Do what the skill describes.'),
      skills: chosen,
      mode,
      backend: runner?.pin ?? backend,
      model: model || null,
      workspace: where === 'folder' ? workspace.trim() || null : null,
      project_id: where === 'project' ? projectId || null : null,
      in_place: where === 'project' && inPlace,
      attachments: files.ids,
    }
    try {
      onStarted((await runsApi.create(body)).id)
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  const down = runner && !runner.alive
  return (
    <form
      className="new-run"
      data-dropping={files.dropping || undefined}
      onSubmit={(event) => {
        event.preventDefault()
        submit()
      }}
      {...files.dropTarget}
    >
      <h2>New run</h2>
      {down && <p className="answer-error">NOVA's runner is not running. Start it with: uv run nova runner</p>}
      <label>
        <span>What should the agent do?</span>
        <textarea value={prompt} rows={4} maxLength={20000} onChange={(e) => setPrompt(e.target.value)} onPaste={files.onPaste} />
      </label>
      <div className="attach">
        <div className="attach-row">
          <AttachButton attach={files.attach} />
          <span className="attach-hint">Text, images or PDFs, up to 10 MB each. You can also drop them here or paste an image.</span>
        </div>
        <AttachList files={files.files} remove={files.remove} />
      </div>
      <div className="new-run-field">
        <span>Skills (optional, used in this order)</span>
        <SkillPicker skills={skills} chosen={chosen} onChange={setChosen} />
      </div>
      <div className="new-run-row">
        <label>
          <span>Backend</span>
          <select
            value={runner?.pin ?? backend}
            disabled={!!runner?.pin}
            onChange={(e) => {
              setBackend(e.target.value)
              setModel('')
            }}
          >
            {options.map((b) => (
              <option key={b.id} value={b.id}>
                {b.label}
              </option>
            ))}
          </select>
        </label>
        <label>
          <span>Model</span>
          <select value={model} disabled={!models.length} onChange={(e) => setModel(e.target.value)}>
            <option value="">{backend === 'auto' ? 'the defaults' : 'the default'}</option>
            {models.map((m) => (
              <option key={m} value={m}>{m}</option>
            ))}
          </select>
        </label>
      </div>
      <fieldset className="new-run-mode">
        <legend>Mode</legend>
        <label>
          <input type="radio" checked={mode === 'agent'} onChange={() => setMode('agent')} /> Do the work
        </label>
        <label>
          <input type="radio" checked={mode === 'ask'} onChange={() => setMode('ask')} /> Only plan, change nothing
        </label>
      </fieldset>
      <fieldset className="new-run-mode">
        <legend>Where</legend>
        <label>
          <input type="radio" checked={where === 'folder'} onChange={() => setWhere('folder')} /> A folder
        </label>
        <label>
          <input type="radio" checked={where === 'project'} onChange={() => setWhere('project')} /> A project
        </label>
      </fieldset>
      <p className="run-note">
        {where === 'folder'
          ? `The agent works straight in this folder${mode === 'ask' ? ' and, as it only plans, changes nothing' : ': what it changes is changed at once'}. Good for one repo, notes or questions. Leave it empty for your usual runs folder.`
          : mode === 'ask'
            ? 'The agent reads every repo of the project in your own checkouts and, as it only plans, changes nothing. Good for work that touches several repos.'
            : inPlace
              ? 'The agent works straight in your checkouts of every repo in the project: no branches, nothing to merge or discard afterwards.'
              : 'The agent works on its own branch of every repo in the project. Your checkouts stay as they are until you merge the change, or you discard it. Good for work that touches several repos.'}
      </p>
      {where === 'folder' ? (
        <label>
          <span>Folder (optional)</span>
          <input value={workspace} placeholder="~/projects" onChange={(e) => setWorkspace(e.target.value)} />
        </label>
      ) : projectList.length === 0 ? (
        <p className="run-note">No projects yet. Add one in the Projects tab.</p>
      ) : (
        <>
          <label>
            <span>Project</span>
            <select value={projectId} onChange={(e) => setProjectId(e.target.value)}>
              {projectList.map((p) => (
                <option key={p.id} value={p.id}>{p.name} ({p.repos.map((r) => r.name).join(', ')})</option>
              ))}
            </select>
          </label>
          <label className="new-run-check">
            <input type="checkbox" checked={inPlace || mode === 'ask'} disabled={mode === 'ask'} onChange={(e) => setInPlace(e.target.checked)} />
            <span>Work in place: no branches, changes go straight into your checkouts{mode === 'ask' ? ' (always, when only planning)' : ''}</span>
          </label>
        </>
      )}
      {error && <p className="answer-error">{error}</p>}
      <div className="run-actions">
        <button type="submit" className="composer-send" disabled={busy || files.uploading || (!prompt.trim() && !chosen.length) || (where === 'project' && !projectId)}>
          {files.uploading ? 'Uploading…' : 'Start run'}
        </button>
        <button type="button" className="quiet" onClick={cancel}>Cancel</button>
      </div>
    </form>
  )
}
