import { useEffect, useRef, useState } from 'react'
import { postForm } from '../../api'
import { errMsg, mmss } from './lib'

// The from-memory recall box with a live counter against the server's minimum
// (idle.min_recall_chars, 60). Used by the end-of-session sheet and inline in
// the session list for "uncounted — add recall". SAVE stays disabled until the
// trimmed text reaches the minimum; the counter says how far off it is.
//
// Step 4: a mic button dictates into the box. Speech → POST /api/transcribe →
// the text is APPENDED to whatever is typed, for editing before SAVE. The
// audio is never kept server-side. Typing is never blocked by any mic state.
export default function RecallForm({ minChars = 60, busy = false, error = '', onSave, saveLabel = 'SAVE RECALL', secondary = null, autoFocus = false, rows = 5 }) {
  const [text, setText] = useState('')
  const [micBusy, setMicBusy] = useState(false) // recording or transcribing
  const taRef = useRef(null)
  const n = text.trim().length
  const ok = n >= minChars
  const submit = (e) => {
    e.preventDefault()
    if (!ok || busy || micBusy) return
    onSave(text.trim())
  }
  const append = (spoken) => {
    setText((t) => (t.trim() ? `${t.replace(/\s+$/, '')} ${spoken}` : spoken))
    window.setTimeout(() => {
      const ta = taRef.current
      if (ta) { ta.focus(); ta.setSelectionRange(ta.value.length, ta.value.length); ta.scrollTop = ta.scrollHeight }
    }, 0)
  }
  return (
    <form className="tv2-recall" onSubmit={submit}>
      <textarea ref={taRef} className="s-ta tv2-recall-ta" rows={rows} value={text} autoFocus={autoFocus}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => { if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') submit(e) }}
        placeholder="No notes, no scrolling back. The key idea, why it works, where you'd use it, what tripped you up. Or press SPEAK and say it."
        aria-label="Recall, from memory" />
      <Dictate onText={append} onBusy={setMicBusy} />
      <div className="tv2-recall-foot">
        <span className={`tv2-count${ok ? ' ok' : ''}`} aria-live="polite">
          {ok ? `${n} chars ✓` : `${n} / ${minChars} — ${minChars - n} more to count`}
        </span>
        <span className="fx ac gap8">
          {secondary}
          <button className="s-btn s-fill tv2-btn-sm" type="submit" disabled={!ok || busy || micBusy}
            title={micBusy ? 'Finish dictating first' : undefined}>
            {busy ? 'SAVING…' : saveLabel}
          </button>
        </span>
      </div>
      {error && <p className="s-err tv2-err">{error}</p>}
    </form>
  )
}

const MAX_SEC = 180 // server caps at ~3 min; stop ourselves first
const MIN_SEC = 3

// Mic → MediaRecorder (webm/opus) → upload. States: idle · rec · sending.
// Too-short clips are rejected client-side (no upload). Any server/mic failure
// shows one quiet line and leaves the textarea fully usable.
function Dictate({ onText, onBusy }) {
  const [state, setState] = useState('idle')
  const [elapsed, setElapsed] = useState(0)
  const [msg, setMsg] = useState('')
  const rec = useRef(null) // { recorder, stream, chunks, t0, timer, cancelled }

  useEffect(() => { onBusy?.(state !== 'idle') }, [state, onBusy])
  // Unmount mid-recording (sheet closed, row collapsed): release the mic.
  useEffect(() => () => {
    const r = rec.current
    if (!r) return
    r.cancelled = true
    window.clearInterval(r.timer)
    try { if (r.recorder.state !== 'inactive') r.recorder.stop() } catch { /* already stopped */ }
    r.stream.getTracks().forEach((t) => t.stop())
  }, [])

  const upload = (blob, secs) => {
    setState('sending')
    const fd = new FormData()
    fd.append('file', blob, 'dictation.webm')
    postForm('/api/transcribe', fd)
      .then((r) => {
        const t = (r.text || '').trim()
        if (t) { onText(t); setMsg('') } else setMsg('Heard no speech — try again, or type it.')
      })
      .catch((e) => setMsg(e.status === 503 ? 'Transcription unavailable — type it instead.'
        : `${errMsg(e)} (${Math.round(secs)}s clip)`))
      .finally(() => setState('idle'))
  }

  const start = async () => {
    setMsg('')
    if (!navigator.mediaDevices?.getUserMedia || typeof window.MediaRecorder === 'undefined') {
      setMsg('No microphone available here — type it instead.')
      return
    }
    let stream
    try { stream = await navigator.mediaDevices.getUserMedia({ audio: true }) } catch {
      setMsg('Microphone blocked or missing — type it instead.')
      return
    }
    const mime = window.MediaRecorder.isTypeSupported?.('audio/webm;codecs=opus') ? 'audio/webm;codecs=opus' : ''
    let recorder
    try { recorder = new window.MediaRecorder(stream, mime ? { mimeType: mime } : undefined) } catch {
      stream.getTracks().forEach((t) => t.stop())
      setMsg('This browser can’t record audio — type it instead.')
      return
    }
    const r = { recorder, stream, chunks: [], t0: Date.now(), timer: 0, cancelled: false }
    rec.current = r
    recorder.ondataavailable = (e) => { if (e.data?.size) r.chunks.push(e.data) }
    recorder.onstop = () => {
      window.clearInterval(r.timer)
      stream.getTracks().forEach((t) => t.stop())
      rec.current = null
      if (r.cancelled) return
      const secs = (Date.now() - r.t0) / 1000
      if (secs < MIN_SEC) {
        setState('idle')
        setMsg(`Too short — speak for at least ${MIN_SEC} seconds.`)
        return
      }
      upload(new Blob(r.chunks, { type: recorder.mimeType || 'audio/webm' }), secs)
    }
    recorder.start(1000)
    setElapsed(0)
    setState('rec')
    r.timer = window.setInterval(() => {
      const secs = (Date.now() - r.t0) / 1000
      setElapsed(secs)
      if (secs >= MAX_SEC && recorder.state === 'recording') recorder.stop()
    }, 250)
  }
  const stop = () => {
    const r = rec.current
    if (r && r.recorder.state === 'recording') r.recorder.stop()
  }
  const cancel = () => {
    const r = rec.current
    if (!r) return
    r.cancelled = true
    if (r.recorder.state === 'recording') r.recorder.stop()
    setState('idle')
  }

  return (
    <div className="tv2-mic" aria-live="polite">
      {state === 'idle' && (
        <button className="s-mini-btn tv2-mic-btn" type="button" onClick={start} title="Dictate your recall (up to 3 min); the text lands here for you to edit">
          <span className="tv2-mic-ico" aria-hidden="true" /> SPEAK
        </button>
      )}
      {state === 'rec' && (
        <>
          <span className="tv2-mic-live" role="status">
            <span className="s-recdot" aria-hidden="true" />
            REC {mmss(elapsed)} <span className="tv2-mic-max">/ {mmss(MAX_SEC)}</span>
          </span>
          <button className="s-mini-btn dk-f tv2-mic-stop" type="button" onClick={stop}>■ STOP</button>
          <button className="tv2-link tv2-mic-cancel" type="button" onClick={cancel}>discard</button>
        </>
      )}
      {state === 'sending' && <span className="tv2-mic-live">TRANSCRIBING…</span>}
      {msg && <span className="tv2-mic-msg">{msg}</span>}
    </div>
  )
}
