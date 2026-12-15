import { useId, useLayoutEffect, useRef, useState } from 'react'
import { rankSkills, slashToken, type PickSkill } from '../lib/skillpick'
import { MAX_SKILLS } from './SkillPicker'

type Props = {
  id: string
  text: string
  placeholder: string
  skills: PickSkill[]
  chosen: string[]
  onText(text: string): void
  onChosen(chosen: string[]): void
}

/** The message box of a conversation: "/" suggests skills right where the message is typed; picked ones sit above it. */
export function ReplyField({ id, text, placeholder, skills, chosen, onText, onChosen }: Props) {
  const [caret, setCaret] = useState(0)
  const [closed, setClosed] = useState(false)
  const [active, setActive] = useState(0)
  const listId = useId()
  const box = useRef<HTMLInputElement>(null)
  const caretAfterPick = useRef<number | null>(null)
  // a pick rewrites the text, and the browser would leave the caret at its end: put it where the "/word" was
  useLayoutEffect(() => {
    if (caretAfterPick.current === null) return
    box.current?.setSelectionRange(caretAfterPick.current, caretAfterPick.current)
    caretAfterPick.current = null
  }, [text])
  const token = closed ? null : slashToken(text, caret)
  const full = chosen.length >= MAX_SKILLS
  const matches = token && !full ? rankSkills(token.query, skills, chosen) : []
  const byId = new Map(skills.map((s) => [s.id, s]))

  const pick = (skill: PickSkill) => {
    if (!token) return
    // the "/word" leaves the message: the skill is a chip now
    const before = text.slice(0, token.start)
    const after = text.slice(caret)
    onText(before + (/\S$/.test(before) ? after : after.trimStart()))
    caretAfterPick.current = before.length
    setCaret(before.length)
    onChosen([...chosen, skill.id])
    setActive(0)
  }

  return (
    <div className="reply-field">
      {chosen.length > 0 && (
        <ul className="skill-chips" aria-label="Skills for the next message">
          {chosen.map((c, i) => (
            <li key={c} title={byId.get(c)?.summary}>
              {chosen.length > 1 && <span className="skill-chip-order">{i + 1}</span>}
              {byId.get(c)?.name ?? c}
              <button type="button" aria-label={`Remove ${c}`} onClick={() => onChosen(chosen.filter((x) => x !== c))}>×</button>
            </li>
          ))}
        </ul>
      )}
      <input
        id={id}
        ref={box}
        role="combobox"
        aria-expanded={matches.length > 0}
        aria-controls={listId}
        aria-autocomplete="list"
        aria-activedescendant={matches[active] ? `${listId}-${active}` : undefined}
        value={text}
        placeholder={placeholder}
        autoComplete="off"
        onChange={(e) => { onText(e.target.value); setCaret(e.target.selectionStart ?? e.target.value.length); setClosed(false); setActive(0) }}
        onSelect={(e) => {
          // moving the caret (keys or a click) reopens a list that Escape closed
          const at = e.currentTarget.selectionStart ?? text.length
          if (at !== caret) setClosed(false)
          setCaret(at)
        }}
        onFocus={() => setClosed(false)}
        onBlur={() => setClosed(true)}
        onKeyDown={(e) => {
          // a key that only confirms an input-method composition is not a pick (Safari reports it as key code 229)
          if (e.nativeEvent.isComposing || e.keyCode === 229) return
          if (matches.length) {
            if (e.key === 'ArrowDown') { e.preventDefault(); setActive((a) => Math.min(a + 1, matches.length - 1)) }
            else if (e.key === 'ArrowUp') { e.preventDefault(); setActive((a) => Math.max(a - 1, 0)) }
            else if (e.key === 'Enter' || e.key === 'Tab') { e.preventDefault(); pick(matches[active] ?? matches[0]) }
            else if (e.key === 'Escape') setClosed(true)
          } else if (e.key === 'Backspace' && !text && chosen.length) onChosen(chosen.slice(0, -1))
        }}
      />
      {matches.length > 0 && (
        <ul className="skill-options" role="listbox" id={listId} aria-label="Matching skills">
          {matches.map((s, i) => (
            <li key={s.id} id={`${listId}-${i}`} role="option" aria-selected={i === active}
              onMouseDown={(e) => { e.preventDefault(); pick(s) }} onMouseEnter={() => setActive(i)}>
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
      {token && full && <p className="skill-none">Up to {MAX_SKILLS} skills per message.</p>}
      {token && !full && token.query && matches.length === 0 && <p className="skill-none">No skill matches “{token.query}”.</p>}
    </div>
  )
}
