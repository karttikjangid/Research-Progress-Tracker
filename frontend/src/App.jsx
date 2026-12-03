import { useCallback, useEffect, useState } from 'react'
import { AnimatePresence, motion } from 'framer-motion'
import { get, post } from './api'
import { headerDate } from './format'
import { hm } from './components/today/lib'
import TodayV2 from './TodayV2'
import Week from './Week'
import Record from './Record'
import Archive from './Archive'
import CloseFileModal from './components/CloseFileModal'

// 2026-12-03 redesign: Today/Week are the daily screens; Record stays as an
// optional tool; the pre-redesign screens live under Archive, untouched.
const SCREENS = { today: TodayV2, week: Week, record: Record, archive: Archive }
const TABS = [['today', 'TODAY'], ['week', 'WEEK'], ['record', 'RECORD'], ['archive', 'ARCHIVE']]

// PHASE 2 — the Evidence File shell, wired. Week theme and streak come from the
// backend; CLOSE THE FILE runs the real day-close. Wordmark renamed from the
// export's literal "SENTINEL" to the actual product name (see DESIGN_NOTES.md
// deviation #1 — this was flagged as a one-line change pending confirmation;
// decided here since every other doc calls the product Gatekeeper).
export default function App() {
  const [screen, setScreen] = useState('today')
  const [streak, setStreak] = useState(null)
  const [closed, setClosed] = useState(false)
  const [modal, setModal] = useState(false)
  const [refreshToken, setRefreshToken] = useState(0) // see TodayV2
  const closeModal = () => { setModal(false); setRefreshToken((n) => n + 1) }

  // closed_today is backend truth (today's day_log row exists) — without
  // this, `closed` only ever flipped true from a live confirm-close click in
  // this same session and reverted to false on every reload, even though the
  // day was genuinely already closed.
  const loadStreak = useCallback(() => {
    get('/api/streak').then((d) => { setStreak(d); setClosed(!!d.closed_today) }).catch(() => setStreak(null))
  }, [])
  useEffect(() => { loadStreak() }, [loadStreak, screen])

  const Active = SCREENS[screen]
  const goToToday = (anchor) => {
    closeModal()
    setScreen('today')
    window.setTimeout(() => {
      const el = document.getElementById(anchor)
      // End of day is collapsed by default — open it so the reflection form is there.
      if (anchor === 'end-of-day') el?.querySelector('.tv2-eod-toggle[aria-expanded="false"]')?.click()
      el?.scrollIntoView({ behavior: 'smooth', block: 'center' })
    }, 250)
  }

  return (
    <>
    <div className="s-margin-col left" aria-hidden="true"><span>Positive mind</span></div>
    <div className="s-margin-col right" aria-hidden="true"><span>If you can dream it you can do it</span></div>
    <div className="s-app">
      <div className="fx jb ac">
        <div className="dk-osw fs14">GATEKEEPER — EVIDENCE FILE</div>
        <div className="s-tabs">
          {TABS.map(([key, label]) => (
            <button key={key} className={`s-tab${screen === key ? ' on' : ''}`}
              onClick={() => setScreen(key)} type="button">{label}</button>
          ))}
        </div>
        <div className="fx ac gap16">
          <span className="fs13" style={{ opacity: .6 }}>{headerDate()}</span>
          {closed
            ? <span className="dk-osw fs12" style={{ color: '#d9a49e' }}>FILE CLOSED</span>
            : <button className="s-btn s-btn-lt" onClick={() => setModal(true)} type="button">CLOSE THE FILE</button>}
        </div>
      </div>

      <AnimatePresence mode="wait">
        <motion.div key={screen}
          initial={{ opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, y: -8 }}
          transition={{ duration: .2, ease: 'easeOut' }}>
          <Active closed={closed} streak={streak} onStreakChange={loadStreak} refreshToken={refreshToken} />
        </motion.div>
      </AnimatePresence>

      <AnimatePresence>
        {modal && (
          <CloseFileController key="closefile"
            closed={closed}
            onClosed={() => { setClosed(true); loadStreak() }}
            onDismiss={closeModal}
            onNavigate={goToToday}
          />
        )}
      </AnimatePresence>
    </div>
    </>
  )
}

// Close of day (step 4 rewrite, 2026-12-03). Built from GET /api/today: counted
// counted time (no target), the four clean-day conditions, and the loose ends that would
// change the verdict — each with a direct fix. Then POST /api/day/close.
// Old gated exhibits/carry-forward no longer appear here (Archive → Old Today).
function CloseFileController({ closed, onClosed, onDismiss, onNavigate }) {
  const [day, setDay] = useState(null)
  const [result, setResult] = useState(null) // day/close response
  const [err, setErr] = useState('')
  const [working, setWorking] = useState('')

  const load = useCallback(() => get('/api/today').then(setDay).catch((e) => setErr(e.message)), [])
  useEffect(() => { load() }, [load])

  const running = day?.current || null
  const uncounted = (day?.sessions || []).filter((s) => !s.running && !s.counted && s.area && !s.aborted)
  const clean = day?.clean_day
  const streakN = day?.streak?.current_streak ?? 0
  const missing = (clean?.conditions || []).filter((c) => !c.met)
  const hadSessions = (day?.sessions || []).length > 0

  const endRunning = () => {
    if (!running) return
    setWorking('session'); setErr('')
    post(`/api/sessions/${running.id}/end`)
      .then(load)
      .catch((e) => setErr(e.message))
      .finally(() => setWorking(''))
  }

  const warnings = [
    running && `A session is still ${running.paused ? 'paused' : 'running'} (${hm(running.working_minutes)} so far). Closing won't count it. If you END it here it stays uncounted until you add its recall.`,
    uncounted.length > 0 && `${uncounted.length} session${uncounted.length === 1 ? '' : 's'} uncounted (${hm(uncounted.reduce((a, s) => a + s.working_minutes, 0))}) — no recall note yet.`,
    day?.reviews_due > 0 && `${day.reviews_due} review${day.reviews_due === 1 ? '' : 's'} due — the queue isn't clear.`,
    day && hadSessions && !day.reflection_written && 'No end-of-day reflection written. The file will read TASTELOG MISSING.',
  ].filter(Boolean)

  const resolveActions = [
    running && { label: 'END SESSION', busy: working === 'session', onClick: endRunning },
    uncounted.length > 0 && { label: 'ADD RECALL', onClick: () => onNavigate('todays-sessions') },
    day?.reviews_due > 0 && { label: `DO ${day.reviews_due} REVIEW${day.reviews_due === 1 ? '' : 'S'}`, onClick: () => onNavigate('learning-reviews') },
    day && hadSessions && !day.reflection_written && { label: 'WRITE REFLECTION', onClick: () => onNavigate('end-of-day') },
  ].filter(Boolean)

  let consequence = ''
  if (clean?.provisional) {
    consequence = `Clean day. Closing files it and the streak goes to ${streakN + 1}.`
  } else if (clean) {
    const why = missing.map((c) => c.label.toLowerCase()).join('; ')
    consequence = clean.grace_available
      ? `Not a clean day (missing: ${why}). Closing now spends this week's grace day — the streak holds at ${streakN}.`
      : `Not a clean day (missing: ${why}). This week's grace day is already spent, so closing now breaks the streak: ${streakN} → 0.`
  }

  const summary = day && (
    <div className="tv2-close-sum">
      <div className="tv2-close-total">
        <span>COUNTED TODAY</span>
        <span><b>{hm(day.total_minutes)}</b></span>
      </div>
      {clean.conditions.map((c) => (
        <div className={`tv2-close-cond${c.met ? ' met' : ''}`} key={c.key}>
          <span className="mk" aria-label={c.met ? 'met' : 'not met'}>{c.met ? '✓' : '✗'}</span>
          <span>{c.label}</span>
          <span className="dt">{c.detail}</span>
        </div>
      ))}
      <p className={`tv2-close-verdict ${clean.provisional ? 'ok' : 'no'}`}>
        {clean.provisional ? 'CLEAN DAY — 4 / 4' : `NOT CLEAN — ${clean.conditions.length - missing.length} / ${clean.conditions.length}`}
      </p>
    </div>
  )

  const closedNote = result
    ? `${result.summary_line}<br>${result.already_closed ? 'Already closed earlier today.' : (result.pinged ? 'Filed and pinged.' : 'Filed to the local log.')} The ledger reopens at 00:00.`
    : 'The ledger reopens at 00:00.'

  const confirmClose = () => {
    post('/api/day/close').then((r) => { setResult(r); onClosed() }).catch((e) => setErr(e.message))
  }

  return (
    <CloseFileModal
      closed={closed || !!result}
      loading={!day && !err}
      error={err}
      summary={summary}
      warnings={warnings}
      resolveActions={resolveActions}
      consequence={consequence}
      closedNote={closedNote}
      onKeepWorking={onDismiss}
      onConfirmClose={confirmClose}
      onDone={onDismiss}
    />
  )
}
