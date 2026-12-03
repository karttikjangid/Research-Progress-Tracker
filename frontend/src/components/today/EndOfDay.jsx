import { useEffect, useState } from 'react'
import { get, post } from '../../api'
import { errMsg } from './lib'

// Collapsed "End of day ▸" section holding the end-of-day consolidation —
// behaviour copied from the old Today's TasteLog (GET/POST /api/tastelog,
// immutable once written; a sticking point becomes tomorrow's review).
// Closing the day itself stays on the header's CLOSE THE FILE button.
export default function EndOfDay({ closed }) {
  const [open, setOpen] = useState(false)
  return (
    <section className="tv2-eod" id="end-of-day">
      <button className="tv2-eod-toggle" type="button" aria-expanded={open} onClick={() => setOpen((o) => !o)}>
        END OF DAY {open ? '▾' : '▸'}
        <span className="tv2-eod-hint">reflection · then {closed ? 'the file is closed for today' : 'CLOSE THE FILE (top right)'}</span>
      </button>
      {open && <TasteLog />}
    </section>
  )
}

const localISO = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`

function TasteLog() {
  const [existing, setExisting] = useState(undefined)
  const [yday, setYday] = useState(null)
  const [understood, setUnderstood] = useState('')
  const [stuck, setStuck] = useState('')
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)
  useEffect(() => { get('/api/tastelog').then(setExisting).catch(() => setExisting(null)) }, [])
  useEffect(() => {
    const d = new Date(); d.setDate(d.getDate() - 1)
    get(`/api/tastelog?date=${localISO(d)}`).then(setYday).catch(() => setYday(null))
  }, [])

  const submit = (e) => {
    e.preventDefault()
    if (busy) return
    setBusy(true); setErr('')
    post('/api/tastelog', { understood, sticking_point: stuck })
      .then(setExisting).catch((er) => setErr(errMsg(er))).finally(() => setBusy(false))
  }
  if (existing === undefined) return <div className="s-card mt12"><div className="s-lab">END OF DAY · CONSOLIDATE</div></div>

  const ydayLine = yday && (yday.understood || yday.one_liner)
  return (
    <div className="s-card mt12 tv2-tastelog">
      <div className="s-lab">END OF DAY · CONSOLIDATE</div>
      {ydayLine && (
        <p className="s-hint" style={{ marginTop: '10px', lineHeight: 1.5 }}>
          Yesterday you understood: <span style={{ fontStyle: 'italic' }}>{ydayLine}</span>
        </p>
      )}
      {existing ? (
        <div className="fs13" style={{ marginTop: '10px', lineHeight: 1.6 }}>
          <p className="m0"><span className="fw7">Understood today:</span> {existing.understood || existing.one_liner || '—'}</p>
          {existing.sticking_point && (
            <p style={{ margin: '8px 0 0' }}>
              <span className="fw7">Stuck on:</span> {existing.sticking_point}
              <span className="s-hint"> — returns as a review tomorrow</span>
            </p>
          )}
          <span className="s-hint" style={{ display: 'block', marginTop: '6px' }}>written — immutable</span>
        </div>
      ) : (
        <form onSubmit={submit} style={{ marginTop: '10px' }}>
          {err && <p className="s-err" style={{ margin: '0 0 8px' }}>{err}</p>}
          <label className="fs12" htmlFor="tv2-understood">What do you understand now that you couldn't this morning?</label>
          <textarea id="tv2-understood" className="s-ta mt8" rows={3} value={understood} onChange={(e) => setUnderstood(e.target.value)}
            placeholder="The day's real consolidation, in your own words (10–500 chars). An honest 'nothing clicked' is valid data." />
          <label className="fs12" htmlFor="tv2-stuck" style={{ display: 'block', marginTop: '12px' }}>
            Today's hardest sticking point <span className="s-hint">— becomes tomorrow's review (optional)</span>
          </label>
          <textarea id="tv2-stuck" className="s-ta mt8" rows={3} value={stuck} onChange={(e) => setStuck(e.target.value)}
            placeholder="The one thing that blocked you. Leave empty if nothing stuck." />
          <div style={{ marginTop: '12px' }}><button className="s-mini-btn" type="submit" disabled={busy}>{busy ? 'WRITING…' : 'WRITE (FINAL)'}</button></div>
        </form>
      )}
    </div>
  )
}
