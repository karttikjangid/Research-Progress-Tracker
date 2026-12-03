import { AREAS, hm } from './lib'

// Five thin bars: counted minutes today vs the daily share of the weekly
// target (target_minutes = weekly hours × 60 ÷ 7, computed server-side).
// Only COUNTED minutes fill a bar — uncounted (no recall) time is called out
// below so it isn't silently lost.
export default function AreaBars({ byArea = {}, total = 0, target = 0, uncounted = 0 }) {
  return (
    <section className="s-card tv2-areas" aria-label="Today by area">
      <div className="fx jb ac">
        <div className="tv2-h">TODAY BY AREA</div>
        <div className="tv2-areas-total"><b>{hm(total)}</b> / {hm(target)}</div>
      </div>
      <div className="tv2-bars">
        {AREAS.map(([k, fallback]) => {
          const a = byArea[k] || { label: fallback, minutes: 0, target_minutes: 0 }
          const pct = a.target_minutes > 0 ? Math.min(100, (a.minutes / a.target_minutes) * 100) : 0
          const hit = a.target_minutes > 0 && a.minutes >= a.target_minutes
          return (
            <div key={k} className="tv2-bar-row">
              <span className="tv2-bar-lab">{a.label}</span>
              <span className="tv2-track" role="progressbar" aria-label={a.label}
                aria-valuemin={0} aria-valuemax={Math.round(a.target_minutes)} aria-valuenow={Math.round(a.minutes)}>
                <span className={`tv2-fill${hit ? ' hit' : ''}`} style={{ width: `${pct}%` }} />
              </span>
              <span className={`tv2-bar-val${hit ? ' hit' : ''}`}>{hm(a.minutes)} / {hm(a.target_minutes)}</span>
            </div>
          )
        })}
      </div>
      {uncounted > 0 && <p className="tv2-note warn">+ {hm(uncounted)} uncounted — waiting on a recall note (see sessions below).</p>}
    </section>
  )
}
