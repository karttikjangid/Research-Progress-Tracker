// Shared constants + presentation helpers for the Today screen (step 2a).
// No components live here, so react-refresh's only-export-components rule
// stays quiet. All authoritative numbers (working seconds, counted, habits)
// come from GET /api/today; these only format and tick them.

export const AREAS = [
  ['dsa', 'DSA'],
  ['research', 'Research'],
  ['ml_theory', 'ML theory'],
  ['core_cs', 'Core CS/LLD'],
  ['ml_systems', 'ML systems'],
]

export const MODES = [
  ['learn', 'Learn', 'read · watch · take notes'],
  ['practice', 'Practice', 'solve · build · attempt first'],
  ['recall', 'Recall', 'from memory, no notes'],
]

export const areaLabel = (key) => AREAS.find(([k]) => k === key)?.[1] || 'Unassigned'
export const modeLabel = (key) => MODES.find(([k]) => k === key)?.[1] || '—'

const pad = (n) => String(n).padStart(2, '0')

// seconds → "mm:ss", minutes unbounded ("72:05") so the big clock never
// changes shape mid-session.
export function mmss(sec) {
  const s = Math.max(0, Math.floor(sec || 0))
  return `${pad(Math.floor(s / 60))}:${pad(s % 60)}`
}

// minutes → "2h 10m" / "45m" / "<1m" / "0m"
export function hm(minutes) {
  if (minutes > 0 && minutes < 0.5) return '<1m'
  const m = Math.max(0, Math.round(minutes || 0))
  const h = Math.floor(m / 60)
  return h ? `${h}h ${pad(m % 60)}m` : `${m}m`
}

// ISO timestamp (server UTC, offset included) → local "14:05"
export function hhmm(iso) {
  if (!iso) return ''
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return ''
  return `${pad(d.getHours())}:${pad(d.getMinutes())}`
}

export const msOf = (iso) => (iso ? new Date(iso).getTime() : NaN)

// FastAPI 422s carry detail as an array of {msg}; api.js would surface that as
// "[object Object]", so flatten it here.
export function errMsg(e) {
  const d = e?.body?.detail
  if (Array.isArray(d)) return d.map((x) => String(x.msg || '').replace(/^Value error, /, '')).join('; ')
  return e?.message || 'Something went wrong'
}

// Soft two-note chime for the "Still working?" check. WebAudio, no assets;
// silently does nothing if audio is blocked (autoplay policy) or unsupported.
export function chime() {
  try {
    const Ctx = window.AudioContext || window.webkitAudioContext
    if (!Ctx) return
    const ctx = new Ctx()
    const t0 = ctx.currentTime
    ;[[660, 0], [880, 0.22]].forEach(([freq, at]) => {
      const osc = ctx.createOscillator()
      const gain = ctx.createGain()
      osc.type = 'sine'
      osc.frequency.value = freq
      gain.gain.setValueAtTime(0.0001, t0 + at)
      gain.gain.exponentialRampToValueAtTime(0.18, t0 + at + 0.03)
      gain.gain.exponentialRampToValueAtTime(0.0001, t0 + at + 0.6)
      osc.connect(gain).connect(ctx.destination)
      osc.start(t0 + at)
      osc.stop(t0 + at + 0.65)
    })
    window.setTimeout(() => ctx.close().catch(() => {}), 1200)
  } catch {
    /* audio is a nicety, never an error */
  }
}
