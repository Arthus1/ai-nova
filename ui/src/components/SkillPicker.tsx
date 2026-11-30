import { useId, useState } from 'react'
import { rankSkills, type PickSkill } from '../lib/skillpick'

export const MAX_SKILLS = 5

type Props = {
  skills: PickSkill[]
  chosen: string[]
  onChange(chosen: string[]): void
}

/** Pick skills for a run: type to find one (name and what it does), Enter to add; several allowed. */
export function SkillPicker({ skills, chosen, onChange }: Props) {
  const [text, setText] = useState('')
  const [open, setOpen] = useState(false)
  const [active, setActive] = useState(0)
  const listId = useId()
  const matches = rankSkills(text, skills, chosen)
  const full = chosen.length >= MAX_SKILLS
  const byId = new Map(skills.map((s) => [s.id, s]))
  const shown = open && !full

  const pick = (id: string) => {
    onChange([...chosen, id])
    setText('')
    setActive(0)
  }

  return (
    <div className="skill-picker">
      {chosen.length > 0 && (
        <ul className="skill-chips" aria-label="Skills for this run">
          {chosen.map((id, i) => (
            <li key={id} title={byId.get(id)?.summary}>
              {chosen.length > 1 && <span className="skill-chip-order">{i + 1}</span>}
              {byId.get(id)?.name ?? id}
              <button type="button" aria-label={`Remove ${id}`} onClick={() => onChange(chosen.filter((c) => c !== id))}>×</button>
            </li>
          ))}
        </ul>
      )}
      <input
        role="combobox"
        aria-label="Find a skill"
        aria-expanded={shown && matches.length > 0}
        aria-controls={listId}
        aria-autocomplete="list"
        aria-activedescendant={shown && matches[active] ? `${listId}-${active}` : undefined}
        value={text}
        disabled={full}
        placeholder={full ? `Up to ${MAX_SKILLS} skills per run` : chosen.length ? 'Add another skill' : 'Type to find a skill'}
        autoComplete="off"
        onChange={(e) => { setText(e.target.value); setActive(0); setOpen(true) }}
        onFocus={() => setOpen(true)}
        onBlur={() => setOpen(false)}
        onKeyDown={(e) => {
          if (e.key === 'ArrowDown') { e.preventDefault(); setOpen(true); setActive((a) => Math.min(a + 1, matches.length - 1)) }
          else if (e.key === 'ArrowUp') { e.preventDefault(); setActive((a) => Math.max(a - 1, 0)) }
          else if ((e.key === 'Enter' || (e.key === 'Tab' && text)) && shown && matches[active]) { e.preventDefault(); pick(matches[active].id) }
          else if (e.key === 'Escape') setOpen(false)
          else if (e.key === 'Backspace' && !text && chosen.length) onChange(chosen.slice(0, -1))
        }}
      />
      {shown && matches.length > 0 && (
        <ul className="skill-options" role="listbox" id={listId} aria-label="Matching skills">
          {matches.map((s, i) => (
            <li key={s.id} id={`${listId}-${i}`} role="option" aria-selected={i === active}
              onMouseDown={(e) => { e.preventDefault(); pick(s.id) }} onMouseEnter={() => setActive(i)}>
              <span className="skill-option-name">
                {s.name}
                {s.source === 'plugin' && <span className="skill-option-tag">{s.id.split(':')[0]}</span>}
                {s.status === 'inactive' && <span className="skill-option-tag">inactive</span>}
              </span>
              <span className="skill-option-summary">{s.summary}</span>
            </li>
          ))}
        </ul>
      )}
      {shown && text.trim() && matches.length === 0 && <p className="skill-none">No skill matches “{text.trim()}”.</p>}
    </div>
  )
}
