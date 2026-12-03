import { put } from '../../api'
import InlineEdit from './InlineEdit'
import { hrs, pct } from './fmt'

// HOURS PER AREA — bar = counted hours (stacked learn / practice / recall),
// tick = weekly target, ▼ = pace (where you should be by today). One plain
// sentence per row says whether you're behind or ahead.
const MODES = [['learn', 'Learn'], ['practice', 'Practice'], ['recall', 'Recall']]
const ON_PACE_MIN = 6 // within 0.1h of pace reads as "on pace"

function paceRead(a, daysElapsed) {
  if (daysElapsed === 0) return { text: 'week not started', tone: '' }
  const diff = a.minutes - a.pace_minutes
  const done = daysElapsed === 7
  if (done) {
    if (a.target_minutes === 0) return { text: 'no target', tone: '' }
    return diff >= 0 ? { text: 'target met', tone: 'ahead' } : { text: `${hrs(-diff)} short`, tone: 'behind' }
  }
  if (Math.abs(diff) < ON_PACE_MIN) return { text: 'on pace', tone: 'ahead' }
  return diff < 0
    ? { text: `${hrs(-diff)} behind pace`, tone: 'behind' }
    : { text: `${hrs(diff)} ahead of pace`, tone: 'ahead' }
}

function AreaRow({ a, scale, daysElapsed, onChanged }) {
  const w = (m) => `${Math.min(100, (m / scale) * 100)}%`
  const moded = MODES.reduce((s, [k]) => s + (a.by_mode?.[k] || 0), 0)
  const other = Math.max(0, a.minutes - moded) // sessions without a mode (legacy)
  const read = paceRead(a, daysElapsed)
  const saveTarget = (v) => {
    const n = Number(v)
    if (v === '' || Number.isNaN(n)) return Promise.reject(new Error('enter a number of hours'))
    return put(`/api/targets/${a.area}`, { hours: n }).then(onChanged)
  }
  const showPace = daysElapsed > 0 && daysElapsed < 7
  return (
    <div className="wk-area">
      <div className="wk-area-lab dk-osw">{a.label}</div>
      <div className="wk-track" role="img"
        aria-label={`${a.label}: ${hrs(a.minutes)} of ${a.target_hours}h target`}>
        <div className="wk-segs">
          {MODES.map(([k, label]) => a.by_mode?.[k] > 0 && (
            <div key={k} className={`wk-seg ${k}`} style={{ width: w(a.by_mode[k]) }}
              title={`${label}: ${hrs(a.by_mode[k])}`} />
          ))}
          {other > 0 && <div className="wk-seg learn" style={{ width: w(other) }} title={`No mode: ${hrs(other)}`} />}
        </div>
        {a.target_minutes > 0 && <div className="wk-tick" style={{ left: w(a.target_minutes) }} title={`target ${a.target_hours}h`} />}
        {showPace && a.pace_minutes > 0 && (
          <div className="wk-pace" style={{ left: w(a.pace_minutes) }}
            title={`should be at ${hrs(a.pace_minutes)} by today`} />
        )}
      </div>
      <div className="wk-area-read">
        <span className="wk-num">{hrs(a.minutes)}</span>
        <span className="wk-slash"> / </span>
        <InlineEdit value={String(a.target_hours)} type="number" width={64}
          label={`${a.label} weekly target (hours)`} className="wk-target"
          display={`${a.target_hours}h`} onSave={saveTarget} />
        <span className={`wk-pace-read ${read.tone}`}> · {read.text}</span>
      </div>
    </div>
  )
}

export default function AreaHours({ data, onChanged }) {
  const scale = Math.max(60, ...data.areas.map((a) => Math.max(a.target_minutes, a.minutes))) * 1.04
  const active = data.active
  const share = active.share
  const behindActive = share != null && share < active.target_share
  return (
    <section className="s-card wk-card wk-hours" aria-labelledby="wk-hours-h">
      <div className="fx jb ac">
        <div id="wk-hours-h" className="dk-osw fs12">HOURS PER AREA</div>
        <div className="wk-legend">
          {MODES.map(([k, label]) => <span key={k}><i className={`wk-sw ${k}`} />{label}</span>)}
          <span><i className="wk-sw tick" />target</span>
          {data.days_elapsed > 0 && data.days_elapsed < 7 && <span><i className="wk-sw pace" />pace</span>}
        </div>
      </div>
      <div className="wk-areas">
        {data.areas.map((a) => (
          <AreaRow key={a.area} a={a} scale={scale} daysElapsed={data.days_elapsed} onChanged={onChanged} />
        ))}
      </div>
      <div className="wk-hint">Click a target to change it. Only counted time shows here — a session counts once its recall note is written.
        {data.uncounted_minutes > 0 && <b className="wk-uncounted"> {hrs(data.uncounted_minutes)} is waiting for a recall note.</b>}
      </div>

      <div className="wk-active">
        <div className="fx jb ac">
          <div className="dk-osw fs12">ACTIVE SHARE</div>
          <div className={`wk-active-read ${share == null ? '' : behindActive ? 'behind' : 'ahead'}`}>
            {share == null ? 'no counted time yet' : `${pct(share)} active`}
            <span className="wk-dim"> · target {pct(active.target_share)}</span>
          </div>
        </div>
        <div className="wk-share" role="img" aria-label={`Active share ${pct(share)}, target ${pct(active.target_share)}`}>
          <div className="wk-share-fill" style={{ width: `${(share || 0) * 100}%` }} />
          <div className="wk-share-line" style={{ left: `${active.target_share * 100}%` }} />
        </div>
        <div className="wk-hint">Active = practice + recall time. Practice without a cold attempt (your own guess before any solution) counts as passive, like learn.</div>
      </div>
    </section>
  )
}
