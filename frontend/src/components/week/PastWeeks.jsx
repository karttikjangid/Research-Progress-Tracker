import { isoWeekNumber } from '../../format'
import { dayMonth, pct } from './fmt'

// PAST WEEKS — the eight weeks before the one on screen. A row opens that week.
export default function PastWeeks({ weeks, onOpen }) {
  return (
    <section className="s-card wk-card wk-past" aria-labelledby="wk-past-h">
      <div id="wk-past-h" className="dk-osw fs12">PAST WEEKS</div>
      <table className="wk-past-t">
        <thead>
          <tr><th scope="col">Week</th><th scope="col">Hours</th><th scope="col">Active</th>
            <th scope="col">Checkpoints</th><th scope="col">Habits</th></tr>
        </thead>
        <tbody>
          {weeks.map((w) => (
            <tr key={w.week_start} tabIndex={0} role="link" aria-label={`Open week of ${dayMonth(w.week_start)}`}
              onClick={() => onOpen(w.week_start)}
              onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onOpen(w.week_start) } }}>
              <td><b>W{isoWeekNumber(w.week_start)}</b> <span className="wk-dim">{dayMonth(w.week_start)}</span></td>
              <td>{w.hours ? `${w.hours.toFixed(1)}h` : '—'}</td>
              <td>{pct(w.active_pct)}</td>
              <td>{w.checkpoints_total ? `${w.checkpoints_met}/${w.checkpoints_total}` : '—'}</td>
              <td>{pct(w.habit_pct)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  )
}
