import { useState } from 'react'
import { del, post } from '../../api'
import { StatusToggle } from './Checkpoints'
import { dayMonth, errText } from './fmt'

// SUNDAY REVIEW — every checkpoint marked, plus a few lines on what to change.
// It's the one gate left: next week's checkpoints can't be set until this is
// filed. Re-submitting edits the notes (the completed date stays).
const MIN = 20

export default function WeekReview({ data, open, onToggle, onChanged }) {
  const review = data.review
  const [editing, setEditing] = useState(false)
  const [notes, setNotes] = useState('')
  const [err, setErr] = useState(null) // { msg, open: [checkpoint] }
  const [busy, setBusy] = useState(false)
  const openCps = data.checkpoints.filter((c) => c.status === 'open')
  const n = notes.trim().length
  const range = `${dayMonth(data.week_start)} – ${dayMonth(data.week_end)}`

  const submit = (e) => {
    e.preventDefault()
    if (busy) return
    setBusy(true); setErr(null)
    post('/api/week/review', { week_start: data.week_start, notes: notes.trim() })
      .then(() => { setEditing(false); onChanged() })
      .catch((e2) => setErr({ msg: errText(e2), open: e2.body?.open_checkpoints || [] }))
      .finally(() => setBusy(false))
  }
  const startEdit = () => { setNotes(review.notes); setErr(null); setEditing(true) }
  // Reopen a filed review (e.g. a checkpoint was marked wrongly). Two clicks,
  // no dialog: the first arms it.
  const [armed, setArmed] = useState(false)
  const reopen = () => {
    if (!armed) { setArmed(true); window.setTimeout(() => setArmed(false), 4000); return }
    setBusy(true); setErr(null)
    del(`/api/week/review/${data.week_start}`)
      .then(() => { setArmed(false); onChanged() })
      .catch((e2) => setErr({ msg: errText(e2), open: [] }))
      .finally(() => setBusy(false))
  }
  // The server only accepts a review from the week's Saturday onward.
  const opensOn = (() => {
    const d = new Date(`${data.week_start}T00:00:00`); d.setDate(d.getDate() + 5)
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
  })()
  const todayIso = (() => { const d = new Date(); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}` })()
  const notYet = !review.done && todayIso < opensOn

  const status = review.done
    ? `FILED ${dayMonth(review.completed_at.slice(0, 10)).toUpperCase()}`
    : notYet ? `OPENS SAT ${dayMonth(opensOn).toUpperCase()}`
    : openCps.length ? `${openCps.length} CHECKPOINT${openCps.length === 1 ? '' : 'S'} STILL OPEN` : 'READY TO FILE'

  return (
    <section id="wk-review" className={`s-card wk-card wk-review${open ? ' open' : ''}${review.done ? ' done' : ''}`}>
      <button type="button" className="wk-review-head" onClick={onToggle} aria-expanded={open}>
        <span className="dk-osw fs12">SUNDAY REVIEW · {range}</span>
        <span className={`wk-review-status ${review.done ? 'ahead' : 'behind'}`}>{status}</span>
        <span className="wk-caret" aria-hidden="true">{open ? '▾' : '▸'}</span>
      </button>

      {open && (
        <div className="wk-review-body">
          {review.done && !editing ? (
            <div>
              <div className="s-lab">WHAT I'LL CHANGE NEXT WEEK — filed {dayMonth(review.completed_at.slice(0, 10))}</div>
              <p className="wk-review-notes">{review.notes}</p>
              <button type="button" className="s-mini-btn" onClick={startEdit}>EDIT NOTES</button>{' '}
              <button type="button" className="s-mini-btn" onClick={reopen} disabled={busy}>
                {armed ? 'CONFIRM REOPEN?' : 'REOPEN REVIEW'}
              </button>
            </div>
          ) : (
            <form onSubmit={submit}>
              {openCps.length > 0 && (
                <div className="wk-review-open">
                  <div className="s-lab">MARK THESE FIRST — a review can't be filed with open checkpoints</div>
                  <ul>
                    {openCps.map((c) => (
                      <li key={c.id}>
                        <span className="wk-review-cp">{c.title}</span>
                        <StatusToggle c={c} small onChanged={onChanged} onError={(m) => setErr({ msg: m, open: [] })} />
                      </li>
                    ))}
                  </ul>
                </div>
              )}
              <label className="s-lab" htmlFor="wk-review-notes">WHAT WILL YOU CHANGE NEXT WEEK?</label>
              <textarea id="wk-review-notes" className="s-ta mt8" rows={3} value={notes}
                placeholder="Three lines: what slipped, why, and the one thing you'll do differently."
                onChange={(e) => setNotes(e.target.value)} />
              <div className="fx jb ac mt8">
                <span className={`wk-count ${n >= MIN ? 'ok' : ''}`}>{n} / {MIN}+ characters</span>
                <div className="fx gap8">
                  {editing && <button type="button" className="s-mini-btn" onClick={() => setEditing(false)}>CANCEL</button>}
                  <button type="submit" className="s-btn s-fill" disabled={busy || n < MIN}>
                    {review.done ? 'SAVE NOTES' : 'FILE THE REVIEW'}
                  </button>
                </div>
              </div>
              {err && (
                <div className="s-err mt8" role="alert">
                  {err.msg}
                  {err.open.length > 0 && <> — still open: {err.open.map((c) => c.title).join(' · ')}</>}
                </div>
              )}
            </form>
          )}
        </div>
      )}
    </section>
  )
}
