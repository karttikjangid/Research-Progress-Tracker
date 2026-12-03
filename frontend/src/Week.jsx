import { useCallback, useEffect, useRef, useState } from 'react'
import { get } from './api'
import Momentum from './components/Momentum'
import AreaHours from './components/week/AreaHours'
import Checkpoints from './components/week/Checkpoints'
import WeekReview from './components/week/WeekReview'
import HabitGrid from './components/week/HabitGrid'
import MistakeLog from './components/week/MistakeLog'
import PastWeeks from './components/week/PastWeeks'
import { addDays, dayMonth, errText, hrs, isWeekend, mondayOf } from './components/week/fmt'
import './week.css'

// WEEK — this week's hours per area against target and pace, checkpoints, the
// habit grid, the mistake log and the Sunday review, then past weeks and the
// streak heatmap. Everything comes from GET /api/week?start= and is refetched
// after every change; the client never computes hours itself.
export default function Week({ closed, streak }) {
  const [start, setStart] = useState(null) // null = the current week
  const [data, setData] = useState(null)
  const [error, setError] = useState('')
  const [history, setHistory] = useState([])
  const [reviewOpen, setReviewOpen] = useState({}) // week_start → explicit open/closed
  const scrollToReview = useRef(false)

  // Only the latest request may land (a slow fetch for the previous week must
  // not overwrite the week you've just navigated to).
  const seq = useRef(0)
  const load = useCallback(() => {
    const n = ++seq.current
    return get(`/api/week${start ? `?start=${start}` : ''}`)
      .then((d) => { if (n === seq.current) { setData(d); setError('') } })
      .catch((e) => { if (n === seq.current) setError(errText(e)) })
  }, [start])
  useEffect(() => { load() }, [load])
  useEffect(() => { get('/api/history').then(setHistory).catch(() => setHistory([])) }, [])

  useEffect(() => {
    if (data && scrollToReview.current) {
      scrollToReview.current = false
      window.setTimeout(() => document.getElementById('wk-review')?.scrollIntoView({ behavior: 'smooth', block: 'center' }), 60)
    }
  }, [data])

  if (!data) {
    return <div className="wk-screen">{error ? <div className="s-err" role="alert">{error}</div> : <div className="wk-loading">Opening the week file…</div>}</div>
  }

  const curWs = mondayOf(data.today)
  const isCurrent = data.week_start === curWs
  const isPast = data.week_start < curWs
  const goWeek = (ws) => setStart(ws === curWs ? null : ws)
  const prominent = !data.review.done && (
    (isCurrent && isWeekend(data.today)) || (isPast && data.checkpoints.length > 0))
  const open = reviewOpen[data.week_start] ?? prominent
  const toggleReview = () => setReviewOpen((r) => ({ ...r, [data.week_start]: !open }))
  const goPrevReview = () => {
    const prev = data.prev_week.week_start
    setReviewOpen((r) => ({ ...r, [prev]: true }))
    scrollToReview.current = true
    goWeek(prev)
  }
  const onReviewChanged = () => {
    setReviewOpen((r) => ({ ...r, [data.week_start]: true })) // keep the filed notes in view
    return load()
  }

  const total = data.total_minutes
  const behind = data.days_elapsed > 0 && data.days_elapsed < 7 && total < data.pace_total_minutes - 6
  const review = (
    <WeekReview key={data.week_start} data={data} open={open} onToggle={toggleReview} onChanged={onReviewChanged} />
  )

  return (
    <div className="wk-screen">
      <header className="wk-head">
        <div className="fx ac gap12">
          <button type="button" className="wk-arrow" onClick={() => goWeek(addDays(data.week_start, -7))}
            aria-label="Previous week">◂</button>
          <h1 className="wk-title dk-osw">
            WEEK {data.iso_week} <span className="wk-title-dot">·</span> {dayMonth(data.week_start)} – {dayMonth(data.week_end)}
          </h1>
          <button type="button" className="wk-arrow" onClick={() => goWeek(addDays(data.week_start, 7))}
            disabled={data.week_start >= curWs} aria-label="Next week">▸</button>
          {!isCurrent && (
            <button type="button" className="s-mini-btn wk-now" onClick={() => goWeek(curWs)}>BACK TO THIS WEEK</button>
          )}
        </div>
        <div className="wk-total">
          <span className="wk-total-n">{hrs(total)}</span>
          <span className="wk-total-of"> / {hrs(data.target_total_minutes)}</span>
          {data.days_elapsed > 0 && data.days_elapsed < 7 && (
            <span className={`wk-total-pace ${behind ? 'behind' : 'ahead'}`}>
              pace {hrs(data.pace_total_minutes)} by today
            </span>
          )}
        </div>
      </header>
      {error && <div className="s-err wk-err-row" role="alert">{error}</div>}

      <div className="wk-top">
        <AreaHours data={data} onChanged={load} />
        <Checkpoints data={data} onChanged={load} onGoPrevReview={goPrevReview} />
      </div>

      {review}

      <div className="wk-mid">
        <HabitGrid habits={data.habits} today={data.today} />
        <MistakeLog data={data} onChanged={load} />
      </div>

      <div className="wk-bottom">
        <PastWeeks weeks={data.past_weeks} onOpen={goWeek} />
        <Momentum streak={streak} closed={closed} history={history} />
      </div>
    </div>
  )
}
