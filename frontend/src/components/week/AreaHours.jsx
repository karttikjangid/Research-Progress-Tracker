import { hrs, pct } from './fmt'

// HOURS PER AREA — bar = counted hours (stacked learn / practice / recall).
// Measurement only: no targets or pace (owner, 2026-12-03). Bars scale to the
// week's biggest area; the % is that area's share of the week's counted time.
const MODES = [['learn', 'Learn'], ['practice', 'Practice'], ['recall', 'Recall']]

function AreaRow({ a, scale, total }) {
  const w = (m) => `${Math.min(100, (m / scale) * 100)}%`
  const moded = MODES.reduce((s, [k]) => s + (a.by_mode?.[k] || 0), 0)
  const other = Math.max(0, a.minutes - moded) // sessions without a mode (legacy)
  return (
    <div className="wk-area">
      <div className="wk-area-lab dk-osw">{a.label}</div>
      <div className="wk-track" role="img"
        aria-label={`${a.label}: ${hrs(a.minutes)}`}>
        <div className="wk-segs">
          {MODES.map(([k, label]) => a.by_mode?.[k] > 0 && (
            <div key={k} className={`wk-seg ${k}`} style={{ width: w(a.by_mode[k]) }}
              title={`${label}: ${hrs(a.by_mode[k])}`} />
          ))}
          {other > 0 && <div className="wk-seg learn" style={{ width: w(other) }} title={`No mode: ${hrs(other)}`} />}
        </div>
      </div>
      <div className="wk-area-read">
        <span className="wk-num">{hrs(a.minutes)}</span>
        {total > 0 && <span className="wk-dim"> · {pct(a.minutes / total)} of the week</span>}
      </div>
    </div>
  )
}

export default function AreaHours({ data }) {
  const total = data.areas.reduce((s, a) => s + a.minutes, 0)
  const scale = Math.max(60, ...data.areas.map((a) => a.minutes)) * 1.04
  const active = data.active
  const share = active.share
  const behindActive = share != null && share < active.target_share
  return (
    <section className="s-card wk-card wk-hours" aria-labelledby="wk-hours-h">
      <div className="fx jb ac">
        <div id="wk-hours-h" className="dk-osw fs12">HOURS PER AREA</div>
        <div className="wk-legend">
          {MODES.map(([k, label]) => <span key={k}><i className={`wk-sw ${k}`} />{label}</span>)}
        </div>
      </div>
      <div className="wk-areas">
        {data.areas.map((a) => (
          <AreaRow key={a.area} a={a} scale={scale} total={total} />
        ))}
      </div>
      <div className="wk-hint">Only counted time shows here — a session counts once its recall note is written.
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
