import { AREAS, hm } from './lib'

// Five thin bars: counted minutes today per area. No targets (owner,
// 2026-12-03: "there is no max time — I just want to measure what I give to
// each"). Bars scale to the day's biggest area; time only — the share-of-total
// % lives on Week (owner, 2026-12-03). Uncounted time is called out below.
export default function AreaBars({ byArea = {}, total = 0, uncounted = 0 }) {
  const max = Math.max(0, ...AREAS.map(([k]) => byArea[k]?.minutes || 0))
  return (
    <section className="s-card tv2-areas" aria-label="Today by area">
      <div className="fx jb ac">
        <div className="tv2-h">TODAY BY AREA</div>
        <div className="tv2-areas-total"><b>{hm(total)}</b> counted</div>
      </div>
      <div className="tv2-bars">
        {AREAS.map(([k, fallback]) => {
          const a = byArea[k] || { label: fallback, minutes: 0 }
          const pct = max > 0 ? (a.minutes / max) * 100 : 0
          return (
            <div key={k} className="tv2-bar-row">
              <span className="tv2-bar-lab">{a.label}</span>
              <span className="tv2-track" role="img" aria-label={`${a.label}: ${hm(a.minutes)}`}>
                <span className="tv2-fill" style={{ width: `${pct}%` }} />
              </span>
              <span className="tv2-bar-val">{hm(a.minutes)}</span>
            </div>
          )
        })}
      </div>
      {uncounted > 0 && <p className="tv2-note warn">+ {hm(uncounted)} uncounted — waiting on a recall note (see sessions below).</p>}
    </section>
  )
}
