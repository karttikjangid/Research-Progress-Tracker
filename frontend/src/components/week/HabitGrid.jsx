import { dayNum, dowLetter, pct } from './fmt'

// HABIT GRID — five measured habits × seven days. Every mark comes from data
// the app can see (sessions, pauses, reviews, mistakes); nothing is ticked by
// hand. Hover a mark for the reason.
const MARK = { met: '✓', unmet: '✗', 'n/a': '·', future: '' }

function rowPct(days) {
  const cells = days.filter((d) => d.status === 'met' || d.status === 'unmet')
  return cells.length ? cells.filter((d) => d.status === 'met').length / cells.length : null
}

export default function HabitGrid({ habits, today }) {
  return (
    <section className="s-card wk-card wk-habits" aria-labelledby="wk-habits-h">
      <div className="fx jb ac">
        <div id="wk-habits-h" className="dk-osw fs12">HABITS</div>
        <div className="wk-dim fs12">week {pct(habits.pct)} of required marks met</div>
      </div>
      <table className="wk-grid">
        <thead>
          <tr>
            <th className="wk-grid-lab" scope="col"><span className="sr-only">Habit</span></th>
            {habits.dates.map((d) => (
              <th key={d} scope="col" className={d === today ? 'today' : ''}>
                {dowLetter(d)}<span className="wk-grid-dn">{dayNum(d)}</span>
              </th>
            ))}
            <th scope="col" className="wk-grid-pct">%</th>
          </tr>
        </thead>
        <tbody>
          {habits.rows.map((r) => {
            const p = r.required ? rowPct(r.days) : null
            return (
              <tr key={r.key}>
                <th scope="row" className="wk-grid-lab">{r.label}</th>
                {r.days.map((d) => {
                  const info = d.status === 'info'
                  const mark = info ? (d.detail.match(/\d+/)?.[0] ?? '·') : MARK[d.status] ?? ''
                  return (
                    <td key={d.date} className={`wk-hc ${info ? 'info' : d.status.replace('/', '')}${d.date === today ? ' today' : ''}`}
                      title={d.status === 'future' ? '' : `${d.date}: ${d.detail || d.status}`}>
                      {d.status !== 'future' && mark}
                    </td>
                  )
                })}
                <td className="wk-grid-pct">{r.required ? pct(p) : ''}</td>
              </tr>
            )
          })}
        </tbody>
      </table>
      <div className="wk-hint">✓ met · ✗ missed · · not applicable that day · numbers = mistakes logged</div>
    </section>
  )
}
