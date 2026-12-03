import { useCallback, useEffect, useRef, useState } from 'react'
import { get } from './api'
import { shortDate } from './format'
import TimerCard from './components/today/TimerCard'
import HabitsCard from './components/today/HabitsCard'
import AreaBars from './components/today/AreaBars'
import SessionList from './components/today/SessionList'
import EndOfDay from './components/today/EndOfDay'
import ReviewCenter from './components/ReviewCenter'
import { errMsg, hm } from './components/today/lib'
import './today-v2.css'

// Step 2a (REDESIGN_PLAN.md "TODAY, top to bottom"). One call — GET /api/today —
// feeds the whole screen. It is refetched after every mutation, every 15 s
// while a session is open (so the server's lazy idle rule is reflected), and
// whenever the tab regains focus (closed-laptop / other-tab recovery).
export default function TodayV2({ closed, onStreakChange, refreshToken = 0 }) {
  const [data, setData] = useState(null)
  const [fetchedAt, setFetchedAt] = useState(0)
  const [err, setErr] = useState('')

  // Sequence guard: a slow 15-s poll that resolves after a PAUSE/END refetch
  // must not overwrite the newer state with the older one.
  const seq = useRef(0)
  const load = useCallback(() => {
    const n = ++seq.current
    return get('/api/today')
      .then((d) => { if (n !== seq.current) return; setData(d); setFetchedAt(Date.now()); setErr('') })
      .catch((e) => { if (n === seq.current) setErr(errMsg(e)) })
  }, [])
  const refresh = useCallback(() => { load(); onStreakChange?.() }, [load, onStreakChange])

  // refreshToken: bumped by App when the close-of-day dialog changed state
  // (e.g. ended the running session) so Today never shows a stale timer.
  useEffect(() => { load() }, [load, refreshToken])

  const open = !!data?.current
  useEffect(() => {
    if (!open) return undefined
    const id = window.setInterval(load, 15000)
    return () => window.clearInterval(id)
  }, [open, load])

  useEffect(() => {
    const onVisible = () => { if (document.visibilityState === 'visible') load() }
    document.addEventListener('visibilitychange', onVisible)
    window.addEventListener('focus', onVisible)
    return () => {
      document.removeEventListener('visibilitychange', onVisible)
      window.removeEventListener('focus', onVisible)
    }
  }, [load])

  if (!data) {
    return (
      <div className="tv2">
        {err ? <p className="s-err">Couldn’t load today: {err} <button className="s-mini-btn" type="button" onClick={load}>RETRY</button></p>
          : <p className="tv2-loading">Opening today’s file…</p>}
      </div>
    )
  }

  const last = data.sessions.filter((s) => s.area).at(-1)
  const streakN = data.streak?.current_streak ?? 0
  return (
    <div className="tv2">
      <div className="tv2-head">
        <span>{shortDate(data.date)}</span><span className="tv2-dot">·</span>
        <span>WEEK {data.iso_week}</span><span className="tv2-dot">·</span>
        <span><b>{hm(data.total_minutes)}</b> today</span><span className="tv2-dot">·</span>
        <span className="tv2-streak" title={`Clean-day streak (best ${data.streak?.longest_streak ?? 0})`}>🔥 {streakN}</span>
        {closed && <span className="tv2-closed">file closed — new sessions still log, today’s verdict is filed</span>}
        {err && <span className="tv2-stale" title={err}>offline — showing last data</span>}
      </div>

      <div className="tv2-grid">
        <TimerCard current={data.current} fetchedAt={fetchedAt} idleCfg={data.idle} onChange={refresh}
          defaults={last ? { area: last.area, mode: last.mode } : null} />
        <div className="tv2-side">
          <HabitsCard habits={data.habits} clean={data.clean_day} />
          <AreaBars byArea={data.by_area} total={data.total_minutes}
            uncounted={data.uncounted_minutes} />
        </div>
      </div>

      <div className={`tv2-lower${data.reviews_due > 0 ? ' with-reviews' : ''}`}>
        <SessionList sessions={data.sessions} pending={data.pending_recall || []} minChars={data.idle?.min_recall_chars} onChange={refresh} />
        {data.reviews_due > 0 && (
          <div id="learning-reviews" className="tv2-reviews">
            <ReviewCenter onChange={refresh} />
          </div>
        )}
      </div>

      <EndOfDay closed={closed} />
    </div>
  )
}
