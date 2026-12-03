import { useEffect, useRef, useState } from 'react'
import { AnimatePresence } from 'framer-motion'
import { post } from '../../api'
import RecallSheet from './RecallSheet'
import { AREAS, MODES, areaLabel, chime, errMsg, hhmm, mmss, modeLabel, msOf } from './lib'

// The timer card — the largest thing on Today. Three states driven entirely by
// the server's session view (payload.current): idle (null), running, paused.
// Working time ticks locally from working_seconds and re-syncs on every
// refetch (fetchedAt), so a poll can never make the clock drift.
export default function TimerCard({ current, fetchedAt, defaults, idleCfg, onChange }) {
  const [sheet, setSheet] = useState(null) // { session, mode: 'end' | 'recall' }
  const minChars = idleCfg?.min_recall_chars ?? 60

  const closeSheet = () => setSheet(null)
  const sheetDone = () => { setSheet(null); onChange() }

  return (
    <>
      {current
        ? <ActiveTimer key={current.id} s={current} fetchedAt={fetchedAt} idleCfg={idleCfg} onChange={onChange}
            onEnd={(session) => setSheet({ session, mode: 'end' })} />
        : <IdleTimer defaults={defaults} onChange={onChange}
            onEnded={(session) => setSheet({ session, mode: 'recall' })} />}
      <AnimatePresence>
        {sheet && <RecallSheet key="sheet" session={sheet.session} mode={sheet.mode} minChars={minChars}
          onClose={closeSheet} onDone={sheetDone} />}
      </AnimatePresence>
    </>
  )
}

// ---------------------------------------------------------------- idle ----
function IdleTimer({ defaults, onChange, onEnded }) {
  const [area, setArea] = useState(defaults?.area || '')
  const [mode, setMode] = useState(defaults?.mode || '')
  const [cold, setCold] = useState('')
  const [busy, setBusy] = useState('')
  const [err, setErr] = useState('')
  const [conflict, setConflict] = useState(null) // 409 → the open session

  const start = () => {
    if (!area || !mode || busy) return
    setBusy('start'); setErr(''); setConflict(null)
    post('/api/sessions/start', { area, mode, cold_attempt: mode === 'practice' ? cold.trim() : '' })
      .then(() => { setCold(''); onChange() })
      .catch((e) => {
        if (e.status === 409 && e.body?.open_session) setConflict(e.body.open_session)
        else setErr(errMsg(e))
      })
      .finally(() => setBusy(''))
  }
  // 409 path: never a dead end. RESUME un-pauses it (or simply brings the
  // running one back on screen); END ends it now and asks for its recall.
  const resumeOpen = () => {
    setBusy('resume'); setErr('')
    const req = conflict.paused ? post(`/api/sessions/${conflict.id}/resume`) : Promise.resolve()
    req.then(() => { setConflict(null); onChange() }).catch((e) => setErr(errMsg(e))).finally(() => setBusy(''))
  }
  const endOpen = () => {
    setBusy('end'); setErr('')
    post(`/api/sessions/${conflict.id}/end`)
      .then((ended) => { setConflict(null); onEnded(ended) })
      .catch((e) => setErr(errMsg(e)))
      .finally(() => setBusy(''))
  }

  return (
    <section className="s-card tv2-timer" aria-label="Timer">
      <div className="dk-tab"><span>NEW SESSION</span><span>{area && mode ? `${areaLabel(area)} · ${modeLabel(mode)}`.toUpperCase() : 'PICK AREA + MODE'}</span></div>
      <div className="tv2-timer-body">
        <div className="tv2-lab">AREA</div>
        <div className="tv2-choices five" role="radiogroup" aria-label="Area">
          {AREAS.map(([k, label]) => (
            <button key={k} type="button" role="radio" aria-checked={area === k}
              className={`tv2-choice${area === k ? ' on' : ''}`} onClick={() => setArea(k)}>{label}</button>
          ))}
        </div>
        <div className="tv2-lab">MODE</div>
        <div className="tv2-choices three" role="radiogroup" aria-label="Mode">
          {MODES.map(([k, label, sub]) => (
            <button key={k} type="button" role="radio" aria-checked={mode === k}
              className={`tv2-choice${mode === k ? ' on' : ''}`} onClick={() => setMode(k)}>
              {label}<small>{sub}</small>
            </button>
          ))}
        </div>

        {mode === 'practice' && (
          <div className="tv2-cold">
            <label className="tv2-lab" htmlFor="tv2-cold">COLD ATTEMPT — your guess/attempt before any solution, editorial or AI</label>
            <textarea id="tv2-cold" className="s-ta" rows={3} value={cold} onChange={(e) => setCold(e.target.value)}
              placeholder="Approach, key insight you suspect, complexity guess, where you think it breaks…" />
            <p className={`tv2-note${cold.trim() ? ' ok' : ''}`}>
              {cold.trim()
                ? 'Cold attempt on file — this counts as active practice.'
                : 'Optional to start. Left empty, the session is passive (it lowers the week’s active share). You can still add it while the timer runs.'}
            </p>
          </div>
        )}

        {conflict ? (
          <div className="tv2-conflict" role="alert">
            <div className="fw7">A session is already open: {areaLabel(conflict.area)} · {modeLabel(conflict.mode)}, started {hhmm(conflict.started_at)}
              {conflict.paused ? ' (paused)' : ''} — {mmss(conflict.working_seconds)} worked.</div>
            <div className="fx gap8 mt8">
              <button className="s-btn tv2-btn-sm" type="button" disabled={!!busy} onClick={resumeOpen}>{busy === 'resume' ? 'RESUMING…' : 'RESUME IT'}</button>
              <button className="s-btn tv2-btn-sm" type="button" disabled={!!busy} onClick={endOpen}>{busy === 'end' ? 'ENDING…' : 'END IT'}</button>
              <button className="s-mini-btn" type="button" onClick={() => setConflict(null)}>DISMISS</button>
            </div>
          </div>
        ) : (
          <div className="tv2-start-row">
            <button className="s-btn s-fill tv2-start" type="button" disabled={!area || !mode || !!busy} onClick={start}>
              {busy === 'start' ? 'STARTING…' : 'START'}
            </button>
            {(!area || !mode) && <span className="tv2-note">Pick {!area ? 'an area' : ''}{!area && !mode ? ' and ' : ''}{!mode ? 'a mode' : ''} to start.</span>}
          </div>
        )}
        {err && <p className="s-err tv2-err">{err}</p>}
      </div>
    </section>
  )
}

// ------------------------------------------------------- running/paused ----
function ActiveTimer({ s, fetchedAt, idleCfg, onChange, onEnd }) {
  const [now, setNow] = useState(() => Date.now())
  const [busy, setBusy] = useState('')
  const [err, setErr] = useState('')
  const [coldOpen, setColdOpen] = useState(false)
  const [cold, setCold] = useState('')
  const chimedFor = useRef('')
  const refetchedFor = useRef('')

  useEffect(() => {
    const id = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(id)
  }, [])

  const paused = s.paused
  const working = s.working_seconds + (paused ? 0 : Math.max(0, (now - fetchedAt) / 1000))
  const breakSec = paused ? Math.max(0, (now - msOf(s.paused_at)) / 1000) : 0
  const suggested = s.suggested_break_seconds || 0
  const breakOver = paused && suggested > 0 && breakSec > suggested

  const dueAt = msOf(s.next_checkin_due_at)
  const autoAt = msOf(s.auto_pause_at)
  const checkDue = !paused && Number.isFinite(dueAt) && now >= dueAt
  const toAuto = Number.isFinite(autoAt) ? (autoAt - now) / 1000 : null

  // Chime once per check (keyed by its due time), the moment it comes due.
  useEffect(() => {
    if (checkDue && chimedFor.current !== s.next_checkin_due_at) {
      chimedFor.current = s.next_checkin_due_at
      chime()
    }
  }, [checkDue, s.next_checkin_due_at])
  // Past auto_pause_at the server has (lazily) paused it — refetch once to show it.
  useEffect(() => {
    if (checkDue && toAuto != null && toAuto <= 0 && refetchedFor.current !== s.auto_pause_at) {
      refetchedFor.current = s.auto_pause_at
      onChange()
    }
  }, [checkDue, toAuto, s.auto_pause_at, onChange])

  const act = (name, url, body) => {
    setBusy(name); setErr('')
    post(url, body).then(() => { onChange() }).catch((e) => { setErr(errMsg(e)); onChange() }).finally(() => setBusy(''))
  }
  const saveCold = (e) => {
    e.preventDefault()
    if (!cold.trim()) return
    setBusy('cold'); setErr('')
    post(`/api/sessions/${s.id}/cold-attempt`, { cold_attempt: cold.trim() })
      .then(() => { setColdOpen(false); setCold(''); onChange() })
      .catch((er) => setErr(errMsg(er)))
      .finally(() => setBusy(''))
  }
  const end = () => onEnd({ ...s, working_seconds: Math.floor(working), working_minutes: working / 60 })

  const what = `${areaLabel(s.area)} · ${modeLabel(s.mode)}`
  return (
    <section className={`s-card tv2-timer ${paused ? 'paused' : 'running'}${checkDue ? ' checking' : ''}`} aria-label="Timer">
      <div className="dk-tab">
        <span className="fx ac gap8">{!paused && <span className="s-recdot" aria-hidden="true" />}{paused ? 'ON BREAK' : 'IN SESSION'}</span>
        <span>{what.toUpperCase()} · STARTED {hhmm(s.started_at)}</span>
      </div>
      <div className="tv2-timer-body">
        {paused ? (
          <>
            <div className="tv2-clock-lab">BREAK</div>
            <div className={`tv2-clock brk${breakOver ? ' over' : ''}`} aria-live="off">{mmss(breakSec)}</div>
            <div className="tv2-clock-sub">
              worked <b>{mmss(working)}</b> · suggested break <b>{mmss(suggested)}</b> <span className="s-muted">(worked ÷ 5)</span>
            </div>
            {breakOver && <p className="tv2-breakover">Break’s over — {mmss(breakSec - suggested)} past the suggestion. Resume when you’re ready.</p>}
            {s.pause_reason === 'idle' && (
              <p className="tv2-note">Paused automatically at {hhmm(s.paused_at)} — no answer to the still-working check. That unattended time wasn’t counted.</p>
            )}
            <div className="tv2-actions">
              <button className="s-btn s-fill tv2-big-btn" type="button" disabled={!!busy}
                onClick={() => act('resume', `/api/sessions/${s.id}/resume`)}>{busy === 'resume' ? 'RESUMING…' : 'RESUME'}</button>
              <button className="s-btn tv2-big-btn" type="button" disabled={!!busy} onClick={end}>END</button>
            </div>
          </>
        ) : (
          <>
            <div className="tv2-clock-lab">WORKING TIME</div>
            <div className="tv2-clock" aria-live="off">{mmss(working)}</div>
            <div className="tv2-clock-sub">
              {s.pauses?.length ? `${s.pauses.length} pause${s.pauses.length === 1 ? '' : 's'} · ` : 'unbroken · '}
              {checkDue ? 'check-in due' : `still-working check at ${hhmm(s.next_checkin_due_at)}`}
            </div>

            {checkDue && (
              <div className="tv2-checkin" role="alertdialog" aria-label="Still working?">
                <div>
                  <div className="tv2-checkin-q">STILL WORKING?</div>
                  <div className="fs12">
                    {toAuto != null && toAuto > 0
                      ? <>Auto-pause in <b>{mmss(toAuto)}</b> — backdated to {hhmm(s.next_checkin_due_at)} if nobody answers.</>
                      : 'No answer — pausing…'}
                  </div>
                </div>
                <button className="s-btn s-fill tv2-big-btn" type="button" disabled={!!busy}
                  onClick={() => act('checkin', `/api/sessions/${s.id}/checkin`)}>{busy === 'checkin' ? '…' : 'YES'}</button>
              </div>
            )}

            {s.mode === 'practice' && !s.has_cold_attempt && (
              coldOpen ? (
                <form className="tv2-cold" onSubmit={saveCold}>
                  <textarea className="s-ta" rows={2} autoFocus value={cold} onChange={(e) => setCold(e.target.value)}
                    placeholder="Your attempt/guess — before you look at any solution." />
                  <div className="fx gap8 mt8">
                    <button className="s-mini-btn" type="submit" disabled={!cold.trim() || !!busy}>SAVE COLD ATTEMPT</button>
                    <button className="s-mini-btn" type="button" onClick={() => setColdOpen(false)}>CANCEL</button>
                  </div>
                </form>
              ) : (
                <p className="tv2-note">Passive practice — no cold attempt yet.{' '}
                  <button className="tv2-link" type="button" onClick={() => setColdOpen(true)}>add cold attempt</button></p>
              )
            )}
            {s.mode === 'practice' && s.has_cold_attempt && <p className="tv2-note ok">Cold attempt on file — active practice.</p>}

            <div className="tv2-actions">
              <button className="s-btn tv2-big-btn" type="button" disabled={!!busy}
                onClick={() => act('pause', `/api/sessions/${s.id}/pause`)}>{busy === 'pause' ? 'PAUSING…' : 'PAUSE'}</button>
              <button className="s-btn s-fill tv2-big-btn" type="button" disabled={!!busy} onClick={end}>END</button>
            </div>
          </>
        )}
        {err && <p className="s-err tv2-err">{err}</p>}
        {idleCfg && <p className="tv2-fine">Idle rule: asks every {idleCfg.check_minutes} min; unanswered for {idleCfg.grace_minutes} min → paused, backdated.</p>}
      </div>
    </section>
  )
}
