import { useState } from 'react'
import { motion, useReducedMotion } from 'framer-motion'
import { del, patch, post } from '../../api'
import InlineEdit from './InlineEdit'
import { STATUSES, dayMonth, errText, useArm, weekResult } from './fmt'

// CHECKPOINTS — 1–3 per area per week, each open / done / partial / missed
// with a one-line note. Everything edits in place; delete is a second-click
// confirm. Once the week's review is filed the result is stamped.

export function StatusToggle({ c, onChanged, onError, small = false }) {
  const [busy, setBusy] = useState(false)
  const set = (status) => {
    if (status === c.status || busy) return
    setBusy(true)
    patch(`/api/checkpoints/${c.id}`, { status })
      .then(onChanged).catch((e) => onError(errText(e))).finally(() => setBusy(false))
  }
  return (
    <div className={`wk-status${small ? ' small' : ''}`} role="radiogroup" aria-label={`Status of ${c.title}`}>
      {STATUSES.map(([k, label]) => (
        <button key={k} type="button" role="radio" aria-checked={c.status === k}
          className={`wk-st ${k}${c.status === k ? ' on' : ''}`} disabled={busy}
          onClick={() => set(k)}>{label}</button>
      ))}
    </div>
  )
}

function CheckpointRow({ c, armed, arm, disarm, onChanged, onError }) {
  const save = (field) => (v) => patch(`/api/checkpoints/${c.id}`, { [field]: v }).then(onChanged)
  const remove = () => {
    if (armed !== c.id) { arm(c.id); return }
    disarm()
    del(`/api/checkpoints/${c.id}`).then(onChanged).catch((e) => onError(errText(e)))
  }
  return (
    <li className={`wk-cp ${c.status}`}>
      <div className="wk-cp-main">
        <InlineEdit value={c.title} onSave={save('title')} label="checkpoint title" className="wk-cp-title" />
        <InlineEdit value={c.note} onSave={save('note')} label="checkpoint note" className="wk-cp-note"
          placeholder="+ note" />
      </div>
      <StatusToggle c={c} onChanged={onChanged} onError={onError} />
      <button type="button" className={`wk-del${armed === c.id ? ' armed' : ''}`} onClick={remove}
        aria-label={armed === c.id ? `Confirm delete ${c.title}` : `Delete ${c.title}`}>
        {armed === c.id ? 'DELETE?' : '×'}
      </button>
    </li>
  )
}

function AddCheckpoint({ area, weekStart, onChanged, onCancel }) {
  const [title, setTitle] = useState('')
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)
  const submit = (e) => {
    e.preventDefault()
    if (!title.trim() || busy) return
    setBusy(true); setErr('')
    post('/api/checkpoints', { title: title.trim(), area, week_start: weekStart })
      .then(() => { setTitle(''); onChanged(); onCancel() })
      .catch((e2) => setErr(errText(e2)))
      .finally(() => setBusy(false))
  }
  return (
    <form className="wk-cp-add" onSubmit={submit}>
      <input className="s-inp wk-inp" autoFocus value={title} placeholder="New checkpoint — one concrete result"
        aria-label="New checkpoint title" maxLength={200}
        onChange={(e) => setTitle(e.target.value)}
        onKeyDown={(e) => { if (e.key === 'Escape') onCancel() }} />
      <button type="submit" className="s-mini-btn" disabled={busy || !title.trim()}>ADD</button>
      <button type="button" className="s-mini-btn" onClick={onCancel}>CANCEL</button>
      {err && <div className="s-err wk-err-row" role="alert">{err}</div>}
    </form>
  )
}

export default function Checkpoints({ data, onChanged, onGoPrevReview }) {
  const reduce = useReducedMotion()
  const [adding, setAdding] = useState(null) // area key or '_none'
  const [err, setErr] = useState('')
  const [armed, arm, disarm] = useArm()
  const cps = data.checkpoints
  const locked = data.checkpoints_locked
  const groups = [
    ...data.areas.map((a) => ({ key: a.area, label: a.label, items: cps.filter((c) => c.area === a.area) })),
    { key: '_none', label: 'Unassigned', items: cps.filter((c) => !c.area) },
  ].filter((g) => g.key !== '_none' || g.items.length)
  const result = data.review.done ? weekResult(cps) : null
  const doneCount = cps.filter((c) => c.status === 'done').length
  const refresh = () => { setErr(''); return onChanged() }

  return (
    <section className="s-card wk-card wk-cps" aria-labelledby="wk-cps-h">
      <div className="fx jb ac">
        <div id="wk-cps-h" className="dk-osw fs12">CHECKPOINTS</div>
        <div className="wk-dim fs12">{doneCount}/{cps.length} done · max 3 per area</div>
      </div>

      {result && (
        <motion.div className={`wk-stamp ${result.met ? 'met' : 'missed'}`}
          initial={reduce ? false : { opacity: 0, scale: 2, rotate: -10 }}
          animate={{ opacity: 0.85, scale: 1, rotate: -10 }}
          transition={reduce ? { duration: 0 } : { duration: 0.36, ease: [0.2, 0.75, 0.25, 1] }}
          title={`${result.score}/${result.total} (done = 1, partial = ½). Met at ≥ ⅔.`}>
          {result.met ? 'WEEK MET' : 'MISSED'}
        </motion.div>
      )}

      {locked && (
        <div className="wk-locked" role="status">
          <div><b>Finish last week's review first.</b> This week's checkpoints can't be added until the week of {dayMonth(data.prev_week.week_start)} is reviewed.</div>
          <button type="button" className="s-mini-btn dk-f" onClick={onGoPrevReview}>GO TO LAST WEEK'S REVIEW</button>
        </div>
      )}
      {err && <div className="s-err wk-err-row" role="alert">{err}</div>}

      <div className="wk-cp-groups">
        {groups.map((g) => (
          <div key={g.key} className="wk-cp-group">
            <div className="wk-cp-head">
              <span className="dk-osw">{g.label}</span>
              <span className="wk-dim">{g.items.length}/3</span>
              {!locked && g.key !== '_none' && adding !== g.key && (
                <button type="button" className="wk-add-link" onClick={() => setAdding(g.key)}
                  aria-label={`Add checkpoint to ${g.label}`}>+ add</button>
              )}
            </div>
            {g.items.length === 0 && adding !== g.key && <div className="wk-empty">No checkpoint yet.</div>}
            <ul className="wk-cp-list">
              {g.items.map((c) => (
                <CheckpointRow key={c.id} c={c} armed={armed} arm={arm} disarm={disarm}
                  onChanged={refresh} onError={setErr} />
              ))}
            </ul>
            {adding === g.key && (
              <AddCheckpoint area={g.key} weekStart={data.week_start} onChanged={refresh}
                onCancel={() => setAdding(null)} />
            )}
          </div>
        ))}
      </div>
    </section>
  )
}
