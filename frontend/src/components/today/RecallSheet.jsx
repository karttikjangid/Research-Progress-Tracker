import { useEffect, useState } from 'react'
import { motion } from 'framer-motion'
import { post } from '../../api'
import RecallForm from './RecallForm'
import { QuizButton, QuizView } from './Quiz'
import { areaLabel, errMsg, hm, modeLabel } from './lib'

// END opens this sheet. The session is NOT ended on click: ending happens on
// SAVE (POST /end with {recall}, one call — counted immediately) or on LATER
// (POST /end, no recall — the session stays grey/uncounted until a recall is
// added from the session list). KEEP WORKING backs out, so a mis-click on END
// costs nothing. mode="recall" is the same sheet for an already-ended session
// (the 409 → END path ends first, then lands here).
export default function RecallSheet({ session, mode = 'end', minChars = 60, onClose, onDone }) {
  const [busy, setBusy] = useState('')
  const [err, setErr] = useState('')
  const [result, setResult] = useState(null)

  useEffect(() => {
    const onKey = (e) => {
      if (e.key !== 'Escape' || busy) return
      if (result) onDone(); else onClose()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [busy, result, onClose, onDone])

  // After a counted save, show the stamp briefly, then get out of the way —
  // unless the user reaches for QUIZ ME (hover/focus on the done panel or a
  // quiz in progress holds the sheet open; DONE closes it).
  const [hold, setHold] = useState(false)
  useEffect(() => {
    if (!result || hold) return undefined
    const id = window.setTimeout(onDone, 4000)
    return () => window.clearTimeout(id)
  }, [result, hold, onDone])

  const save = (recall) => {
    setBusy('save'); setErr('')
    const req = mode === 'end'
      ? post(`/api/sessions/${session.id}/end`, { recall })
      : post(`/api/sessions/${session.id}/recall`, { recall })
    req.then(setResult).catch((e) => setErr(errMsg(e))).finally(() => setBusy(''))
  }
  const later = () => {
    if (mode !== 'end') { onDone(); return }
    setBusy('later'); setErr('')
    post(`/api/sessions/${session.id}/end`)
      .then(onDone).catch((e) => { setErr(errMsg(e)); setBusy('') })
  }

  const what = `${areaLabel(session.area)} · ${modeLabel(session.mode)}`
  return (
    <motion.div className="s-ovl" role="presentation"
      initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} transition={{ duration: .16 }}>
      <motion.section className="s-modal tv2-sheet" role="dialog" aria-modal="true" aria-labelledby="tv2-sheet-title"
        initial={{ scale: .95, opacity: 0, y: 10 }} animate={{ scale: 1, opacity: 1, y: 0 }} exit={{ scale: .96, opacity: 0 }}
        transition={{ type: 'spring', stiffness: 320, damping: 26 }}>
        <div className="dk-tab"><span id="tv2-sheet-title">{mode === 'end' ? 'END SESSION · RECALL' : 'WRITE RECALL'}</span><span>{what.toUpperCase()}</span></div>
        <div className="tv2-sheet-body">
          {result ? (
            <div className="tc tv2-sheet-done" onMouseEnter={() => setHold(true)} onFocus={() => setHold(true)}>
              <div className="s-bigstamp struck tv2-stamp-green">COUNTED</div>
              <p className="fs14">{hm(result.working_minutes)} of {areaLabel(result.area)} now counts toward today.</p>
              {result.quiz
                ? <div className="tv2-sheet-quizbox"><QuizView sessionId={result.id} quiz={result.quiz} onUpdated={setResult} /></div>
                : (
                  <p className="tv2-sheet-quiz">
                    <QuizButton sessionId={result.id} onStart={() => setHold(true)} onQuiz={setResult} />
                    <span className="tv2-sheet-quiz-hint">optional · 2–3 questions on the gaps in what you just wrote</span>
                  </p>
                )}
              <div className="tv2-sheet-quiz-done">
                <button className="s-btn tv2-btn-sm" type="button" onClick={onDone}>DONE</button>
              </div>
            </div>
          ) : (
            <>
              <h2 className="tv2-sheet-q">From memory — what did you just learn?</h2>
              <p className="tv2-sheet-sub">
                {mode === 'end' ? `${hm(session.working_minutes)} worked. ` : ''}
                Hours only count once this is written (at least {minChars} characters).
                {mode === 'end' && ' “Later” ends the session now and leaves it uncounted until you add one.'}
              </p>
              <RecallForm minChars={minChars} busy={busy === 'save'} error={err} autoFocus onSave={save}
                saveLabel={mode === 'end' ? 'END & SAVE' : 'SAVE RECALL'}
                secondary={(
                  <>
                    {mode === 'end' && <button className="s-mini-btn" type="button" disabled={!!busy} onClick={onClose}>KEEP WORKING</button>}
                    <button className="s-mini-btn" type="button" disabled={!!busy} onClick={later}>
                      {busy === 'later' ? 'ENDING…' : mode === 'end' ? 'LATER (END, UNCOUNTED)' : 'LATER'}
                    </button>
                  </>
                )} />
            </>
          )}
        </div>
      </motion.section>
    </motion.div>
  )
}
