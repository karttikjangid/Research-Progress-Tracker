# Redesign plan: time tracker + learning habits (replaces the LLM gate)

Status: **built** on branch `redesign/time-tracker` (2026-12-03). Changes after approval: per-area targets/pace removed from the UI (owner), Record kept as its own optional tab, review opens Saturday. See SESSION_LOG.md.

## What's wrong today (seen live on an isolated copy, 2026-12-03)
- The top of Today is a big streak card full of zeros. The thing you actually do every day — start a timer — isn't on the page at all; it's buried inside the "file an exhibit" gated flow.
- The page is ~2.5 screens long: streak, conditions, reviews, exhibits, free ticks, docket (roadmap items "130 days overdue"), end-of-day form, new-item form. Nothing says "do this next".
- The week theme and docket come from July files (`week.yaml`, roadmap), so they're stale noise.
- The Habits tab tracks things the app can't see (7 AM wake, outdoor light); they're all self-reported ticks.
- The timer has no pause, so lunch counts as work.
- There's no weekly view of hours per area, and no weekly checkpoints.

## Target design

### Tabs: `TODAY` · `WEEK` · `RECORD` · `ARCHIVE`
- **Today:** just today's work, in one screen with no scrolling at 1440×900.
- **Week:** this week's hours, checkpoints and habit grid, plus the Sunday review.
- **Record:** stays as its own tab (owner decision, 2026-12-03). It's an occasional tool, used when you want it. It's optional: no habit, streak rule or close-of-day warning depends on it. The daily "verbal drill" tick and the "verbal MISSED" flag at day close go away.
- **Archive:** the old History / Roadmap / Protocol screens, untouched and still working. They're out of the way, not deleted. I'll delete them only after you've used the new screens for a while and say so.

### TODAY, top to bottom
1. **Header line:** `THU 3 DEC · WEEK 49 · 2h 10m / 6h 34m today · 🔥 4`
2. **Timer card (largest thing on the page):**
   - *Idle:* five area buttons (DSA · Research · ML theory · Core CS/LLD · ML systems), three type buttons (Learn · Practice · Recall), and **START**. Practice shows a "cold attempt / my guess" box. You fill it before you look at a solution, AI answer or editorial.
   - *Running:* large `mm:ss` showing working time only, the area and type, and **PAUSE** / **END**.
   - *Paused:* a break clock plus a suggested break length (worked ÷ 5, Flowmodoro), with **RESUME**.
   - *End* opens the **recall sheet**: "From memory, what did you just learn?" (at least 3 lines). The session's hours only count once this is written. You can skip it, but the session stays grey and "uncounted" until you fill it in.
3. **Today's habits:** five rows, ticked automatically from data. See the Habits section below.
4. **Today by area:** five thin bars (hours today vs. daily share of the weekly target), plus today's session list with a small "delete" for mis-started sessions.
5. **Reviews due:** shown only when there's at least one due.
6. **"End of day ▸"** (collapsed): the existing reflection plus Close the day.

The evidence-file look stays: the same fonts, paper cards and stamps. The stamp moves to where it means something: `DAY COMPLETE` on Today and `WEEK MET / MISSED` on checkpoints.

### WEEK
- **Hours per area:** bar = actual, tick = target (14/15/8/5/4, editable), plus a pace marker ("should be at 8.0 by today").
- **Active share:** (practice + recall) ÷ total, with a 60% target line.
- **Checkpoints:** 1–3 per area per week, each marked *open / done / partial / missed* with a one-line note. The DSA contest is a built-in checkpoint with rank and number solved.
- **Habit grid:** 5 habits × 7 days.
- **Mistake log:** this week's entries, with the most common causes counted.
- **Sunday review:** mark every checkpoint and write 3 lines on what to change. The next week's checkpoints can't be set until the last review is done. This is the only gate left.
- **Past weeks:** a compact table of hours, active %, checkpoints met and habit %. The existing 10-week heatmap moves here.

### Habits (all measured by the app, none self-reported)
| Habit | Source | Enforcement |
|---|---|---|
| Recall note after every session | `sessions.recall` | Hard: hours don't count without it |
| Cold attempt before solutions (practice) | `sessions.cold_attempt` | Session is marked passive without it, which lowers active % |
| Review queue cleared | existing FSRS `reviews` | Habit stays red until due = 0 |
| One unbroken deep block (≥50 min, no pause) | sessions + pauses | Ticks itself |
| Mistake log entry when something went wrong | `mistakes` table | Weekly count, shown in the Sunday review |

**Clean day (streak):** at least one counted session, every session has a recall note, review queue clear, and one deep block. The weekly grace token stays. Past days keep the streak values they already have; they aren't recomputed.

## Data and backend changes (additive only, nothing dropped)
- **Migration 0NN `sessions`:** add `area`, `mode` (learn/practice/recall), `cold_attempt`, `recall`, and `last_checkin_at`. Old rows keep `area = NULL` and show as "unassigned".
- **New table `session_pauses`:** `(session_id, paused_at, resumed_at, reason: manual | idle)`. Working time = (end − start) − pauses, computed on the server.
- **Idle rule, enforced by the server:**
  - The page asks "Still working?" 90 min after the last check-in.
  - If you answer, `POST /checkin` records it.
  - If nobody answers within 5 min, the session pauses and the pause is backdated to when it asked.
  - If the tab was closed, the server applies the same rule on the next read, so working time never runs more than 95 min past the last check-in.
- **New tables:** `weekly_targets` (seeded 14/15/8/5/4), `checkpoints`, `week_reviews`, `mistakes`.
- **New endpoints:**
  - `sessions/{id}/pause|resume|checkin|recall`
  - `GET /api/today` (one call for the whole Today screen)
  - `GET /api/week?start=`
  - `checkpoints` CRUD
  - `POST /api/week/review`
  - `mistakes` CRUD
- **Streak:** `close_day` uses the new clean-day rule, with grace logic unchanged.
- **The LLM gate leaves the UI only.** Its endpoints and tables stay, so nothing breaks and the history keeps its old verdicts. Optional "quiz me on this recall" comes last.
- **Fixed:** `start_session`'s 409 ("another session is running") now offers *resume / end* for the open session instead of a dead end.

## How this avoids breaking anything
1. **Additive schema.** Only new tables and new nullable columns, through the existing numbered-migration system. No existing column is renamed or dropped. The app takes its own SQLite backup at startup, and I'll take an extra manual backup before the first run with the new migration.
2. **Old screens keep working** under Archive, and old endpoints are untouched, so if a new screen has a bug the old path still works.
3. **Tests at every step:**
   - The backend suite (156 tests today) must stay green, and each new endpoint and rule gets its own tests: pause math, idle backdating, closed-tab recovery, recall-gated counting, clean-day truth table, week aggregation, review gate.
   - The frontend must pass `npm run build` and `npm run lint` after each step.
4. **Browser check on an isolated copy.** Every step is clicked through in a real browser against a copy of your data (scratchpad state, ports 8010/5180), never your real `data/gatekeeper.db`. Before/after screenshots go to the log.
5. **One step at a time.** Nothing moves on until the previous step is green and checked in the browser.
6. **Git safety net.** All work goes on branch `redesign/time-tracker`, cut from `main`. Each verified step (tests green and checked in the browser) is its own commit, so any step can be reverted alone. `main` isn't touched until you merge. Nothing is pushed without your say-so: the repo is public. `.env`, `data/`, logs and backups are already gitignored.

## Execution with subagents
Each subagent works in its own **git worktree** (branched from `redesign/time-tracker`) and owns separate files, so the parallel UI agents can't overwrite each other. I review each agent's diff, run the tests, check it in the browser, then merge it into `redesign/time-tracker` as one commit per step.

| Step | Agent | Owns files | Depends on |
|---|---|---|---|
| 1 | **Backend** | `backend/migrations/0NN_*.sql`, `backend/db.py`, `backend/main.py`, new tests | — |
| 2a | **Today UI** | new `frontend/src/TodayV2.jsx`, `components/Timer*.jsx`, `components/RecallSheet.jsx`, `today-v2.css` | 1 |
| 2b | **Week UI** (parallel with 2a) | new `frontend/src/Week.jsx`, `components/Checkpoint*.jsx`, `week.css` | 1 |
| 3 | **me** | `App.jsx` tabs (Today / Week / Archive), `api.js`, wiring, final browser walk-through | 2a, 2b |
| 4 | **Backend + small UI** | mistake log, optional quiz-me on recall | 3 |

Each agent gets: this plan, the design tokens (`evidence.css`, `design.md`), the "additive only / no git / tests must pass" rules, and a definition of done. Each agent reports back its diff summary and test output, and I verify before starting the next step.

Every step gets a `SESSION_LOG.md` entry: what changed, why, the test output, and what was checked in the browser.

## Defaults I'll use unless you say otherwise
- Weekly targets 14/15/8/5/4 h. Week starts Monday. Sunday review.
- Daily share = weekly target ÷ 7 (no rest day).
- Deep block = 50 min. Idle check = 90 min, 5 min to answer.
- The first week's checkpoints are placeholders for you to edit: "1 timed DSA contest", "Research: V-JEPA 2 — next milestone", one line for each other area.
- The old Habits protocol (7 AM, outdoor light, etc.) moves to Archive and is no longer counted.
