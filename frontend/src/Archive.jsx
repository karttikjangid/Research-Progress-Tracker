import { useState } from 'react'
import Today from './Today'
import History from './History'
import Roadmap from './Roadmap'
import Habits from './Habits'

// Pre-redesign screens, kept working and untouched (REDESIGN_PLAN.md). They
// are out of the daily path; delete only once the owner says so.
const SUB = [['history', 'HISTORY', History], ['exhibits', 'OLD TODAY (EXHIBITS)', Today],
  ['roadmap', 'ROADMAP', Roadmap], ['protocol', 'PROTOCOL', Habits]]

export default function Archive(props) {
  const [sub, setSub] = useState('history')
  const Active = SUB.find(([k]) => k === sub)[2]
  return (
    <div>
      <div className="s-tabs" style={{ margin: '8px 0 20px', display: 'inline-flex' }}>
        {SUB.map(([k, label]) => (
          <button key={k} type="button" className={`s-tab${sub === k ? ' on' : ''}`} onClick={() => setSub(k)}>{label}</button>
        ))}
      </div>
      <Active {...props} />
    </div>
  )
}
