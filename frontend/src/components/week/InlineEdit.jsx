import { useRef, useState } from 'react'
import { errText } from './fmt'

// Click-to-edit text. Enter (or blur) saves, Escape cancels. `onSave` returns a
// promise; a rejection keeps the editor open and shows the server's reason.
export default function InlineEdit({ value, onSave, placeholder = '', className = '', inputClass = '',
  type = 'text', width, label, display }) {
  const [editing, setEditing] = useState(false)
  const [draft, setDraft] = useState('')
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)
  const cancelled = useRef(false)

  const begin = () => { setDraft(value ?? ''); setErr(''); cancelled.current = false; setEditing(true) }
  const commit = () => {
    if (cancelled.current || busy) return
    if (String(draft).trim() === String(value ?? '').trim()) { setEditing(false); return }
    setBusy(true)
    Promise.resolve(onSave(type === 'number' ? draft : draft.trim()))
      .then(() => { setEditing(false); setErr('') })
      .catch((e) => setErr(errText(e)))
      .finally(() => setBusy(false))
  }

  if (!editing) {
    return (
      <button type="button" className={`wk-edit ${className}${value ? '' : ' empty'}`}
        onClick={begin} title={label ? `Edit ${label}` : 'Click to edit'} aria-label={label ? `Edit ${label}` : undefined}>
        {display ?? (value || placeholder)}
      </button>
    )
  }
  return (
    <span className="wk-editing">
      <input className={`s-inp wk-inp ${inputClass}`} type={type} value={draft} autoFocus
        style={width ? { width } : undefined} disabled={busy} aria-label={label}
        step={type === 'number' ? '0.5' : undefined} placeholder={placeholder}
        onFocus={(e) => e.target.select()}
        onChange={(e) => setDraft(e.target.value)}
        onBlur={commit}
        onKeyDown={(e) => {
          if (e.key === 'Enter') { e.preventDefault(); commit() }
          if (e.key === 'Escape') { cancelled.current = true; setEditing(false); setErr('') }
        }} />
      {err && <span className="wk-err-inline">{err}</span>}
    </span>
  )
}
