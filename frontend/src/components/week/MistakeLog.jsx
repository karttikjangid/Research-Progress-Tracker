import { useState } from 'react'
import { del, post } from '../../api'
import { dayMonth, errText, useArm } from './fmt'

// MISTAKE LOG — what went wrong, why, and a cause category. The ranked counts
// show which cause keeps coming back; that's what the Sunday review should
// act on.
const SUGGESTED = ['concept gap', 'careless', 'misread problem', 'edge case', 'time pressure', 'forgot', 'other']

function AddMistake({ data, onChanged }) {
  const inWeek = data.today >= data.week_start && data.today <= data.week_end
  const [form, setForm] = useState({ date: inWeek ? data.today : data.week_start, area: '', what: '', why: '', category: '' })
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)
  const set = (k) => (e) => setForm((f) => ({ ...f, [k]: e.target.value }))
  const cats = [...new Set([...Object.keys(data.mistake_categories), ...SUGGESTED])]

  const submit = (e) => {
    e.preventDefault()
    if (busy) return
    setBusy(true); setErr('')
    post('/api/mistakes', {
      date: form.date, area: form.area || null, what: form.what.trim(),
      why: form.why.trim() || null, category: form.category.trim() || null,
    })
      .then(() => { setForm((f) => ({ ...f, what: '', why: '' })); onChanged() })
      .catch((e2) => setErr(errText(e2)))
      .finally(() => setBusy(false))
  }
  return (
    <form className="wk-mk-form" onSubmit={submit}>
      <div className="wk-mk-row">
        <input className="s-inp wk-inp" value={form.what} onChange={set('what')} maxLength={500}
          placeholder="What went wrong? (required)" aria-label="What went wrong" />
      </div>
      <div className="wk-mk-row">
        <input className="s-inp wk-inp" value={form.why} onChange={set('why')} maxLength={1000}
          placeholder="Why? (the cause, not the symptom)" aria-label="Why it went wrong" />
      </div>
      <div className="wk-mk-row wk-mk-meta">
        <input className="s-inp wk-inp" list="wk-mk-cats" value={form.category} onChange={set('category')}
          maxLength={40} placeholder="category" aria-label="Category" />
        <datalist id="wk-mk-cats">{cats.map((c) => <option key={c} value={c} />)}</datalist>
        <select className="s-sel" value={form.area} onChange={set('area')} aria-label="Area">
          <option value="">no area</option>
          {data.areas.map((a) => <option key={a.area} value={a.area}>{a.label}</option>)}
        </select>
        <input className="s-sel" type="date" value={form.date} onChange={set('date')}
          min={data.week_start} max={data.week_end} aria-label="Date" />
        <button type="submit" className="s-mini-btn" disabled={busy || form.what.trim().length < 3}>LOG IT</button>
      </div>
      {err && <div className="s-err wk-err-row" role="alert">{err}</div>}
    </form>
  )
}

export default function MistakeLog({ data, onChanged }) {
  const [armed, arm, disarm] = useArm()
  const [err, setErr] = useState('')
  const label = Object.fromEntries(data.areas.map((a) => [a.area, a.label]))
  const cats = Object.entries(data.mistake_categories)
  const top = cats.length ? cats[0][1] : 0
  const remove = (m) => {
    if (armed !== m.id) { arm(m.id); return }
    disarm(); setErr('')
    del(`/api/mistakes/${m.id}`).then(onChanged).catch((e) => setErr(errText(e)))
  }
  return (
    <section className="s-card wk-card wk-mistakes" aria-labelledby="wk-mk-h">
      <div className="fx jb ac">
        <div id="wk-mk-h" className="dk-osw fs12">MISTAKE LOG</div>
        <div className="wk-dim fs12">{data.mistakes.length} this week</div>
      </div>
      {cats.length > 0 && (
        <ol className="wk-cats" aria-label="Most common causes">
          {cats.map(([c, n]) => (
            <li key={c}>
              <span className="wk-cat-name">{c}</span>
              <span className="wk-cat-bar"><i style={{ width: `${(n / top) * 100}%` }} /></span>
              <span className="wk-cat-n">{n}</span>
            </li>
          ))}
        </ol>
      )}
      {err && <div className="s-err wk-err-row" role="alert">{err}</div>}
      {data.mistakes.length === 0
        ? <div className="wk-empty">Nothing logged this week. When something goes wrong, write it down while it still stings.</div>
        : (
          <ul className="wk-mk-list">
            {data.mistakes.map((m) => (
              <li key={m.id} className="wk-mk">
                <div className="wk-mk-top">
                  <span className="wk-dim">{dayMonth(m.date)}{m.area ? ` · ${label[m.area] || m.area}` : ''}</span>
                  <span className="wk-mk-cat">{m.category}</span>
                  <button type="button" className={`wk-del${armed === m.id ? ' armed' : ''}`} onClick={() => remove(m)}
                    aria-label={armed === m.id ? 'Confirm delete mistake' : 'Delete mistake'}>
                    {armed === m.id ? 'DELETE?' : '×'}
                  </button>
                </div>
                <div className="wk-mk-what">{m.what}</div>
                {m.why && <div className="wk-mk-why">because {m.why}</div>}
              </li>
            ))}
          </ul>
        )}
      <AddMistake key={data.week_start} data={data} onChanged={onChanged} />
    </section>
  )
}
