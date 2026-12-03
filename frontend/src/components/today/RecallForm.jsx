import { useState } from 'react'

// The from-memory recall box with a live counter against the server's minimum
// (idle.min_recall_chars, 60). Used by the end-of-session sheet and inline in
// the session list for "uncounted — add recall". SAVE stays disabled until the
// trimmed text reaches the minimum; the counter says how far off it is.
export default function RecallForm({ minChars = 60, busy = false, error = '', onSave, saveLabel = 'SAVE RECALL', secondary = null, autoFocus = false, rows = 5 }) {
  const [text, setText] = useState('')
  const n = text.trim().length
  const ok = n >= minChars
  const submit = (e) => {
    e.preventDefault()
    if (!ok || busy) return
    onSave(text.trim())
  }
  return (
    <form className="tv2-recall" onSubmit={submit}>
      <textarea className="s-ta tv2-recall-ta" rows={rows} value={text} autoFocus={autoFocus}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => { if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') submit(e) }}
        placeholder="No notes, no scrolling back. The key idea, why it works, where you'd use it, what tripped you up."
        aria-label="Recall, from memory" />
      <div className="tv2-recall-foot">
        <span className={`tv2-count${ok ? ' ok' : ''}`} aria-live="polite">
          {ok ? `${n} chars ✓` : `${n} / ${minChars} — ${minChars - n} more to count`}
        </span>
        <span className="fx ac gap8">
          {secondary}
          <button className="s-btn s-fill tv2-btn-sm" type="submit" disabled={!ok || busy}>
            {busy ? 'SAVING…' : saveLabel}
          </button>
        </span>
      </div>
      {error && <p className="s-err tv2-err">{error}</p>}
    </form>
  )
}
