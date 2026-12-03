import { useState } from 'react'
import { post } from '../../api'
import { errMsg } from './lib'

// Step 4 "quiz me" — optional, never blocking. The quiz is generated once by
// POST /api/sessions/{id}/quiz and stored on the session; asking again just
// returns the stored one. "Add gap to reviews" schedules the named gap as
// tomorrow's spaced-repetition review (idempotent server-side).

// The trigger. Calls the endpoint and hands back the updated session view.
export function QuizButton({ sessionId, onQuiz, onStart, label = 'QUIZ ME', className = 's-mini-btn' }) {
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const ask = () => {
    if (busy) return
    setBusy(true); setErr(''); onStart?.()
    post(`/api/sessions/${sessionId}/quiz`)
      .then((view) => onQuiz(view))
      .catch((e) => setErr(e.status === 503 ? 'Quiz unavailable right now' : errMsg(e)))
      .finally(() => setBusy(false))
  }
  return (
    <>
      <button className={className} type="button" disabled={busy} onClick={ask}
        title="Optional: 2–3 questions that probe the gaps in your recall">
        {busy ? 'QUIZZING…' : label}
      </button>
      {err && <span className="tv2-quiz-err" role="status">{err}</span>}
    </>
  )
}

// The stored quiz: questions, the named gap, and the add-to-reviews action.
export function QuizView({ sessionId, quiz, onUpdated }) {
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const added = !!quiz.gap_review_id
  const addGap = () => {
    if (busy || added) return
    setBusy(true); setErr('')
    post(`/api/sessions/${sessionId}/quiz/gap`)
      .then((view) => onUpdated?.(view))
      .catch((e) => setErr(errMsg(e)))
      .finally(() => setBusy(false))
  }
  return (
    <div className="tv2-quiz">
      <div className="tv2-quiz-h">QUIZ — ANSWER OUT LOUD, THEN CHECK YOUR NOTES</div>
      <ol className="tv2-quiz-qs">
        {quiz.questions.map((q, i) => <li key={i}>{q}</li>)}
      </ol>
      <div className="tv2-quiz-gap">
        <span><b>Likely gap:</b> {quiz.gap}</span>
        {added
          ? <span className="tv2-tag ok">IN REVIEWS — DUE TOMORROW</span>
          : <button className="s-mini-btn" type="button" disabled={busy} onClick={addGap}>
              {busy ? 'ADDING…' : 'ADD GAP TO REVIEWS'}
            </button>}
      </div>
      {err && <p className="s-err tv2-err">{err}</p>}
    </div>
  )
}
