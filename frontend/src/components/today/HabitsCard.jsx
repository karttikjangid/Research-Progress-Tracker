// Today's five measured habits (payload.habits) — nothing here is clickable;
// every mark is computed by the server from sessions, pauses, reviews and the
// mistake log. A rotated CLEAN DAY stamp lands when clean_day.provisional is
// true; until then a quiet "n/4" says how close the day is.
const MARK = {
  met: { glyph: '✓', cls: 'met', sr: 'met' },
  unmet: { glyph: '✗', cls: 'unmet', sr: 'not yet' },
  'n/a': { glyph: '–', cls: 'na', sr: 'not applicable' },
  info: { glyph: 'i', cls: 'info', sr: 'info' },
}

export default function HabitsCard({ habits = [], clean }) {
  const conds = clean?.conditions || []
  const metN = conds.filter((c) => c.met).length
  const isClean = !!clean?.provisional
  return (
    <section className="s-card tv2-habits" aria-label="Today's habits">
      <div className="fx jb ac">
        <div className="tv2-h">TODAY’S HABITS</div>
        {!isClean && conds.length > 0 && (
          <div className="tv2-clean-n" title={conds.filter((c) => !c.met).map((c) => `✗ ${c.label} — ${c.detail}`).join('\n')}>
            clean day {metN}/{conds.length}
          </div>
        )}
      </div>
      {isClean && <div className="s-bigstamp struck tv2-clean-stamp" aria-label="Clean day">CLEAN DAY</div>}
      <ul className="tv2-hlist">
        {habits.map((h) => {
          const m = MARK[h.status] || MARK.info
          return (
            <li key={h.key} className={`tv2-hrow ${m.cls}`}>
              <span className={`tv2-mark ${m.cls}`} aria-label={m.sr}>{m.glyph}</span>
              <span className="tv2-hlabel">{h.label}{h.required === false && <span className="s-muted"> · weekly</span>}</span>
              <span className="tv2-hdetail">{h.detail}</span>
            </li>
          )
        })}
      </ul>
      {!isClean && clean?.grace_available === false && <p className="tv2-fine">Grace token already used this week.</p>}
    </section>
  )
}
