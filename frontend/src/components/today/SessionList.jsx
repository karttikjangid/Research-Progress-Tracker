import { useEffect, useState } from 'react'
import { del, post } from '../../api'
import RecallForm from './RecallForm'
import { QuizButton, QuizView } from './Quiz'
import { areaLabel, errMsg, hhmm, hm, modeLabel } from './lib'

// Today's sessions, oldest first. Uncounted (ended, no recall) rows offer an
// inline recall box; `deletable` rows get a two-click delete (first click arms
// "CONFIRM?", which disarms itself after 4 s) — never a dialog. Counted rows
// offer QUIZ ME (step 4); a stored quiz shows inline under the row, collapsible.
// `pending` = yesterday's ended sessions still missing a recall. Yesterday
// stays open on the server until they're written (or it's two days old), so
// adding the note here still counts them toward yesterday.
export default function SessionList({ sessions = [], pending = [], minChars = 60, onChange }) {
  const pendingBlock = pending.length > 0 && (
    <div className="tv2-pending">
      <div className="tv2-h">YESTERDAY · WAITING FOR A RECALL <span className="s-muted">· {pending.length}</span></div>
      <p className="tv2-note warn">Write these today and they still count for yesterday. After today they're filed as uncounted.</p>
      <ul className="tv2-slist">
        {pending.map((s) => <SessionRow key={s.id} s={s} minChars={minChars} onChange={onChange} />)}
      </ul>
    </div>
  )
  if (!sessions.length) {
    return (
      <section className="s-card tv2-sessions" id="todays-sessions" aria-label="Today's sessions">
        {pendingBlock}
        <div className="tv2-h">TODAY’S SESSIONS</div>
        <p className="tv2-note">Nothing logged yet. Pick an area and a mode above and start the clock.</p>
      </section>
    )
  }
  return (
    <section className="s-card tv2-sessions" id="todays-sessions" aria-label="Today's sessions">
      {pendingBlock}
      <div className="tv2-h">TODAY’S SESSIONS <span className="s-muted">· {sessions.length}</span></div>
      <ul className="tv2-slist">
        {sessions.map((s) => <SessionRow key={s.id} s={s} minChars={minChars} onChange={onChange} />)}
      </ul>
    </section>
  )
}

function SessionRow({ s, minChars, onChange }) {
  const [armed, setArmed] = useState(false)
  const [open, setOpen] = useState(false) // inline recall form
  const [show, setShow] = useState(false) // show recall / cold attempt text
  const [quizOpen, setQuizOpen] = useState(false) // stored quiz, collapsible
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')

  useEffect(() => {
    if (!armed) return undefined
    const id = window.setTimeout(() => setArmed(false), 4000)
    return () => window.clearTimeout(id)
  }, [armed])

  const remove = () => {
    if (!armed) { setArmed(true); return }
    setBusy(true); setErr('')
    del(`/api/sessions/${s.id}`).then(onChange).catch((e) => { setErr(errMsg(e)); setBusy(false); setArmed(false) })
  }
  const saveRecall = (recall) => {
    setBusy(true); setErr('')
    post(`/api/sessions/${s.id}/recall`, { recall })
      .then(() => { setOpen(false); onChange() })
      .catch((e) => setErr(errMsg(e)))
      .finally(() => setBusy(false))
  }

  const legacy = !s.area
  let status
  if (s.running) status = <span className="tv2-tag run">{s.paused ? 'paused' : 'running'}</span>
  else if (s.counted) status = <span className="tv2-tag ok">counted</span>
  else if (s.aborted) status = <span className="tv2-tag">auto-closed</span>
  else if (legacy) status = <span className="tv2-tag">unassigned</span>
  else status = (
    <button className="tv2-tag warn tv2-tag-btn" type="button" onClick={() => setOpen((o) => !o)} aria-expanded={open}>
      uncounted — add recall {open ? '▴' : '▾'}
    </button>
  )

  const hasText = s.has_recall || s.has_cold_attempt
  return (
    <li className={`tv2-srow${s.counted || s.running ? '' : ' grey'}`}>
      <div className="tv2-sline">
        <span className="tv2-stime">{hhmm(s.started_at)}–{s.running ? 'now' : hhmm(s.ended_at)}</span>
        <span className="tv2-sarea">{areaLabel(s.area)}</span>
        <span className="tv2-smode">{s.mode ? modeLabel(s.mode) : s.kind}</span>
        <span className="tv2-smin">{hm(s.working_minutes)}</span>
        <span className="tv2-sstatus">{status}</span>
        <span className="tv2-sflags">
          {s.mode === 'practice' && (s.has_cold_attempt
            ? <span className="tv2-flag ok" title="Cold attempt written before solutions">cold ✓</span>
            : <span className="tv2-flag" title="No cold attempt — passive practice">passive</span>)}
          {s.deep && <span className="tv2-flag ok" title="Unbroken deep block">deep</span>}
        </span>
        <span className="tv2-sact">
          {hasText && <button className="tv2-link" type="button" onClick={() => setShow((v) => !v)}>{show ? 'hide' : 'notes'}</button>}
          {s.counted && (s.quiz
            ? <button className="tv2-link" type="button" aria-expanded={quizOpen} onClick={() => setQuizOpen((v) => !v)}>quiz {quizOpen ? '▴' : '▾'}</button>
            : <QuizButton sessionId={s.id} onQuiz={() => { setQuizOpen(true); onChange() }} />)}
          {s.deletable && (
            <button className={`s-mini-btn${armed ? ' dk-f' : ''}`} type="button" disabled={busy} onClick={remove}
              aria-label={armed ? 'Confirm delete' : 'Delete session'}>{armed ? 'CONFIRM?' : 'DELETE'}</button>
          )}
        </span>
      </div>
      {show && (
        <div className="tv2-stext">
          {s.cold_attempt && <p><b>Cold attempt:</b> {s.cold_attempt}</p>}
          {s.recall && <p><b>Recall:</b> {s.recall}</p>}
        </div>
      )}
      {quizOpen && s.quiz && <QuizView sessionId={s.id} quiz={s.quiz} onUpdated={onChange} />}
      {open && !s.counted && !s.running && (
        <div className="tv2-sform">
          <RecallForm minChars={minChars} busy={busy} error={err} onSave={saveRecall} rows={3} autoFocus />
        </div>
      )}
      {err && !open && <p className="s-err tv2-err">{err}</p>}
    </li>
  )
}
