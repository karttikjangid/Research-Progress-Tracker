import { useCallback, useEffect, useRef, useState } from 'react'

// Small non-component helpers shared by the Week screen's parts. Everything numeric is
// computed by the server (GET /api/week); these only format it.

const MON = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
const DOW1 = ['S', 'M', 'T', 'W', 'T', 'F', 'S']

const noon = (iso) => new Date(`${iso}T12:00:00`)
const isoOf = (d) =>
  `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`

export const addDays = (iso, n) => { const d = noon(iso); d.setDate(d.getDate() + n); return isoOf(d) }
export const mondayOf = (iso) => { const d = noon(iso); d.setDate(d.getDate() - ((d.getDay() + 6) % 7)); return isoOf(d) }
export const dayMonth = (iso) => { const d = noon(iso); return `${d.getDate()} ${MON[d.getMonth()]}` }
export const dowLetter = (iso) => DOW1[noon(iso).getDay()]
export const dayNum = (iso) => noon(iso).getDate()
export const isWeekend = (iso) => [0, 6].includes(noon(iso).getDay())

// minutes → "6.2h" (one decimal; whole numbers drop the ".0")
export const hrs = (m) => {
  const h = (m || 0) / 60
  const r = Math.round(h * 10) / 10
  return `${Number.isInteger(r) ? r : r.toFixed(1)}h`
}
export const pct = (x) => (x == null ? '—' : `${Math.round(x * 100)}%`)

// The server's errors: a string detail (the app joins pydantic 422 messages
// into one string, prefixed "Value error, "), a list of {msg} if that ever
// changes, and the week-review 409 carries open_checkpoints besides.
export function errText(e) {
  const d = e?.body?.detail
  const clean = (s) => String(s).replace(/(^|; )Value error, /g, '$1')
  if (Array.isArray(d)) return d.map((x) => clean(x.msg || x)).join('; ')
  return clean((typeof d === 'string' && d) || e?.message || 'request failed')
}

// Two-click inline confirm (no dialogs): the first click arms an id for a few
// seconds, a second click on the same id goes through.
export function useArm(ms = 3000) {
  const [armed, setArmed] = useState(null)
  const t = useRef(0)
  useEffect(() => () => clearTimeout(t.current), [])
  const arm = useCallback((id) => {
    clearTimeout(t.current)
    setArmed(id)
    t.current = setTimeout(() => setArmed(null), ms)
  }, [ms])
  const disarm = useCallback(() => { clearTimeout(t.current); setArmed(null) }, [])
  return [armed, arm, disarm]
}

export const STATUSES = [['open', 'OPEN'], ['done', 'DONE'], ['partial', 'PARTIAL'], ['missed', 'MISSED']]

// WEEK MET when done (+ half credit for partial) reaches two thirds of the
// week's checkpoints. Chosen so one miss in a 5-checkpoint week still passes
// but a week of "partial"s doesn't.
export function weekResult(cps) {
  if (!cps.length) return null
  const score = cps.reduce((s, c) => s + (c.status === 'done' ? 1 : c.status === 'partial' ? 0.5 : 0), 0)
  return { met: score >= (2 / 3) * cps.length, score, total: cps.length }
}
