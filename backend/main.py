"""Gatekeeper backend — single FastAPI process, localhost only.

Enforcement lives in db.py (state machine, immutability, limits); routes
pre-check only to give clear errors before spending an LLM call, and map
GamingError → 409, GatedLimitExceeded → 400, LLMError → 503 (fail closed).
"""
import base64
import datetime as dt
import hmac
import json
import os
import random
import re
import tempfile
import threading
from contextlib import asynccontextmanager
from pathlib import Path

import requests
import yaml
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Query, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from fsrs import Card, Rating, Scheduler
from pydantic import BaseModel, field_validator, model_validator
from sqlalchemy import func, update
from sqlalchemy.exc import IntegrityError, OperationalError

load_dotenv()  # before local imports that read env at call time

import clock  # noqa: E402
import infra  # noqa: E402
import llm  # noqa: E402
import transcribe  # noqa: E402
from db import (AREAS, ARMS, CHECKPOINT_STATUSES, CONTINUATION_STATES,  # noqa: E402
                DATA_DIR, DB_PATH, MAX_REVIEWS, MODES, RECALL_PREFIX,
                SESSION_KINDS, SESSION_MAX_HOURS, Answer, AppSetting,
                Checkpoint, DayLog, DriftReport, GamingError,
                GatedLimitExceeded, Glossary, HabitLog, LLMCall, Mistake,
                Recording, Review, RoadmapTicket, SessionLocal, SessionPause,
                Synthesis, Task, TasteLog, VocabFlag, WeeklyTarget, WeekReview,
                WorkSession)

ROOT = Path(__file__).resolve().parent.parent
MIN_RECORDING_SEC = 270  # 4:30
MIN_ARTIFACT_CHARS = 200
MIN_ANSWER_CHARS = 100
MAX_ANSWER_OVERLAP = 0.70
MAX_OVERDUE_STREAK_DAYS = 2  # a review overdue by MORE than this breaks a streak-day

# Day-scale FSRS: no sub-day learning/relearning steps and no fuzzing, so every
# self-grade maps to a clean, deterministic next-due date (Again/Hard → +1d,
# Good → +2d, then intervals grow with stability). See decisions.md.
_SCHEDULER = Scheduler(learning_steps=(), relearning_steps=(), enable_fuzzing=False)
_GRADE_TO_RATING = {"recalled": Rating.Good, "partial": Rating.Hard,
                    "forgot": Rating.Again}


def _now() -> dt.datetime:
    return clock.now_utc()  # tz-aware UTC — the one 'now' (H2)


def _advance_card(state_json: str, grade: str, when: dt.datetime) -> Card:
    """Feed the stored card + grade to FSRS; return the rescheduled card."""
    card = Card.from_dict(json.loads(state_json))
    card, _log = _SCHEDULER.review_card(card, _GRADE_TO_RATING[grade],
                                        review_datetime=when)
    return card


@asynccontextmanager
async def _lifespan(_app):
    _daily_maintenance()
    yield


app = FastAPI(title="Gatekeeper", lifespan=_lifespan)


# Optional single-shared-password gate for private hosting. When
# GATEKEEPER_PASSWORD is set, every request (app + API) requires HTTP Basic auth
# with that password (any username). Unset (local dev) → no auth. The browser's
# native credential prompt means no login UI is needed.
@app.middleware("http")
async def _require_password(request: Request, call_next):
    pw = os.getenv("GATEKEEPER_PASSWORD")
    if pw and request.url.path != "/healthz":
        supplied, header = None, request.headers.get("authorization", "")
        if header.startswith("Basic "):
            try:
                supplied = base64.b64decode(header[6:]).decode("utf-8").partition(":")[2]
            except Exception:
                supplied = None
        if supplied is None or not hmac.compare_digest(supplied, pw):
            return Response("Authentication required", status_code=401,
                            headers={"WWW-Authenticate": 'Basic realm="Sentinel"'})
    return await call_next(request)


@app.get("/healthz")
def healthz():
    """Unauthenticated liveness probe for the host's health check."""
    return {"ok": True}


def _daily_maintenance():
    """First-startup-of-the-day backup + catch-up close of neglected days."""
    _close_orphan_sessions()  # only genuinely stale (SESSION_MAX_HOURS+) sessions
    if not (infra.BACKUP_DIR / today()).exists():
        infra.backup(DB_PATH, today())
    _catch_up()


def _day_pending(s, date: str) -> bool:
    """Yesterday stays open while its work is unfinished: a session dated that
    day is still open, or an ended session still lacks its recall. The day is
    closed anyway once it is two or more days old, so a forgotten note can't
    hold the streak open forever (pre-merge review finding #2)."""
    if date < _shift(today(), -1):
        return False
    rows = s.query(WorkSession).filter(WorkSession.date == date,
                                       WorkSession.area.isnot(None)).all()
    return any(not w.ended_at or (not w.aborted and not (w.recall or "").strip())
               for w in rows)


_LAST_CATCH_UP = None  # date of the last catch-up run in this process


def _catch_up():
    s = SessionLocal()
    try:
        # Work-session dates are included (2026-12-03): with the time-tracker
        # UI a day may have sessions and nothing else, and must still close.
        dates = ({d for (d,) in s.query(Task.date)
                  .filter(Task.type != "reflection")}
                 | {d for (d,) in s.query(Recording.date)}
                 | {d for (d,) in s.query(WorkSession.date)})
        # Empty days count too (2026-12-03, owner wants skipping to be
        # visible): every calendar day since the first area-tagged work
        # session is closed, so a day with no logging at all is a non-clean
        # day (spends the week's grace, then breaks the streak). Days before
        # the tracker existed are left alone — no retroactive history rewrite.
        first = s.query(func.min(WorkSession.date)).filter(WorkSession.area.isnot(None)).scalar()
        if first:
            d, end = dt.date.fromisoformat(first), dt.date.fromisoformat(today())
            while d < end:
                dates.add(d.isoformat())
                d += dt.timedelta(days=1)
        for date in sorted(dates):
            if date < today() and not s.get(DayLog, date) and not _day_pending(s, date):
                clean = _clean_day(s, date)
                sv = _streak_values(s, date, clean["clean"])
                line = _close_line(s, date, sv, clean) + " [late]"
                pinged = _ping(line)
                s.add(DayLog(date=date, summary_line=line, pinged=pinged, late=True,
                             timer_honored=_timer_honored(s, date),
                             streak_day=sv["streak_day"], grace_used=sv["grace_used"],
                             current_streak=sv["current_streak"],
                             longest_streak=sv["longest_streak"]))
                s.commit()
                infra.log.info("catch-up close for %s: %s", date, line)
    except Exception:
        infra.log.exception("catch-up failed")  # never block startup
    finally:
        s.close()


@app.exception_handler(GatedLimitExceeded)
async def _limit_handler(_req, exc):
    return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.exception_handler(GamingError)
async def _gaming_handler(_req, exc):
    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.exception_handler(RequestValidationError)
async def _validation_handler(_req, exc):
    msg = "; ".join(str(e.get("msg", "invalid input")) for e in exc.errors())
    return JSONResponse(status_code=422, content={"detail": msg})


@app.exception_handler(Exception)
async def _unhandled_handler(_req, exc):
    infra.log.error("unhandled error", exc_info=exc)
    return JSONResponse(status_code=500,
                        content={"detail": "internal error — see logs/gatekeeper.log"})


def db():
    s = SessionLocal()
    try:
        yield s
    finally:
        s.close()


def today() -> str:
    return clock.today_local()  # IST calendar date (H2), not host-TZ dependent


# ---------- tasks ----------

class TaskCreate(BaseModel):
    title: str
    type: str
    date: str | None = None

    @field_validator("title")
    @classmethod
    def _title(cls, v):
        if not v.strip():
            raise ValueError("title required")
        return v.strip()

    @field_validator("type")
    @classmethod
    def _type(cls, v):
        if v not in ("simple", "gated"):
            raise ValueError("type must be 'simple' or 'gated'")
        return v


class ContinuationIn(BaseModel):
    """The editable handoff for a task that has not been completed yet."""
    state: str = "active"
    next_step: str = ""
    blocker: str = ""
    tried: str = ""

    @field_validator("state")
    @classmethod
    def _state(cls, v):
        if v not in CONTINUATION_STATES:
            raise ValueError("state must be active, paused, or stuck")
        return v

    @field_validator("next_step", "blocker", "tried")
    @classmethod
    def _note(cls, v):
        v = v.strip()
        if len(v) > 2_000:
            raise ValueError("continuation notes must be at most 2000 characters")
        return v


class CarryForwardIn(BaseModel):
    # None means retain the source task's saved next step; an explicit empty
    # string deliberately clears it on the new tomorrow task.
    next_step: str | None = None

    @field_validator("next_step")
    @classmethod
    def _carry_next_step(cls, v):
        if v is None:
            return v
        v = v.strip()
        if len(v) > 2_000:
            raise ValueError("next step must be at most 2000 characters")
        return v


@app.get("/api/tasks")
def list_tasks(date: str | None = None, s=Depends(db)):
    date = date or today()
    tasks = (s.query(Task).filter(Task.date == date, Task.type != "reflection")
             .order_by(Task.id).all())
    rec = (s.query(Recording).filter(Recording.date == date)
           .order_by(Recording.id.desc()).first())
    # had_session_today mirrors _close_line's `has_sessions`: the day-close
    # TASTELOG-MISSING flag only fires when the day had ≥1 work session, so the
    # close modal must know this to warn on exactly the same rule (not a stricter
    # or looser one).
    had_session = s.query(WorkSession).filter(WorkSession.date == date).count() > 0
    return {"date": date,
            "tasks": [t.as_dict() for t in tasks],
            "reviews_due": _reviews_due_count(s, date),
            "had_session_today": had_session,
            "verbal": {"recorded": rec is not None,
                       "done": bool(rec and rec.audit_viewed),
                       "recording_id": rec.id if rec else None}}


@app.post("/api/tasks", status_code=201)
def create_task(body: TaskCreate, s=Depends(db)):
    t = Task(date=body.date or today(), title=body.title, type=body.type)
    s.add(t)
    s.commit()  # before_flush enforces the gated-per-day cap
    return t.as_dict()


@app.post("/api/tasks/{task_id}/complete")
def complete_simple(task_id: int, s=Depends(db)):
    t = s.get(Task, task_id)
    if not t:
        raise HTTPException(404, "no such task")
    if t.status == "done":
        raise HTTPException(409, "already done")
    t.status = "done"  # db layer 409s any illegal transition (e.g. gated tasks)
    s.commit()
    return t.as_dict()


@app.put("/api/tasks/{task_id}/continuation")
def update_continuation(task_id: int, body: ContinuationIn, s=Depends(db)):
    """Save a task handoff without touching submitted evidence or answers."""
    t = s.get(Task, task_id)
    if not t:
        raise HTTPException(404, "no such task")
    if t.status in ("done", "passed", "failed_final"):
        raise HTTPException(409, "cannot update continuation for a closed task")
    if body.state == "stuck" and not body.blocker:
        raise HTTPException(422, "a stuck task needs a blocker")
    t.continuation_state = body.state
    t.next_step, t.blocker, t.tried = body.next_step, body.blocker, body.tried
    s.commit()
    return t.as_dict()


@app.post("/api/tasks/{task_id}/carry-forward", status_code=201)
def carry_forward(task_id: int, body: CarryForwardIn | None = None, s=Depends(db)):
    """Copy one unfinished task into tomorrow without changing today's record.

    The unique source link means retries are harmless: a second click returns
    the already-created successor rather than making a duplicate task.
    """
    source = s.get(Task, task_id)
    if not source:
        raise HTTPException(404, "no such task")
    if source.date != today():
        raise HTTPException(409, "only today's unfinished tasks can be carried forward")
    if source.status not in ("open", "failed_once"):
        raise HTTPException(409, "only unfinished tasks can be carried forward")
    existing = (s.query(Task)
                .filter(Task.carried_from_task_id == source.id)
                .one_or_none())
    if existing:
        return {"task": existing.as_dict(), "already_carried_forward": True}
    tomorrow = (dt.date.fromisoformat(today()) + dt.timedelta(days=1)).isoformat()
    next_step = body.next_step if body and body.next_step is not None else source.next_step
    successor = Task(date=tomorrow, title=source.title, type=source.type,
                     continuation_state="active", next_step=next_step,
                     blocker=source.blocker, tried=source.tried,
                     carried_from_task_id=source.id)
    s.add(successor)
    try:
        s.commit()
    except IntegrityError:
        # A second request may have won between the check above and this INSERT.
        # Read its result so carry-forward remains idempotent under a double-click.
        s.rollback()
        existing = (s.query(Task)
                    .filter(Task.carried_from_task_id == source.id)
                    .one_or_none())
        if existing:
            return {"task": existing.as_dict(), "already_carried_forward": True}
        raise
    return {"task": successor.as_dict(), "already_carried_forward": False}


# ---------- gated flow ----------

class ArtifactIn(BaseModel):
    artifact: str

    @field_validator("artifact")
    @classmethod
    def _min(cls, v):
        v = v.strip()
        if len(v) < MIN_ARTIFACT_CHARS:
            raise ValueError(f"artifact must be ≥{MIN_ARTIFACT_CHARS} chars of "
                             "actual work — not a topic name")
        return v


class AnswerIn(BaseModel):
    answer: str

    @field_validator("answer")
    @classmethod
    def _min(cls, v):
        v = v.strip()
        if len(v) < MIN_ANSWER_CHARS:
            raise ValueError(f"answer must be ≥{MIN_ANSWER_CHARS} chars — commit "
                             "to a real claim")
        return v


def _tokens(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9']+", text.lower()))


def _gated_task(s, task_id: int) -> Task:
    """Fetch + fast pre-checks so gaming attempts don't burn an LLM call.
    The db layer independently enforces all of this at commit time."""
    t = s.get(Task, task_id)
    if not t:
        raise HTTPException(404, "no such task")
    if t.type != "gated":
        raise HTTPException(409, "not a gated task")
    if t.status == "passed":
        raise HTTPException(409, "already passed")
    if t.status == "failed_final":
        raise HTTPException(409, "failed twice today — locked until tomorrow")
    return t


_STOP = {"the", "and", "for", "from", "with", "this", "that", "day"}


def _title_tokens(title: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]{3,}", title.lower())} - _STOP


def _similar_questions(s, t: Task) -> list[str]:
    """Last 5 questions asked for tasks with title-token overlap (naive)."""
    words = _title_tokens(t.title)
    out = []
    for other in (s.query(Task).filter(Task.id != t.id, Task.question != "",
                                       Task.type != "reflection")
                  .order_by(Task.id.desc()).limit(100)):
        if words & _title_tokens(other.title):
            out.append(other.question)
            if len(out) == 5:
                break
    return out


@app.post("/api/tasks/{task_id}/artifact")
def submit_artifact(task_id: int, body: ArtifactIn, s=Depends(db)):
    t = _gated_task(s, task_id)
    if t.question and not t.answer:
        raise HTTPException(409, "a question is already pending — answer it first")
    weakness = t.reason if t.verdict == "FAIL" else None  # harder retry target
    glossary = _glossary_lines(_glossary_recent(s, 15)) if _is_decode(t.title) else None
    try:
        question = llm.generate_question(body.artifact, task_id=t.id,
                                         avoid=_similar_questions(s, t),
                                         weakness=weakness, glossary=glossary)
    except llm.LLMError as e:
        raise HTTPException(503, str(e))
    # Compare-and-set: only ONE concurrent artifact submission can win the
    # "open a fresh question" transition. A task is eligible iff it has no
    # pending question (question='') OR its prior attempt was answered
    # (answer!=''), and it is not closed. The WHERE predicate is evaluated
    # atomically under SQLite's write lock, so a racing second submission
    # matches 0 rows (or hits BUSY_SNAPSHOT) → 409, never a double question.
    pending = "a question is already pending — answer it first"
    try:
        res = s.execute(
            update(Task)
            .where(Task.id == t.id,
                   Task.status.in_(("open", "failed_once")),
                   (Task.question == "") | (Task.answer != ""))
            .values(artifact=body.artifact, question=question, answer="",
                    verdict="", reason="")
            .execution_options(synchronize_session=False))
        if res.rowcount == 0:
            s.rollback()
            raise HTTPException(409, pending)
        s.commit()
    except (IntegrityError, OperationalError):
        s.rollback()
        raise HTTPException(409, pending)
    return {"question": question, "attempt": t.attempts + 1}


@app.post("/api/tasks/{task_id}/answer")
def submit_answer(task_id: int, body: AnswerIn, s=Depends(db)):
    t = _gated_task(s, task_id)
    if not t.question:
        raise HTTPException(409, "no pending question — submit an artifact first")
    if t.answer:
        raise HTTPException(409, "a submitted answer can never be modified")
    art, ans = _tokens(t.artifact), _tokens(body.answer)
    if ans and len(art & ans) / len(ans) > MAX_ANSWER_OVERLAP:
        raise HTTPException(422, "answer is mostly copied from the artifact — "
                                 "answer the question in your own words")
    try:
        verdict, reason = llm.evaluate_answer(t.artifact, t.question, body.answer,
                                              task_id=t.id)
    except llm.LLMError as e:
        raise HTTPException(503, str(e))  # fail closed: task untouched
    immutable = "a submitted answer can never be modified"
    t.answer, t.verdict, t.reason = body.answer, verdict, reason
    t.attempts += 1
    # Append-only ledger row: UNIQUE(task_id, attempt_no) is the DB-level atomic
    # guard against a concurrent duplicate submission. Flush it NOW (before any
    # side effect) so a racing duplicate is rejected here; a successful flush
    # also holds the write lock through commit, so nothing can interleave.
    s.add(Answer(task_id=t.id, attempt_no=t.attempts, answer_text=body.answer,
                 created_at=_now().isoformat(timespec="seconds")))
    try:
        s.flush()
    except (IntegrityError, OperationalError):
        s.rollback()  # lost the race for this attempt slot; task untouched by us
        raise HTTPException(409, immutable)
    if verdict == "PASS":
        t.status = "passed"
        _seed_review(s, t)  # first spaced-repetition review, as a new FSRS card
    else:
        t.status = "failed_once" if t.attempts == 1 else "failed_final"
    try:
        s.commit()
    except (IntegrityError, OperationalError):
        s.rollback()
        raise HTTPException(409, immutable)
    out = t.as_dict()
    out["retry_available"] = t.status == "failed_once"
    return out


# ---------- spaced repetition (FSRS, self-graded) ----------

def _seed_review(s, task: Task):
    """A newly-passed gated task enters review as a brand-new FSRS card, due
    today. Idempotent guard: a task is passed at most once, but never seed twice."""
    if s.query(Review).filter(Review.source_task_id == task.id).count():
        return
    s.add(Review(source_task_id=task.id, due_date=today(),
                 fsrs_card_state=json.dumps(Card().to_dict()), status="due"))


def _reviews_due_count(s, date: str) -> int:
    return (s.query(Review)
            .filter(Review.status == "due", Review.due_date <= date).count())


def _review_summaries(s, rows: list[Review], *, include_completion: bool = False) -> list[dict]:
    """Safe review metadata for queue and history views (never learning content)."""
    ids = {r.source_task_id for r in rows}
    titles = ({t.id: t.title for t in s.query(Task).filter(Task.id.in_(ids))}
              if ids else {})
    out = []
    for r in rows:
        item = {"id": r.id, "source_task_id": r.source_task_id,
                "title": titles.get(r.source_task_id, "(task removed)"),
                "due_date": r.due_date}
        if include_completion:
            item.update({"grade": r.grade, "graded_at": r.graded_at})
        out.append(item)
    return out


class GradeIn(BaseModel):
    grade: str

    @field_validator("grade")
    @classmethod
    def _grade(cls, v):
        if v not in ("recalled", "partial", "forgot"):
            raise ValueError("grade must be recalled | partial | forgot")
        return v


@app.get("/api/reviews/due")
def reviews_due(date: str | None = None, s=Depends(db)):
    """Retrieval prompts only: the title, never the artifact/Q&A (that is the
    whole point — you must recall it before revealing). Overdue rolls forward."""
    date = date or today()
    rows = (s.query(Review).filter(Review.status == "due", Review.due_date <= date)
            .order_by(Review.due_date, Review.id).all())
    items = _review_summaries(s, rows)
    for item in items:
        item["overdue"] = item["due_date"] < date
    return items


@app.get("/api/reviews/overview")
def reviews_overview(date: str | None = None, s=Depends(db)):
    """A compact, truthful view of review work without changing FSRS state.

    `due` includes overdue cards; `upcoming` is limited to cards already
    scheduled by FSRS; and `completed` reports every persisted grade. Thus an
    empty due list plus a null next_due means there is no currently scheduled
    follow-up, which is distinct from a loading or request failure in clients.
    """
    date = date or today()
    due_rows = (s.query(Review)
                .filter(Review.status == "due", Review.due_date <= date)
                .order_by(Review.due_date, Review.id).all())
    upcoming_rows = (s.query(Review)
                     .filter(Review.status == "due", Review.due_date > date)
                     .order_by(Review.due_date, Review.id).all())
    completed_rows = (s.query(Review)
                      .filter(Review.status == "done")
                      .order_by(Review.graded_at.desc(), Review.id.desc()).all())
    due = _review_summaries(s, due_rows)
    for item in due:
        item["overdue"] = item["due_date"] < date
    upcoming = _review_summaries(s, upcoming_rows)
    completed = _review_summaries(s, completed_rows, include_completion=True)
    return {"date": date, "due": due, "upcoming": upcoming,
            "completed": completed,
            "next_due": upcoming[0]["due_date"] if upcoming else None}


@app.post("/api/reviews/{rev_id}/reveal")
def reveal_review(rev_id: int, s=Depends(db)):
    r = s.get(Review, rev_id)
    if not r:
        raise HTTPException(404, "no such review")
    if not r.revealed_at:
        r.revealed_at = _now().isoformat(timespec="seconds")
        s.commit()
    src = s.get(Task, r.source_task_id)
    return {"id": r.id, "revealed_at": r.revealed_at,
            "artifact": src.artifact if src else "",
            "question": src.question if src else "",
            "answer": src.answer if src else "",
            "verdict": src.verdict if src else "",
            "reason": src.reason if src else ""}


@app.post("/api/reviews/{rev_id}/grade")
def grade_review(rev_id: int, body: GradeIn, s=Depends(db)):
    r = s.get(Review, rev_id)
    if not r:
        raise HTTPException(404, "no such review")
    if r.grade:
        raise HTTPException(409, "a submitted grade can never be modified")
    if not r.revealed_at:
        raise HTTPException(409, "reveal the original before grading")
    card = _advance_card(r.fsrs_card_state, body.grade, _now())
    graded_at = _now().isoformat(timespec="seconds")
    regrade = "a submitted grade can never be modified"
    # Compare-and-set: only the transaction whose UPDATE still sees grade='' wins.
    # A racing second /grade matches 0 rows (or hits BUSY_SNAPSHOT) → 409, so the
    # chained review and RECALL gate below are created at most once.
    try:
        res = s.execute(
            update(Review)
            .where(Review.id == rev_id, Review.grade == "", Review.revealed_at != "")
            .values(grade=body.grade, graded_at=graded_at, status="done")
            .execution_options(synchronize_session=False))
        if res.rowcount == 0:
            s.rollback()
            raise HTTPException(409, regrade)
        # winner only — chain the next review until MAX_REVIEWS, spawn RECALL on 'forgot'
        done_count = s.query(Review).filter(
            Review.source_task_id == r.source_task_id).count()
        retired = done_count >= MAX_REVIEWS
        if not retired:
            s.add(Review(source_task_id=r.source_task_id,
                         due_date=clock.local_date_of(card.due),  # local date, not UTC (H2)
                         fsrs_card_state=json.dumps(card.to_dict()), status="due"))
        recall_task = None
        if body.grade == "forgot":  # self-graded failure → fresh LLM gate
            src = s.get(Task, r.source_task_id)
            base = src.title if src else f"review {r.id}"
            recall_task = Task(date=today(), title=f"{RECALL_PREFIX}{base}", type="gated")
            s.add(recall_task)
        s.commit()
    except (IntegrityError, OperationalError):
        s.rollback()
        raise HTTPException(409, regrade)
    r.grade, r.graded_at, r.status = body.grade, graded_at, "done"  # reflect the win
    return {**r.as_dict(), "retired": retired,
            "next_due": None if retired else clock.local_date_of(card.due),
            "recall_task_id": recall_task.id if recall_task else None}


# ---------- recordings ----------
# Durability order: audio fsynced to disk FIRST, row committed as 'uploaded'
# BEFORE transcription. A crash at any later point leaves a row that
# POST /api/recordings/{id}/retry can finish. No code path deletes a recording.

def _recording_dict(r: Recording) -> dict:
    """Recording row -> API shape, shared by /api/history and GET
    /api/recordings/{id}. audit_text is durable (DB column, populated by
    _process below) for any row processed after migration 017; the on-disk
    .audit.md file is only a fallback for older rows."""
    d = r.as_dict()
    d["transcript"] = r.transcript_text
    d["audit"] = r.audit_text
    if not d["audit"]:
        try:
            d["audit"] = Path(r.audit_path).read_text()
        except OSError:
            d["audit"] = "(audit file missing)"
    return d


def _write_local(path: Path, text: str, rec_id: int, kind: str) -> None:
    """Best-effort local convenience copy — NEVER the durability boundary. Must
    be called AFTER the DB column is already committed, and must never raise:
    Render's free tier wipes everything under DATA_DIR that Litestream doesn't
    replicate (it only replicates the SQLite file) on every restart, so the day
    directory a recording was uploaded into can simply be gone by the time a
    retry runs. Recording 3's audit_failed loop (2026-08-15) was exactly this
    bug the WRONG way around: an unguarded write_text() to a since-vanished
    directory crashed the request and threw away an already-completed,
    expensive LLM result that had never made it to the DB yet."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    except OSError as e:
        infra.log.warning("recording %s: local %s file not written (%s) — "
                          "harmless, the DB column is the durable copy",
                          rec_id, kind, e)


def _process(r: Recording, s) -> dict:
    """Transcribe + audit whatever is still missing, then mark done.

    r.transcript_text/r.audit_text (SQLite columns, replicated to Supabase by
    Litestream) are the durability boundary and the source of truth for what's
    already done — NOT the .txt/.md files under DATA_DIR, which live only on
    the current container's local disk and do not survive a restart on
    Render's ephemeral free tier. Each DB column is written and committed
    immediately after its step succeeds (not batched at the end) so a restart
    between steps can't silently lose already-completed work: a later retry
    picks up from whichever text columns are already populated. The on-disk
    .txt/.md files are still written as a local convenience but nothing here
    depends on them existing — which means the DB write must happen BEFORE the
    local write, not after (see _write_local's docstring for the incident that
    happens when this order is reversed).
    """
    tp, ap = Path(r.transcript_path), Path(r.audit_path)
    if not r.transcript_text:
        try:
            text = transcribe.transcribe(r.audio_path)
        except Exception:
            r.status = "transcription_failed"
            s.commit()
            infra.log.exception("recording %s: transcription failed", r.id)
            raise HTTPException(500, "transcription failed — "
                                f"POST /api/recordings/{r.id}/retry to re-run",
                                headers={"X-Recording-Id": str(r.id)})
        if not text:
            r.status = "transcription_failed"
            s.commit()
            raise HTTPException(400, "transcript came back empty — no speech "
                                f"detected; retry with /api/recordings/{r.id}/retry",
                                headers={"X-Recording-Id": str(r.id)})
        r.transcript_text = text
        s.commit()
        _write_local(tp, text, r.id, "transcript")
    if not r.audit_text:
        if r.wpm is None:  # deterministic stats before the LLM, survive retries
            st = transcribe.compute_stats(r.transcript_text, r.duration_sec)
            r.wpm, r.fillers_per_min = st["wpm"], st["fillers_per_min"]
            r.unique_ratio = st["unique_ratio"]
            r.longest_silence_sec = st["longest_silence_sec"]
            s.commit()
        stats = {"words_per_min": r.wpm, "fillers_per_min": r.fillers_per_min,
                 "unique_word_ratio": r.unique_ratio,
                 "longest_silence_sec": r.longest_silence_sec}
        ledger = [f"'{v.term_used}' used for '{v.term_meant}' ({v.date})"
                  for v in s.query(VocabFlag).order_by(VocabFlag.id.desc()).limit(20)]
        glossary = _glossary_lines(_glossary_matches(s, r.transcript_text, 10))
        try:
            audit = llm.audit_transcript(r.transcript_text, stats=stats, ledger=ledger,
                                         glossary=glossary)
        except llm.LLMError as e:
            r.status = "audit_failed"
            s.commit()
            infra.log.error("recording %s: audit failed: %s", r.id, e)
            raise HTTPException(503, f"{e} — POST /api/recordings/{r.id}/retry",
                                headers={"X-Recording-Id": str(r.id)})
        r.audit_text = audit
        s.commit()
        _write_local(ap, audit, r.id, "audit")
    r.status = "done"
    s.commit()
    return _recording_dict(r)


@app.post("/api/recordings", status_code=201)
def upload_recording(file: UploadFile, s=Depends(db)):
    date = today()
    day_dir = DATA_DIR / "audio" / date
    day_dir.mkdir(parents=True, exist_ok=True)
    stamp = clock.to_local(_now()).strftime("%H%M%S")
    audio_path = day_dir / f"{stamp}.webm"
    with open(audio_path, "wb") as f:
        f.write(file.file.read())
        f.flush()
        os.fsync(f.fileno())

    try:
        duration = transcribe.probe_duration(str(audio_path))
    except Exception:
        audio_path.rename(audio_path.with_suffix(".rejected.webm"))
        raise HTTPException(400, "could not decode audio — is this a real recording?")
    if duration < MIN_RECORDING_SEC:
        audio_path.rename(audio_path.with_suffix(".rejected.webm"))
        raise HTTPException(400, f"recording is {duration:.0f}s — minimum is 4:30. Rejected.")

    r = Recording(date=date, duration_sec=int(duration), audio_path=str(audio_path),
                  transcript_path=str(day_dir / f"{stamp}.transcript.txt"),
                  audit_path=str(day_dir / f"{stamp}.audit.md"), status="uploaded")
    s.add(r)
    s.commit()
    infra.log.info("recording %s uploaded: %ss at %s", r.id, int(duration), audio_path)
    return _process(r, s)


# ---------- dictation (recall-note mic, 2026-12-03 step 4) ----------
# Speak a recall instead of typing it. Deliberately NOT the recordings
# pipeline: no recordings row, no audit, no 4:30 minimum, and the audio is
# never kept — it lives in a temp file only for the length of this request.
# The transcript goes back to the textarea for the user to edit before saving.
TRANSCRIBE_MIN_SEC = 3
TRANSCRIBE_MAX_SEC = 185      # UI auto-stops at 3:00; 5 s slack for container drift
TRANSCRIBE_MAX_BYTES = 8 * 1024 * 1024   # ~3 min of opus is < 2 MB
TRANSCRIBE_UNAVAILABLE = "Transcription unavailable — type it instead"


@app.post("/api/transcribe")
def transcribe_dictation(file: UploadFile):
    data = file.file.read(TRANSCRIBE_MAX_BYTES + 1)
    if len(data) > TRANSCRIBE_MAX_BYTES:
        raise HTTPException(413, "audio too large — keep dictation under 3 minutes")
    if not data:
        raise HTTPException(400, "empty audio upload")
    fd, tmp = tempfile.mkstemp(suffix=".webm", prefix="gk-dictation-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        try:
            duration = transcribe.probe_duration(tmp)
        except Exception:
            raise HTTPException(400, "could not decode audio — try recording again")
        if duration < TRANSCRIBE_MIN_SEC:
            raise HTTPException(400, f"too short ({duration:.1f}s) — speak for at "
                                     f"least {TRANSCRIBE_MIN_SEC} seconds")
        if duration > TRANSCRIBE_MAX_SEC:
            raise HTTPException(400, f"too long ({duration:.0f}s) — dictation is "
                                     "capped at 3 minutes")
        if not os.getenv("NVIDIA_API_KEY"):
            raise HTTPException(503, TRANSCRIBE_UNAVAILABLE + " (NVIDIA_API_KEY not set)")
        try:
            text = transcribe.transcribe_short(tmp)
        except Exception as e:  # import, auth, network, ffmpeg — all "unavailable"
            infra.log.warning("dictation transcription failed: %s", e)
            raise HTTPException(503, TRANSCRIBE_UNAVAILABLE)
        return {"text": text, "duration_sec": round(duration, 1)}
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


@app.get("/api/recordings/{rec_id}")
def get_recording(rec_id: int, s=Depends(db)):
    """Point lookup by id — lets a client that already knows the id (e.g. from
    the X-Recording-Id header on a failed upload/retry) recover a single
    recording without refetching all of /api/history."""
    r = s.get(Recording, rec_id)
    if not r:
        raise HTTPException(404, "no such recording")
    return _recording_dict(r)


@app.post("/api/recordings/{rec_id}/retry")
def retry_recording(rec_id: int, s=Depends(db)):
    r = s.get(Recording, rec_id)
    if not r:
        raise HTTPException(404, "no such recording")
    if r.status == "done":
        raise HTTPException(409, "already fully processed")
    infra.log.info("recording %s: retry requested from status %s", r.id, r.status)
    return _process(r, s)


@app.post("/api/recordings/{rec_id}/viewed")
def mark_viewed(rec_id: int, s=Depends(db)):
    r = s.get(Recording, rec_id)
    if not r:
        raise HTTPException(404, "no such recording")
    r.audit_viewed = True  # db layer 409s if audit_text isn't populated yet
    s.commit()
    return r.as_dict()


# ---------- leniency drift review ----------

@app.post("/api/review/weekly")
def weekly_review(s=Depends(db)):
    """Re-grade a random 3 of the week's PASSes, independently and harshly.
    Flips are reported (export markdown), never auto-refailed."""
    since = (dt.date.fromisoformat(today()) - dt.timedelta(days=7)).isoformat()
    passes = s.query(Task).filter(Task.verdict == "PASS",
                                  Task.date >= since).all()
    sample = random.sample(passes, min(3, len(passes)))
    flips = []
    for t in sample:
        try:
            v, reason = llm.evaluate_answer(t.artifact, t.question, t.answer,
                                            task_id=t.id, recheck=True)
        except llm.LLMError as e:
            raise HTTPException(503, str(e))
        if v == "FAIL":
            s.add(DriftReport(date=today(), task_id=t.id,
                              original_reason=t.reason,
                              new_verdict=v, new_reason=reason))
            flips.append(t.id)
            infra.log.error("DRIFT: task %s PASS flipped to FAIL on recheck", t.id)
    s.commit()  # drift persisted before synthesis, which may fail independently

    # Weekly synthesis over the ISO week's assembled log (graceful if optional
    # tables are absent). Upsert so a re-run in the same week refreshes it.
    _t = dt.date.fromisoformat(today())
    week_start = (_t - dt.timedelta(days=_t.weekday())).isoformat()
    markdown = _export_markdown(s, week_start, today())
    try:
        content = llm.weekly_synthesis(markdown)
    except llm.LLMError as e:
        raise HTTPException(503, str(e))
    s.merge(Synthesis(week_start=week_start, content=content,
                      created_at=_now().isoformat(timespec="seconds")))
    s.commit()
    return {"reviewed": [t.id for t in sample], "flips": flips,
            "synthesis_week_start": week_start}


# ---------- work sessions ----------
# Time is measured server-side from started_at → _now(); the client is never
# trusted for duration (same principle as recording length).
#
# Time-tracker redesign (2026-12-03): a session can be paused/resumed, and
# working time = (end_or_now − started_at) − Σ pause durations. actual_minutes
# stores that WORKING time on end. The idle rule is enforced by the server and
# applied lazily on every session read/mutation (so a closed tab is handled):
# a running, unpaused session whose last check-in (max of last_checkin_at, the
# last resume, started_at) is more than IDLE_CHECK_MIN + IDLE_GRACE_MIN old is
# auto-paused (reason 'idle') with paused_at backdated to anchor + IDLE_CHECK_MIN.

IDLE_CHECK_MIN = 90        # "Still working?" is due this long after the last check-in
IDLE_GRACE_MIN = 5         # ...and unanswered for this long → auto-pause
DEEP_BLOCK_MIN = 50        # an unbroken block this long ticks the deep_block habit
MIN_RECALL_CHARS = 60      # recall note floor (stripped chars) — see DECISIONS.md
DELETE_MAX_MINUTES = 5     # a COUNTED session shorter than this may still be deleted


def _ts(when: dt.datetime) -> str:
    return when.isoformat(timespec="seconds")


def _parse(ts: str) -> dt.datetime:
    return dt.datetime.fromisoformat(ts)


def _pauses_of(s, sid: int) -> list[SessionPause]:
    return (s.query(SessionPause).filter(SessionPause.session_id == sid)
            .order_by(SessionPause.id).all())


def _pauses_by_session(s, ids) -> dict[int, list[SessionPause]]:
    out: dict[int, list[SessionPause]] = {i: [] for i in ids}
    if ids:
        for p in (s.query(SessionPause).filter(SessionPause.session_id.in_(list(ids)))
                  .order_by(SessionPause.id)):
            out.setdefault(p.session_id, []).append(p)
    return out


# One lock for every read-check-write on sessions/pauses. The app runs as a
# single uvicorn process, and sync endpoints run in a threadpool, so without
# this two concurrent polls (focus + visibilitychange) could each insert an
# idle pause for the same session (pre-merge review finding #1, 2026-12-03).
_SESSION_LOCK = threading.RLock()


def _open_pause(pauses):
    return next((p for p in reversed(pauses) if p.resumed_at is None), None)


def _compute_working_seconds(sess: WorkSession, pauses, now: dt.datetime) -> float:
    start = _parse(sess.started_at)
    end = _parse(sess.ended_at) if sess.ended_at else now
    total = (end - start).total_seconds()
    spans = sorted((max(_parse(p.paused_at), start),
                    min(_parse(p.resumed_at) if p.resumed_at else end, end))
                   for p in pauses)
    cur_s = cur_e = None  # merge overlaps so no paused second is subtracted twice
    for ps, pe in spans:
        if pe <= ps:
            continue
        if cur_e is not None and ps <= cur_e:
            cur_e = max(cur_e, pe)
            continue
        if cur_e is not None:
            total -= (cur_e - cur_s).total_seconds()
        cur_s, cur_e = ps, pe
    if cur_e is not None:
        total -= (cur_e - cur_s).total_seconds()
    return max(0.0, total)


def _working_seconds(sess: WorkSession, pauses, now: dt.datetime) -> float:
    """Ended sessions use the stored actual_minutes (authoritative, and legacy
    rows may not have parseable stamps); running ones are computed live."""
    if sess.ended_at:
        return (sess.actual_minutes or 0) * 60
    return _compute_working_seconds(sess, pauses, now)


def _interrupting_pauses(pauses) -> int:
    """Pauses that split the work: resumed and of non-zero length. The terminal
    pause of a session ended while paused is closed at its own paused_at
    (zero length) and does not count; neither does a currently-open pause."""
    return sum(1 for p in pauses if p.resumed_at and p.resumed_at > p.paused_at)


def _idle_anchor(sess: WorkSession, pauses) -> dt.datetime:
    cands = [_parse(sess.started_at)]
    if sess.last_checkin_at:
        cands.append(_parse(sess.last_checkin_at))
    cands += [_parse(p.resumed_at) for p in pauses if p.resumed_at]
    return max(cands)


def _apply_idle(s, sess: WorkSession, pauses, now: dt.datetime) -> bool:
    if sess.ended_at or _open_pause(pauses):
        return False
    anchor = _idle_anchor(sess, pauses)
    if now - anchor <= dt.timedelta(minutes=IDLE_CHECK_MIN + IDLE_GRACE_MIN):
        return False
    p = SessionPause(session_id=sess.id, reason="idle",
                     paused_at=_ts(anchor + dt.timedelta(minutes=IDLE_CHECK_MIN)))
    s.add(p)
    pauses.append(p)
    infra.log.info("session %s idle auto-paused at %s", sess.id, p.paused_at)
    return True


def _end_session(s, sess: WorkSession, when: dt.datetime, aborted=False, trigger="",
                 pauses=None):
    """Stamp ended_at + actual_minutes (= WORKING minutes). Ending while paused
    ends the work at the pause time: the open pause is closed at its own
    paused_at, so paused time is never counted."""
    pauses = _pauses_of(s, sess.id) if pauses is None else pauses
    op = _open_pause(pauses)
    if op:
        when = min(when, _parse(op.paused_at))
        op.resumed_at = op.paused_at
    sess.ended_at = _ts(when)
    sess.actual_minutes = round(_compute_working_seconds(sess, pauses, when) / 60, 2)
    sess.aborted = aborted
    if trigger:
        sess.abort_trigger = trigger


def _reconcile_sessions(s):
    """Lazy server-side upkeep of open sessions, run on every session read or
    mutation (and at startup):
      1. idle rule (auto-pause, backdated) for every running session;
      2. legacy kinds: the >SESSION_MAX_HOURS sweep (aborted, 'auto_close');
      3. kind='work': a session left PAUSED for >SESSION_MAX_HOURS is ended at
         its pause time (NOT aborted — its working time is real and it can
         still be counted by adding a recall). Running work sessions never
         need the 6h sweep: the idle rule caps them at 95 min past check-in."""
    with _SESSION_LOCK:
        s.commit()  # end any earlier read snapshot so we see other requests' writes
        _reconcile_locked(s)


def _reconcile_locked(s):
    now = _now()
    for sess in s.query(WorkSession).filter(WorkSession.ended_at == "").all():
        pauses = _pauses_of(s, sess.id)
        _apply_idle(s, sess, pauses, now)
        if sess.kind == "work":
            op = _open_pause(pauses)
            if op and now - _parse(op.paused_at) > dt.timedelta(hours=SESSION_MAX_HOURS):
                _end_session(s, sess, now, trigger="auto_end_paused", pauses=pauses)
                infra.log.info("session %s auto-ended after a long pause", sess.id)
        else:
            age_h = (now - _parse(sess.started_at)).total_seconds() / 3600
            if age_h > SESSION_MAX_HOURS:
                _end_session(s, sess, now, aborted=True, trigger="auto_close",
                             pauses=pauses)
                infra.log.info("session %s auto-closed (age %.1fh)", sess.id, age_h)
    s.commit()


def _sweep_open_sessions(s, close_all: bool):
    """Kept for compatibility. close_all=True aborts every open session;
    otherwise this is the normal lazy reconcile (idle rule + stale sweep)."""
    if not close_all:
        return _reconcile_sessions(s)
    now = _now()
    for sess in s.query(WorkSession).filter(WorkSession.ended_at == ""):
        _end_session(s, sess, now, aborted=True, trigger="auto_close")
    s.commit()


def _close_orphan_sessions():
    """Startup sweep: only sessions already stale (SESSION_MAX_HOURS+) when the
    process died are auto-aborted — NOT every open session unconditionally.

    Used to be close_all=True (kill everything on every restart), which meant
    ANY server restart mid-session — a Render redeploy, or the free tier's
    15-minute idle spin-down waking back up on the next request — instantly
    and permanently killed a struggle timer no matter how close to done it
    was. started_at survives a restart fine (Litestream replicates the DB);
    the session just needs to not be preemptively murdered for existing. The
    frontend reconciles against GET /api/sessions/current on mount instead."""
    s = SessionLocal()
    try:
        _reconcile_sessions(s)
    finally:
        s.close()


def _timer_honored(s, date: str) -> bool:
    """Legacy: a completed (not auto-aborted) struggle_timer session that met
    its planned minutes. No longer part of the streak rule (2026-12-03); still
    stored on day_log.timer_honored for compatibility."""
    return s.query(WorkSession).filter(
        WorkSession.date == date, WorkSession.kind == "struggle_timer",
        WorkSession.aborted.is_(False), WorkSession.ended_at != "",
        WorkSession.actual_minutes >= WorkSession.planned_minutes).count() > 0


def _is_counted(sess: WorkSession) -> bool:
    """A session's hours count iff it ended, has an area, and has a recall."""
    return bool(sess.ended_at and sess.area and (sess.recall or "").strip()
                and not sess.aborted)


def _is_active(sess: WorkSession) -> bool:
    """Active work = recall, or practice WITH a cold attempt. Practice without
    a cold attempt is passive (it lowers the week's active share)."""
    return sess.mode == "recall" or (sess.mode == "practice"
                                     and bool((sess.cold_attempt or "").strip()))


def _is_deep(sess: WorkSession, pauses, now) -> bool:
    return (not sess.aborted and _interrupting_pauses(pauses) == 0
            and _working_seconds(sess, pauses, now) >= DEEP_BLOCK_MIN * 60)


def _session_view(sess: WorkSession, pauses, now: dt.datetime) -> dict:
    d = sess.as_dict()
    running = not sess.ended_at
    op = _open_pause(pauses) if running else None
    ws = _working_seconds(sess, pauses, now)
    counted = _is_counted(sess)
    d.update({
        "running": running, "paused": bool(op),
        "paused_at": op.paused_at if op else None,
        "pause_reason": op.reason if op else None,
        "pauses": [p.as_dict() for p in pauses],
        "working_seconds": int(ws), "working_minutes": round(ws / 60, 2),
        "has_recall": bool((sess.recall or "").strip()),
        "has_cold_attempt": bool((sess.cold_attempt or "").strip()),
        "counted": counted, "active": _is_active(sess),
        "deep": _is_deep(sess, pauses, now),
        "deletable": (not counted) or ws < DELETE_MAX_MINUTES * 60,
        "quiz": _quiz_of(sess),
        "next_checkin_due_at": None, "auto_pause_at": None,
        "break_seconds": None, "suggested_break_seconds": None,
    })
    if running and not op:
        anchor = _idle_anchor(sess, pauses)
        d["next_checkin_due_at"] = _ts(anchor + dt.timedelta(minutes=IDLE_CHECK_MIN))
        d["auto_pause_at"] = _ts(anchor + dt.timedelta(
            minutes=IDLE_CHECK_MIN + IDLE_GRACE_MIN))
    if op:
        d["break_seconds"] = int(max(0, (now - _parse(op.paused_at)).total_seconds()))
        d["suggested_break_seconds"] = int(ws / 5)   # Flowmodoro: worked ÷ 5
    return d


def _quiz_of(sess: WorkSession) -> dict | None:
    try:
        return json.loads(sess.quiz) if sess.quiz else None
    except ValueError:
        return None


def _view(s, sess: WorkSession) -> dict:
    return _session_view(sess, _pauses_of(s, sess.id), _now())


def _clean_text(v: str | None, field: str, max_len: int) -> str:
    v = (v or "").strip()
    if len(v) > max_len:
        raise ValueError(f"{field} must be at most {max_len} characters")
    return v


def _valid_recall(v: str) -> str:
    v = (v or "").strip()
    if len(v) < MIN_RECALL_CHARS:
        raise ValueError(f"recall must be at least {MIN_RECALL_CHARS} characters "
                         "— write what you learned from memory")
    if len(v) > 10_000:
        raise ValueError("recall must be at most 10000 characters")
    return v


class SessionStart(BaseModel):
    kind: str = "work"
    planned_minutes: int | None = None
    notes: str | None = None
    task_id: int | None = None
    area: str | None = None
    mode: str | None = None
    cold_attempt: str | None = None

    @field_validator("kind")
    @classmethod
    def _kind(cls, v):
        if v not in SESSION_KINDS:
            raise ValueError(f"kind must be one of {', '.join(SESSION_KINDS)}")
        return v

    @field_validator("planned_minutes")
    @classmethod
    def _planned(cls, v):
        if v is not None and v <= 0:
            raise ValueError("planned_minutes must be positive")
        return v

    @field_validator("area")
    @classmethod
    def _area(cls, v):
        if v is not None and v not in AREAS:
            raise ValueError(f"area must be one of {', '.join(AREAS)}")
        return v

    @field_validator("mode")
    @classmethod
    def _mode(cls, v):
        if v is not None and v not in MODES:
            raise ValueError(f"mode must be one of {', '.join(MODES)}")
        return v

    @field_validator("cold_attempt")
    @classmethod
    def _cold(cls, v):
        return _clean_text(v, "cold_attempt", 10_000)

    @model_validator(mode="after")
    def _shape(self):
        if self.kind == "work":
            if not self.area or not self.mode:
                raise ValueError("a work session needs an area and a mode")
        elif self.planned_minutes is None:
            raise ValueError("planned_minutes is required for this kind")
        return self


class SessionEnd(BaseModel):
    notes: str | None = None
    recall: str | None = None

    @field_validator("recall")
    @classmethod
    def _recall(cls, v):
        return None if v is None or not v.strip() else _valid_recall(v)


class RecallIn(BaseModel):
    recall: str

    @field_validator("recall")
    @classmethod
    def _recall(cls, v):
        return _valid_recall(v)


class ColdAttemptIn(BaseModel):
    cold_attempt: str

    @field_validator("cold_attempt")
    @classmethod
    def _cold(cls, v):
        v = _clean_text(v, "cold_attempt", 10_000)
        if not v:
            raise ValueError("cold_attempt must not be empty")
        return v


def _load_session(s, sid: int) -> WorkSession:
    _reconcile_sessions(s)
    sess = s.get(WorkSession, sid)
    if not sess:
        raise HTTPException(404, "no such session")
    return sess


@app.get("/api/sessions/current")
def current_session(s=Depends(db)):
    """Backend-authoritative truth for 'is a session running' (reconciled first:
    idle rule + stale sweep, so this is never itself stale). Returns the open
    session's view — pause state, working_seconds, next_checkin_due_at — or
    null. See SESSION_LOG.md (2026-08-06 false-lock fix, 2026-12-03 redesign)."""
    _reconcile_sessions(s)
    sess = s.query(WorkSession).filter(WorkSession.ended_at == "").first()
    return _view(s, sess) if sess else None


@app.post("/api/sessions/start", status_code=201)
def start_session(body: SessionStart, s=Depends(db)):
    _reconcile_sessions(s)  # idle rule + retire stragglers before the check
    open_ = s.query(WorkSession).filter(WorkSession.ended_at == "").first()
    if open_:
        # Not a dead end: hand back the open session so the UI can offer
        # resume / end instead of an opaque "already running".
        return JSONResponse(status_code=409, content={
            "detail": "a session is already running — end it first",
            "open_session": _view(s, open_)})
    sess = WorkSession(date=today(), kind=body.kind,
                       planned_minutes=body.planned_minutes or 0,
                       started_at=_ts(_now()), notes=(body.notes or ""),
                       task_id=body.task_id, area=body.area, mode=body.mode,
                       cold_attempt=body.cold_attempt or "")
    s.add(sess)
    s.commit()
    return _view(s, sess)


@app.post("/api/sessions/{sid}/pause")
def pause_session(sid: int, s=Depends(db)):
    with _SESSION_LOCK:
        s.commit()
        return _pause_locked(s, sid)


def _pause_locked(s, sid: int):
    sess = _load_session(s, sid)
    pauses = _pauses_of(s, sid)
    if sess.ended_at:
        raise HTTPException(409, "session already ended")
    if _open_pause(pauses):
        raise HTTPException(409, "session is already paused")
    s.add(SessionPause(session_id=sid, paused_at=_ts(_now()), reason="manual"))
    s.commit()
    return _view(s, sess)


@app.post("/api/sessions/{sid}/resume")
def resume_session(sid: int, s=Depends(db)):
    sess = _load_session(s, sid)
    if sess.ended_at:
        raise HTTPException(409, "session already ended")
    with _SESSION_LOCK:
        s.commit()
        open_ps = [p for p in _pauses_of(s, sid) if p.resumed_at is None]
        if not open_ps:
            raise HTTPException(409, "session is not paused")
        stamp = _ts(_now())
        for p in open_ps:  # defensive: never leave a stray open pause behind
            p.resumed_at = stamp
        s.commit()
    return _view(s, sess)


@app.post("/api/sessions/{sid}/checkin")
def checkin_session(sid: int, s=Depends(db)):
    """Answer to "Still working?". Applied AFTER the idle rule, so a check-in
    that arrives past the 5-minute grace finds the session already paused (409)
    and the unattended time is not counted."""
    sess = _load_session(s, sid)
    if sess.ended_at:
        raise HTTPException(409, "session already ended")
    if _open_pause(_pauses_of(s, sid)):
        raise HTTPException(409, "session is paused — resume it instead")
    sess.last_checkin_at = _ts(_now())
    s.commit()
    return _view(s, sess)


@app.post("/api/sessions/{sid}/recall")
def set_recall(sid: int, body: RecallIn, s=Depends(db)):
    """From-memory recall, written after the session ends. Editable. A session
    only counts toward hours/habits once this is non-empty."""
    sess = _load_session(s, sid)
    if not sess.ended_at:
        raise HTTPException(409, "end the session before writing its recall")
    sess.recall = body.recall
    s.commit()
    return _view(s, sess)


@app.post("/api/sessions/{sid}/cold-attempt")
def set_cold_attempt(sid: int, body: ColdAttemptIn, s=Depends(db)):
    """Write/replace the cold attempt while the session is still open. Refused
    after end: a cold attempt written after the session is not cold."""
    sess = _load_session(s, sid)
    if sess.ended_at:
        raise HTTPException(409, "a cold attempt can't be added after the session ended")
    sess.cold_attempt = body.cold_attempt
    s.commit()
    return _view(s, sess)


@app.post("/api/sessions/{sid}/end")
def end_session(sid: int, body: SessionEnd | None = None, s=Depends(db)):
    sess = _load_session(s, sid)
    if sess.ended_at:
        raise HTTPException(409, "session already ended")
    if body and body.notes:
        sess.notes = body.notes
    if body and body.recall:
        sess.recall = body.recall
    _end_session(s, sess, _now())
    s.commit()
    return _view(s, sess)


@app.delete("/api/sessions/{sid}")
def delete_session(sid: int, s=Depends(db)):
    """Remove a mis-started session. Allowed iff the session is NOT counted
    (running, no area, or no recall yet) or has < DELETE_MAX_MINUTES working
    minutes. A counted session of real length is history and stays."""
    sess = _load_session(s, sid)
    pauses = _pauses_of(s, sid)
    if not _session_view(sess, pauses, _now())["deletable"]:
        raise HTTPException(409, f"a counted session of {DELETE_MAX_MINUTES}+ "
                                 "minutes can't be deleted")
    for p in pauses:
        s.delete(p)
    s.delete(sess)
    s.commit()
    return {"deleted": sid}


# ---------- quiz me (optional, never blocking; 2026-12-03 step 4) ----------
# 2–3 probing questions on a session's recall + one named gap, generated once
# and stored on the session (sessions.quiz, migration 027). The gap can be
# turned into tomorrow's spaced-repetition review through the same inert
# reflection-task path the tastelog sticking point uses.
QUIZ_GAP_Q = ("Quiz-me flagged this as the likely gap in your recall. Explain "
              "it now, from memory and in your own words — then reveal to compare.")


@app.post("/api/sessions/{sid}/quiz")
def quiz_session(sid: int, s=Depends(db)):
    sess = _load_session(s, sid)
    if not sess.ended_at or not (sess.recall or "").strip():
        raise HTTPException(409, "write the session's recall first — the quiz "
                                 "is built from it")
    if not sess.quiz:   # idempotent: stored once, never regenerated
        try:
            quiz = llm.recall_quiz(AREA_LABELS.get(sess.area, "unassigned"),
                                   sess.mode or sess.kind, sess.recall)
        except llm.LLMError as e:
            infra.log.warning("session %s: quiz failed: %s", sid, e)
            raise HTTPException(503, "Quiz unavailable right now")
        quiz["gap_review_id"] = None
        quiz["created_at"] = _ts(_now())
        sess.quiz = json.dumps(quiz)
        s.commit()
    return _view(s, sess)


@app.post("/api/sessions/{sid}/quiz/gap", status_code=201)
def quiz_gap_to_review(sid: int, s=Depends(db)):
    """Schedule the quiz's named gap as tomorrow's review. Idempotent: a second
    click returns the same review."""
    sess = _load_session(s, sid)
    quiz = _quiz_of(sess)
    if not quiz or not quiz.get("gap"):
        raise HTTPException(409, "no quiz on this session yet")
    rid = quiz.get("gap_review_id")
    if not (rid and s.get(Review, rid)):
        qs = "\n".join(f"- {q}" for q in quiz.get("questions", []))
        context = (f"GAP: {quiz['gap']}\n\nQuiz questions:\n{qs}\n\n"
                   f"Your recall ({AREA_LABELS.get(sess.area, 'unassigned')}, "
                   f"{sess.date}):\n{sess.recall}")
        review = _seed_retrieval_review(s, today(), "QUIZ GAP", quiz["gap"],
                                        context, QUIZ_GAP_Q)
        quiz["gap_review_id"] = review.id
        sess.quiz = json.dumps(quiz)
        s.commit()
    return _view(s, sess)


# ---------- tastelog (immutable end-of-day consolidation) ----------
# The end-of-day reflection: what you can explain now that you couldn't this
# morning (retrieval/consolidation), and the day's hardest sticking point. A
# non-empty sticking point is scheduled as tomorrow's spaced-repetition review.

# Fixed retrieval cue shown when a sticking-point review comes due.
STICKING_POINT_Q = ("Yesterday this was your hardest sticking point. Can you "
                    "resolve or explain it now, in your own words? If not, it recurs.")


class TasteLogIn(BaseModel):
    understood: str
    sticking_point: str = ""
    date: str | None = None

    @field_validator("understood")
    @classmethod
    def _understood(cls, v):
        v = v.strip()
        if not 10 <= len(v) <= 500:
            raise ValueError("understood must be 10–500 chars")
        return v

    @field_validator("sticking_point")
    @classmethod
    def _sp(cls, v):
        v = (v or "").strip()
        if v and not 10 <= len(v) <= 500:
            raise ValueError("sticking_point, if given, must be 10–500 chars")
        return v


def _seed_retrieval_review(s, date: str, label: str, cue_text: str,
                           artifact: str, question: str) -> Review:
    """Schedule free text as tomorrow's retrieval. It anchors to an inert
    `reflection` task (invisible in the fan/ticks, exempt from the gated cap,
    never transitions) purely so the existing FSRS review machinery — due list,
    reveal, self-grade, chaining — surfaces and schedules it unchanged. Used by
    the tastelog sticking point and the quiz-me gap."""
    tomorrow = (dt.date.fromisoformat(date) + dt.timedelta(days=1)).isoformat()
    cue = cue_text if len(cue_text) <= 100 else cue_text[:99] + "…"
    t = Task(date=date, title=f"{label} — {cue}", type="reflection")
    t.artifact = artifact
    t.question = question
    s.add(t)
    s.flush()  # need t.id for the review
    r = Review(source_task_id=t.id, due_date=tomorrow,
               fsrs_card_state=json.dumps(Card().to_dict()), status="due")
    s.add(r)
    s.flush()
    return r


def _seed_sticking_point_review(s, date: str, text: str):
    """Turn the day's sticking point into tomorrow's retrieval."""
    _seed_retrieval_review(s, date, "STICKING POINT", text, text, STICKING_POINT_Q)


@app.post("/api/tastelog", status_code=201)
def create_tastelog(body: TasteLogIn, s=Depends(db)):
    date = body.date or today()
    if s.get(TasteLog, date):
        raise HTTPException(409, "tastelog for this date is already written — immutable")
    s.add(TasteLog(date=date, understood=body.understood,
                   sticking_point=body.sticking_point))
    if body.sticking_point:
        _seed_sticking_point_review(s, date, body.sticking_point)
    s.commit()
    return s.get(TasteLog, date).as_dict()


@app.get("/api/tastelog")
def get_tastelog(date: str | None = None, s=Depends(db)):
    tl = s.get(TasteLog, date or today())
    return tl.as_dict() if tl else None


@app.get("/api/tastelog/verdict")
def tastelog_verdict(from_: str | None = Query(None, alias="from"),
                     to: str | None = None, s=Depends(db)):
    """Raw evidence only — per-arm tallies, aborted count, minutes by kind.
    No scores, no weights, no recommendation: a human decides on Oct 15."""
    try:
        to = to or today()
        from_ = from_ or (dt.date.fromisoformat(to) - dt.timedelta(days=6)).isoformat()
        dt.date.fromisoformat(from_)
    except ValueError:
        raise HTTPException(422, "from/to must be YYYY-MM-DD")
    drift = {a: 0 for a in ARMS}
    dread = {a: 0 for a in ARMS}
    # Only the retired drift/dread experiment rows carry arm attributions; new
    # reflection rows leave them "" and are simply not counted here.
    for tl in s.query(TasteLog).filter(TasteLog.date >= from_, TasteLog.date <= to):
        if tl.drift_arm in drift:
            drift[tl.drift_arm] += 1
        if tl.dread_arm in dread:
            dread[tl.dread_arm] += 1
    minutes: dict[str, float] = {}
    aborted = 0
    for x in s.query(WorkSession).filter(WorkSession.date >= from_, WorkSession.date <= to):
        aborted += bool(x.aborted)
        minutes[x.kind] = round(minutes.get(x.kind, 0.0) + (x.actual_minutes or 0.0), 2)
    return {"from": from_, "to": to, "drift": drift, "dread": dread,
            "aborted_sessions": aborted, "actual_minutes_by_kind": minutes}


# ---------- glossary (decoded notation; overloads surfaced, not deduped) ----------

def _is_decode(title: str) -> bool:
    return title.startswith("DECODE") or title.startswith("RECALL: DECODE")


def _glossary_lines(rows) -> list[str]:
    return [f"{g.symbol} : {g.type_annotation or '?'} — {g.meaning}"
            f" [{g.source_paper or '—'}]" for g in rows]


def _glossary_recent(s, n=15):
    return list(reversed(s.query(Glossary).order_by(Glossary.id.desc()).limit(n).all()))


def _glossary_matches(s, transcript: str, n=10):
    low = transcript.lower()
    out = []
    for g in s.query(Glossary).order_by(Glossary.id.desc()):
        if g.symbol.lower() in low or (g.meaning and g.meaning.lower() in low):
            out.append(g)
            if len(out) == n:
                break
    return out


def _insert_glossary(s, symbol, type_annotation, meaning, source_paper):
    """Returns (row, error). Exact (symbol+source) dup → error; a differing
    meaning for an existing symbol flags is_overload on the whole symbol set."""
    symbol, meaning = symbol.strip(), (meaning or "").strip()
    type_annotation, source_paper = (type_annotation or "").strip(), (source_paper or "").strip()
    if not symbol or not meaning:
        return None, "symbol and meaning are required"
    if s.query(Glossary).filter(Glossary.symbol == symbol,
                                Glossary.source_paper == source_paper).first():
        return None, "duplicate (symbol+source_paper)"
    same = s.query(Glossary).filter(Glossary.symbol == symbol).all()
    overload = any(r.meaning != meaning for r in same)
    g = Glossary(symbol=symbol, type_annotation=type_annotation, meaning=meaning,
                 source_paper=source_paper, first_seen_date=today(), is_overload=overload)
    if overload:
        for r in same:
            r.is_overload = True
    s.add(g)
    return g, None


_SEP_RE = re.compile(r"^:?-{2,}:?$")


def _parse_glossary_table(paste: str):
    """Yield ('ok', symbol, type, meaning, source) or ('bad', raw, reason) for
    each markdown table row `| symbol | type | meaning | source |`. Non-table
    lines, the header, and separator rows are skipped silently."""
    for raw in paste.splitlines():
        line = raw.strip()
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if cells and all(_SEP_RE.match(c) for c in cells if c != ""):
            continue  # |---|---| separator
        if cells and cells[0].lower() == "symbol":
            continue  # header row
        if len(cells) != 4:
            yield ("bad", line, f"expected 4 columns, got {len(cells)}")
            continue
        yield ("ok", *cells)


class GlossaryIn(BaseModel):
    symbol: str | None = None
    type_annotation: str | None = None
    meaning: str | None = None
    source_paper: str | None = None
    paste: str | None = None  # markdown table → bulk mode


@app.post("/api/glossary", status_code=201)
def add_glossary(body: GlossaryIn, s=Depends(db)):
    if body.paste:  # bulk mode: reject bad rows, accept the rest, report both
        added, rejected = [], []
        for parsed in _parse_glossary_table(body.paste):
            if parsed[0] == "bad":
                rejected.append({"row": parsed[1], "reason": parsed[2]})
                continue
            _, sym, typ, mean, src = parsed
            g, err = _insert_glossary(s, sym, typ, mean, src)
            if err:
                rejected.append({"row": " | ".join([sym, typ, mean, src]), "reason": err})
            else:
                s.flush()  # so a repeat symbol later in the paste sees this one
                added.append(g.as_dict())
        s.commit()
        return {"added": added, "rejected": rejected}
    g, err = _insert_glossary(s, body.symbol or "", body.type_annotation,
                              body.meaning, body.source_paper)
    if err == "duplicate (symbol+source_paper)":
        raise HTTPException(409, err)
    if err:
        raise HTTPException(422, err)
    s.commit()
    return g.as_dict()


@app.get("/api/glossary")
def search_glossary(q: str | None = None, s=Depends(db)):
    query = s.query(Glossary)
    if q:
        like = f"%{q}%"
        query = query.filter(Glossary.symbol.ilike(like) | Glossary.meaning.ilike(like))
    return [g.as_dict() for g in query.order_by(Glossary.id.desc())]


@app.get("/api/vocab")
def vocab_ledger(s=Depends(db)):
    """Cumulative vocabulary error profile. Grouped by (term_used, term_meant)
    with a repeat count so a recurring confusion outweighs a one-off. Count
    desc, then most-recent first among equal counts. Read-only — the flags are
    written only by llm._record() when the examiner emits a VOCAB_FLAG line."""
    groups: dict[tuple[str, str], dict] = {}
    for v in s.query(VocabFlag).order_by(VocabFlag.id).all():
        key = (v.term_used, v.term_meant)
        g = groups.get(key)
        if g is None:
            groups[key] = g = {"term_used": v.term_used, "term_meant": v.term_meant,
                               "count": 0, "last_date": v.date, "sources": set()}
        g["count"] += 1
        if v.date >= g["last_date"]:
            g["last_date"] = v.date
        g["sources"].add(v.source)
    out = [{"term_used": g["term_used"], "term_meant": g["term_meant"],
            "count": g["count"], "last_date": g["last_date"],
            "sources": sorted(g["sources"])} for g in groups.values()]
    out.sort(key=lambda g: (g["count"], g["last_date"]), reverse=True)
    return out


# ---------- day close / week / history ----------

def _fmt_minutes(m: float) -> str:
    m = int(round(m))
    return f"{m // 60}h {m % 60:02d}m" if m >= 60 else f"{m}m"


def _summary(s, date: str) -> str:
    """Day-close line. Leads with counted session time (the redesign's core).
    Gated/simple task parts appear only when that day had such tasks; the
    verbal drill is optional now, so its absence is no longer flagged."""
    sess = s.query(WorkSession).filter(WorkSession.date == date).all()
    counted = [w for w in sess if _is_counted(w)]
    gated = s.query(Task).filter(Task.date == date, Task.type == "gated").all()
    simple = s.query(Task).filter(Task.date == date, Task.type == "simple").all()
    verbal = (s.query(Recording)
              .filter(Recording.date == date, Recording.audit_viewed).count() > 0)
    nice = dt.date.fromisoformat(date).strftime("%b %-d")
    parts = [f"{_fmt_minutes(sum(w.actual_minutes or 0 for w in counted))} counted "
             f"({len(counted)}/{len(sess)} sessions)" if sess else "no sessions"]
    if gated:
        parts.append(f"{sum(t.status == 'passed' for t in gated)}/{len(gated)} gated passed")
    if simple:
        parts.append(f"{sum(t.status == 'done' for t in simple)}/{len(simple)} simple done")
    if verbal:
        parts.append("verbal done")
    return f"{nice}: " + ", ".join(parts)


def _ping(line: str) -> bool:
    """Append the day-close line to public_log.md. Never raises.

    Telegram delivery is disabled (owner doesn't use it, 2026-12-03). The code
    is kept behind GATEKEEPER_TELEGRAM=1 so it can be re-enabled without a diff.
    """
    token, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if os.getenv("GATEKEEPER_TELEGRAM") == "1" and token and chat:
        try:
            r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                              json={"chat_id": chat, "text": line}, timeout=10)
            if r.status_code == 200:
                infra.log.info("telegram ping ok: %s", line)
                return True
            infra.log.error("telegram HTTP %s — falling back to public_log", r.status_code)
        except requests.RequestException:
            infra.log.exception("telegram unreachable — falling back to public_log")
    try:
        with open(infra.PUBLIC_LOG, "a") as f:
            f.write(line + "\n")
        infra.log.info("public_log ping: %s", line)
    except OSError:
        infra.log.exception("public_log write failed — summary only in day_log")
    return False


# ---------- quality streak (computed ONLY here, server-side, at day close) ----------

def _grace_used_this_week(s, date: str) -> bool:
    """Has a grace token already been spent on an earlier day of the SAME ISO week?"""
    iy, iw, _ = dt.date.fromisoformat(date).isocalendar()
    for row in (s.query(DayLog)
                .filter(DayLog.date < date, DayLog.grace_used.is_(True))):
        ry, rw, _ = dt.date.fromisoformat(row.date).isocalendar()
        if (ry, rw) == (iy, iw):
            return True
    return False


def _streak_values(s, date: str, streak_day: bool) -> dict:
    """Streak accumulation given whether `date` is a clean day (see _clean_day)
    + PRIOR day_logs. Grace logic is unchanged from the 2026-07-11 design."""
    streak_day = bool(streak_day)
    prev = (s.query(DayLog).filter(DayLog.date < date)
            .order_by(DayLog.date.desc()).first())
    prev_current = prev.current_streak if prev else 0
    prev_longest = prev.longest_streak if prev else 0

    grace_used = False
    if streak_day:
        current = prev_current + 1
    elif not _grace_used_this_week(s, date):
        grace_used = True          # first miss this ISO week: streak survives
        current = prev_current
    else:
        current = 0                # second miss this week: streak breaks
    return {"streak_day": streak_day, "grace_used": grace_used,
            "current_streak": current,
            "longest_streak": max(prev_longest, current)}


CLEAN_DAY_KEYS = ("counted_session", "recall_notes", "reviews_clear", "deep_block")


def _clean_day(s, date: str) -> dict:
    """Clean day (2026-12-03 rule): ≥1 counted session AND every finished
    session has a recall note AND the review queue is clear AND one unbroken
    deep block. Supersedes timer_honored / failed_final / overdue>2."""
    habits = {h["key"]: h for h in _habits_for_dates(s, [date])[date]}
    counted = habits["recall_notes"]["counted_sessions"]
    conds = [
        {"key": "counted_session", "met": counted > 0, "fixable": True,
         "label": "At least one counted session (ended, with a recall note)",
         "detail": f"{counted} counted"},
    ] + [{"key": k, "met": habits[k]["status"] == "met", "fixable": True,
          "label": habits[k]["label"], "detail": habits[k]["detail"]}
         for k in ("recall_notes", "reviews_clear", "deep_block")]
    return {"clean": all(c["met"] for c in conds), "conditions": conds}


def _close_line(s, date: str, sv: dict, clean: dict | None = None) -> str:
    """The ping/day_log line: base summary + reviews due + streak numbers +
    clean-day verdict, and a TASTELOG MISSING flag when the day had sessions
    but no reflection row."""
    line = (f"{_summary(s, date)}, {_reviews_due_count(s, date)} reviews due"
            f" · streak {sv['current_streak']} (best {sv['longest_streak']})")
    if clean is not None:
        missing = [c["key"].replace("_", " ") for c in clean["conditions"] if not c["met"]]
        line += " · clean day" if not missing else f" · not clean: {', '.join(missing)}"
    has_sessions = s.query(WorkSession).filter(WorkSession.date == date).count() > 0
    if has_sessions and not s.get(TasteLog, date):
        line += " · TASTELOG MISSING"
    return line


class DayCloseIn(BaseModel):
    # Legacy compatibility only: stored on day_log.timer_honored, no longer
    # part of the streak rule (2026-12-03).
    timer_honored: bool | None = None


@app.post("/api/day/close")
def close_day(body: DayCloseIn | None = None, s=Depends(db)):
    date = today()
    _reconcile_sessions(s)
    row = s.get(DayLog, date)
    th = (body.timer_honored if body and body.timer_honored is not None
          else _timer_honored(s, date))
    clean = _clean_day(s, date)
    sv = _streak_values(s, date, clean["clean"])
    line = _close_line(s, date, sv, clean)
    if row and row.summary_line == line:  # idempotent: same state, no second ping
        return {"summary_line": line, "pinged": row.pinged, "already_closed": True,
                "current_streak": sv["current_streak"],
                "longest_streak": sv["longest_streak"],
                "streak_day": sv["streak_day"], "conditions": clean["conditions"]}
    pinged = _ping(line)
    row = row or DayLog(date=date)
    row.summary_line, row.pinged, row.timer_honored = line, pinged, th
    row.streak_day, row.grace_used = sv["streak_day"], sv["grace_used"]
    row.current_streak, row.longest_streak = sv["current_streak"], sv["longest_streak"]
    s.merge(row)
    s.commit()
    infra.backup(DB_PATH, date)  # never blocks: backup() swallows its own errors
    return {"summary_line": line, "pinged": pinged, "already_closed": False,
            "current_streak": sv["current_streak"],
            "longest_streak": sv["longest_streak"],
            "streak_day": sv["streak_day"], "conditions": clean["conditions"]}


def _streak_dict(s) -> dict:
    row = s.query(DayLog).order_by(DayLog.date.desc()).first()
    # closed_today: backend truth for "is today's file already closed".
    return {"current_streak": row.current_streak if row else 0,
            "longest_streak": row.longest_streak if row else 0,
            "closed_today": bool(row and row.date == today())}


@app.get("/api/streak")
def streak(s=Depends(db)):
    return _streak_dict(s)


@app.get("/api/streak/today")
def streak_today(s=Depends(db)):
    """The clean-day conditions, evaluated PROVISIONALLY for today. Read-only
    and NON-PERSISTING (writing a day_log row here would make `_catch_up` treat
    today as already closed). Every condition is still fixable today."""
    _reconcile_sessions(s)
    date = today()
    clean = _clean_day(s, date)
    return {"date": date, "streak_day": clean["clean"],
            "grace_available": not _grace_used_this_week(s, date),
            "conditions": clean["conditions"]}


# ---------- habits (computed from data, never self-reported) ----------

HABIT_LABELS = {
    "recall_notes": "Recall note after every session",
    "cold_attempt": "Cold attempt before solutions (practice)",
    "reviews_clear": "Review queue cleared",
    "deep_block": f"One unbroken deep block (≥{DEEP_BLOCK_MIN} min, no pause)",
    "mistakes_logged": "Mistake log",
}
REQUIRED_HABITS = ("recall_notes", "cold_attempt", "reviews_clear", "deep_block")


def _local_date_of_ts(ts: str) -> str | None:
    try:
        return clock.local_date_of(_parse(ts))
    except (TypeError, ValueError):
        return None


def _reviews_due_on(reviews, date: str) -> int:
    """How many reviews were due (unreviewed) at the end of `date`: due_date ≤
    date and either still due, or graded on a LATER local date. For today this
    equals _reviews_due_count; for past days it is the historical truth."""
    n = 0
    for r in reviews:
        if r.due_date > date:
            continue
        if r.status == "due":
            n += 1
        elif r.graded_at:
            g = _local_date_of_ts(r.graded_at)
            if g and g > date:
                n += 1
    return n


def _habits_for_dates(s, dates: list[str]) -> dict[str, list[dict]]:
    """Batch-compute the five habits for each date. Status per habit:
    'met' | 'unmet' | 'n/a' (cold_attempt with no practice) | 'info'
    (mistakes_logged — informational, never required) | 'future'."""
    if not dates:
        return {}
    lo, hi, now, tdy = min(dates), max(dates), _now(), today()
    sess_all = (s.query(WorkSession)
                .filter(WorkSession.date >= lo, WorkSession.date <= hi).all())
    pauses = _pauses_by_session(s, [w.id for w in sess_all])
    reviews = s.query(Review).filter(Review.due_date <= hi).all()
    mistakes = s.query(Mistake).filter(Mistake.date >= lo, Mistake.date <= hi).all()
    # Days before the first area-tagged session predate the tracker: show them
    # as n/a rather than a wall of misses (2026-12-03, orchestrator review).
    started = (s.query(func.min(WorkSession.date))
               .filter(WorkSession.area.isnot(None)).scalar()) or tdy
    out = {}
    for d in dates:
        if d > tdy:
            out[d] = [{"key": k, "label": HABIT_LABELS[k], "status": "future",
                       "detail": "", "required": k in REQUIRED_HABITS}
                      for k in HABIT_LABELS]
            continue
        day = [w for w in sess_all if w.date == d and not w.aborted]
        ended = [w for w in day if w.ended_at]
        with_recall = [w for w in ended if (w.recall or "").strip()]
        counted = sum(1 for w in ended if _is_counted(w))
        practice = [w for w in day if w.mode == "practice"]
        cold = [w for w in practice if (w.cold_attempt or "").strip()]
        due = _reviews_due_on(reviews, d)
        deep = [w for w in day if _is_deep(w, pauses[w.id], now)]
        best = max((_working_seconds(w, pauses[w.id], now) for w in day
                    if _interrupting_pauses(pauses[w.id]) == 0), default=0) / 60
        n_mist = sum(1 for m in mistakes if m.date == d)
        rows = [
            {"key": "recall_notes",
             "status": "met" if ended and len(with_recall) == len(ended) else "unmet",
             "detail": (f"{len(with_recall)}/{len(ended)} sessions have a recall note"
                        if ended else "no finished session yet"),
             "counted_sessions": counted},
            {"key": "cold_attempt",
             "status": "n/a" if not practice else
                       ("met" if len(cold) == len(practice) else "unmet"),
             "detail": (f"{len(cold)}/{len(practice)} practice sessions had one"
                        if practice else "no practice sessions")},
            {"key": "reviews_clear", "status": "met" if due == 0 else "unmet",
             "detail": f"{due} due" if due else "queue clear"},
            {"key": "deep_block", "status": "met" if deep else "unmet",
             "detail": f"longest unbroken block {int(best)} min"},
            {"key": "mistakes_logged", "status": "info",
             "detail": f"{n_mist} logged", "count": n_mist},
        ]
        if d < started:  # session-based habits didn't exist yet that day
            for r in rows:
                if r["key"] in ("recall_notes", "cold_attempt", "deep_block"):
                    r["status"], r["detail"] = "n/a", "before tracking started"
        for r in rows:
            r["label"] = HABIT_LABELS[r["key"]]
            r["required"] = r["key"] in REQUIRED_HABITS
        out[d] = rows
    return out


def _habit_pct(grid: dict[str, list[dict]]) -> float | None:
    """Share of applicable required-habit cells met (n/a, info, future excluded)."""
    cells = [h for rows in grid.values() for h in rows
             if h["required"] and h["status"] in ("met", "unmet")]
    return round(sum(h["status"] == "met" for h in cells) / len(cells), 3) if cells else None


def _opt(fn, default):
    """Run an optional-table section; skip (not crash) if its table is absent."""
    try:
        return fn()
    except Exception:
        infra.log.exception("export: optional section skipped")
        return default


def _by_date(rows):
    g: dict[str, list] = {}
    for r in rows:
        g.setdefault(r.date, []).append(r)
    return g


def _export_markdown(s, from_: str, to: str) -> str:
    """The weekly artifact. Core tables (tasks/recordings/day_log/vocab/drift/
    audit) are always present; sessions, tastelog and syntheses are optional and
    each wrapped so a build without them still assembles."""
    dset = {d for (d,) in s.query(Task.date).filter(Task.type != "reflection")
            .union(s.query(Recording.date)).union(s.query(DayLog.date))}
    dset |= _opt(lambda: {d for (d,) in s.query(WorkSession.date)}, set())
    dset |= _opt(lambda: {d for (d,) in s.query(TasteLog.date)}, set())
    dates = sorted(d for d in dset if from_ <= d <= to)
    sessions = _opt(lambda: _by_date(s.query(WorkSession).order_by(WorkSession.id)), {})
    tastes = _opt(lambda: {tl.date: tl for tl in s.query(TasteLog)}, {})

    out = [f"# Gatekeeper {from_} → {to}", ""]
    for date in dates:
        log = s.get(DayLog, date)
        head = f"## {date}"
        if log:
            head += f" — {log.summary_line}" + (" *(closed late)*" if log.late else "")
        else:
            head += " — never closed"
        out.append(head)
        for t in (s.query(Task).filter(Task.date == date, Task.type != "reflection")
                  .order_by(Task.id)):
            line = f"- [{t.status}] ({t.type}) {t.title}"
            if t.verdict:
                line += f" — {t.verdict}: {t.reason}"
            out.append(line)
        for r in s.query(Recording).filter(Recording.date == date).order_by(Recording.id):
            line = (f"- [recording:{r.status}] {r.duration_sec}s, "
                    f"audit {'read' if r.audit_viewed else 'UNREAD'}")
            if r.wpm is not None:
                line += (f" — {r.wpm} wpm, {r.fillers_per_min} fillers/min, "
                         f"unique ratio {r.unique_ratio}")
                if r.longest_silence_sec is not None:
                    line += f", longest silence {r.longest_silence_sec}s"
            out.append(line)
        for sess in sessions.get(date, []):
            actual = "—" if sess.actual_minutes is None else sess.actual_minutes
            line = f"- [session:{sess.kind}] {actual}/{sess.planned_minutes} min"
            if sess.aborted:
                line += f" ABORTED ({sess.abort_trigger})"
            out.append(line)
        tl = tastes.get(date)
        if tl and (tl.understood or tl.sticking_point):
            line = f"- [reflection] understood: {tl.understood or '—'}"
            if tl.sticking_point:
                line += f" | stuck: {tl.sticking_point}"
            out.append(line)
        elif tl:  # legacy drift/dread experiment rows
            out.append(f"- [tastelog] drift→{tl.drift_arm}, dread→{tl.dread_arm}: {tl.one_liner}")
        out.append("")

    flags = s.query(VocabFlag).order_by(VocabFlag.id).all()
    out.append("## Vocabulary ledger (cumulative error profile)")
    out += [f"- '{v.term_used}' used for '{v.term_meant}' — {v.date} ({v.source})"
            for v in flags] or ["- (empty)"]
    out.append("")
    out.append("## Drift report (independent re-grades that flipped PASS → FAIL)")
    drifts = s.query(DriftReport).filter(DriftReport.date >= from_,
                                         DriftReport.date <= to).all()
    out += [f"- {d.date}: task {d.task_id} → {d.new_verdict} — {d.new_reason} "
            f"(original pass reason: {d.original_reason})" for d in drifts] \
        or ["- no drift detected"]
    out.append("")
    out.append("## Evaluator audit trail")
    calls = (s.query(LLMCall).filter(LLMCall.ts >= from_, LLMCall.ts <= to + "T~")
             .order_by(LLMCall.id).all())
    for purpose in sorted({c.purpose for c in calls}):
        n = sum(c.purpose == purpose for c in calls)
        out.append(f"- {purpose}: {n} call(s)")
    out += [f"  - {c.ts} {c.purpose}"
            + (f" task {c.task_id}" if c.task_id else "")
            + (f" → {c.parsed_verdict}" if c.parsed_verdict else "")
            for c in calls] or ["- no calls in range"]
    syn = _opt(lambda: s.query(Synthesis).filter(Synthesis.week_start >= from_,
               Synthesis.week_start <= to).order_by(Synthesis.week_start).all(), [])
    if syn:
        out += ["", "## Weekly synthesis"]
        for x in syn:
            out += [f"### Week of {x.week_start} (generated {x.created_at})", x.content]
    return "\n".join(out)


@app.get("/api/export")
def export(from_: str | None = Query(None, alias="from"),
           to: str | None = None, s=Depends(db)):
    """Weekly-review artifact: day logs + task outcomes as markdown."""
    try:
        to = to or today()
        from_ = from_ or (dt.date.fromisoformat(to) - dt.timedelta(days=6)).isoformat()
        dt.date.fromisoformat(from_)
    except ValueError:
        raise HTTPException(422, "from/to must be YYYY-MM-DD")
    return PlainTextResponse(_export_markdown(s, from_, to), media_type="text/markdown")


@app.get("/api/week/plan")
def week_plan():
    """The hand-edited week.yaml plan (was GET /api/week before 2026-12-03;
    that path now serves the time-tracker week view)."""
    try:
        return yaml.safe_load((ROOT / "week.yaml").read_text()) or {}
    except FileNotFoundError:
        return {}


# ---- editable current-week theme ----------------------------------------
# week.yaml's theme is the plan's default and can go stale (its week_of drifts
# out of the current week). The owner can override it with their own text; the
# label is computed from TODAY's ISO week so it's never a stale number.
_THEME_KEY = "week_theme"


@app.get("/api/theme")
def get_theme(s=Depends(db)):
    row = s.get(AppSetting, _THEME_KEY)
    plan = ((week_plan().get("themes") or [""]) or [""])[0]
    custom = row.value if (row and row.value) else None
    return {"theme": custom if custom is not None else plan,
            "custom": custom is not None,
            "plan_theme": plan,
            "week": dt.date.fromisoformat(today()).isocalendar()[1]}


class ThemeIn(BaseModel):
    theme: str


@app.put("/api/theme")
def set_theme(body: ThemeIn, s=Depends(db)):
    """Set the owner's own theme. An empty string clears the override, reverting
    to the plan's week.yaml theme."""
    text = body.theme.strip()
    row = s.get(AppSetting, _THEME_KEY)
    if not text:                                   # clear → revert to plan
        if row:
            s.delete(row)
    elif row:
        row.value = text
    else:
        s.add(AppSetting(key=_THEME_KEY, value=text))
    s.commit()
    return get_theme(s)


@app.get("/api/history")
def history(s=Depends(db)):
    # A day with only an end-of-day reflection (no task/recording) still belongs
    # in History, so union in tastelog dates — but NOT reflection anchor tasks
    # (those would double-count and, in _catch_up, spuriously late-close a day).
    # DayLog dates are unioned in too: a day that was closed (even with only a
    # timer or reflection) is part of the record and must show in History and
    # feed the momentum grid, not vanish just because it filed no Task.
    dates = sorted({d for (d,) in s.query(Task.date)
                    .filter(Task.type != "reflection").union(s.query(Recording.date))
                    .union(s.query(TasteLog.date)).union(s.query(DayLog.date))}, reverse=True)
    out = []
    for date in dates:
        recs = []
        for r in s.query(Recording).filter(Recording.date == date).order_by(Recording.id):
            recs.append(_recording_dict(r))
        log = s.get(DayLog, date)
        try:  # per-day focus minutes from completed, non-aborted work sessions
            _sess = s.query(WorkSession).filter(WorkSession.date == date).all()
            focus_minutes = round(sum((w.actual_minutes or 0) for w in _sess
                                      if not w.aborted and w.actual_minutes), 1)
        except Exception:
            focus_minutes = 0
        tl = s.get(TasteLog, date)
        reflection = None
        if tl and (tl.understood or tl.sticking_point or tl.one_liner):
            # understood is the live field; fall back to the legacy one_liner so
            # old drift/dread-era rows still show their line.
            reflection = {"understood": tl.understood or tl.one_liner,
                          "sticking_point": tl.sticking_point}
        out.append({"date": date,
                    "tasks": [t.as_dict() for t in
                              s.query(Task).filter(Task.date == date,
                                                   Task.type != "reflection").order_by(Task.id)],
                    "recordings": recs,
                    "reflection": reflection,
                    "summary_line": log.summary_line if log else None,
                    "streak_day": bool(log.streak_day) if log else None,
                    "grace_used": bool(log.grace_used) if log else None,
                    "current_streak": log.current_streak if log else None,
                    "focus_minutes": focus_minutes})
    return out


# ---- roadmap (read-only 90-day case strategy) ---------------------------
# The plan lives in roadmap.json at the repo root; ROADMAP_PATH overrides it.
# A missing or malformed file yields an empty roadmap rather than a 500, so the
# ROADMAP tab shows a clean "no roadmap on file" state instead of an error.
def _roadmap_json() -> dict:
    path = Path(os.getenv("ROADMAP_PATH", str(ROOT / "roadmap.json")))
    if not path.exists():  # e.g. a stale ROADMAP_PATH left in a host dashboard
        path = ROOT / "roadmap.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}


def _roadmap_ticket_ids(data: dict) -> set[str]:
    return {t["id"] for p in data.get("phases", []) for t in p.get("tickets", [])
            if "id" in t}


def _valid_date(value: str) -> bool:
    try:
        dt.date.fromisoformat(value)
        return True
    except ValueError:
        return False


@app.get("/api/roadmap")
def roadmap(s=Depends(db)):
    """The plan (roadmap.json) merged with per-ticket DB state. Each ticket
    gains `status`/`done_date` and an EFFECTIVE `deadline`: the user's override
    when set, the user's explicit clear ('' = no deadline) when cleared, else
    the plan's own deadline. `plan_deadline` preserves the original so the UI
    can offer 'revert to plan'."""
    data = _roadmap_json()
    if not data.get("meta"):
        return {"meta": None, "phases": []}
    state = {r.ticket_id: r for r in s.query(RoadmapTicket).all()}
    for p in data.get("phases", []):
        for t in p.get("tickets", []):
            row = state.get(t.get("id"))
            t["plan_deadline"] = t.get("deadline")
            t["status"] = row.status if row else "open"
            t["done_date"] = row.done_date if row else ""
            if row is not None and row.deadline is not None:
                t["deadline"] = row.deadline  # override or explicit clear ('')
    return {"meta": data.get("meta"), "phases": data.get("phases", [])}


class RoadmapTicketUpdate(BaseModel):
    status: str | None = None            # 'open' | 'done'
    deadline: str | None = None          # a YYYY-MM-DD date, or '' for no deadline
    revert_deadline: bool = False        # drop the override, use the plan's date

    @field_validator("status")
    @classmethod
    def _status(cls, v):
        if v is not None and v not in ("open", "done"):
            raise ValueError("status must be 'open' or 'done'")
        return v


@app.post("/api/roadmap/tickets/{ticket_id}")
def update_roadmap_ticket(ticket_id: str, body: RoadmapTicketUpdate,
                          s=Depends(db)):
    if ticket_id not in _roadmap_ticket_ids(_roadmap_json()):
        raise HTTPException(404, "no such ticket in roadmap.json")
    if body.deadline not in (None, "") and not _valid_date(body.deadline):
        raise HTTPException(422, "deadline must be YYYY-MM-DD or '' to clear")
    row = s.get(RoadmapTicket, ticket_id)
    if row is None:
        row = RoadmapTicket(ticket_id=ticket_id)
        s.add(row)
    if body.status is not None:
        row.status = body.status
        row.done_date = today() if body.status == "done" else ""
    if body.revert_deadline:
        row.deadline = None                       # fall back to the plan's date
    elif body.deadline is not None:
        row.deadline = body.deadline              # set, or '' to clear
    row.updated_ts = clock.now_utc().isoformat(timespec="seconds")
    s.commit()
    return {"ticket_id": ticket_id, "status": row.status,
            "done_date": row.done_date, "deadline": row.deadline}


@app.post("/api/roadmap/reset")
def reset_roadmap(s=Depends(db)):
    """Clear the stale all-overdue state in one move: every ticket goes back to
    'open' with NO deadline (''), so nothing reads overdue and the user can set
    fresh deadlines. Upserts a row per ticket so the clear is explicit, not a
    fallthrough to the plan's (past) dates."""
    ids = _roadmap_ticket_ids(_roadmap_json())
    now = clock.now_utc().isoformat(timespec="seconds")
    existing = {r.ticket_id: r for r in s.query(RoadmapTicket).all()}
    for tid in ids:
        row = existing.get(tid) or RoadmapTicket(ticket_id=tid)
        row.status, row.done_date, row.deadline, row.updated_ts = "open", "", "", now
        s.add(row)
    s.commit()
    return {"reset": len(ids)}


# ---- daily operating protocol (read-only) -------------------------------
# The daily routine lives in Daily_protocol.json at the repo root;
# PROTOCOL_PATH overrides it. A missing/malformed file yields {} so the
# PROTOCOL tab shows a clean empty state rather than a 500.
@app.get("/api/protocol")
def protocol():
    path = Path(os.getenv("PROTOCOL_PATH", str(ROOT / "Daily_protocol.json")))
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}


# ---- daily habits (the non-negotiables, made tickable) --------------------
# The protocol's own motto is "track inputs, not outcomes" — a non-negotiable
# IS an input, so ticking one is the motto's purest expression, not a departure
# from it. The habit definitions stay in Daily_protocol.json (single source of
# truth for what the rules ARE); only the ticks live in the DB.
HABIT_WINDOW = 7  # days shown in the per-habit strip


def _habit_defs() -> list[dict]:
    """The non-negotiables, in file order. Ids are required and stable."""
    out = []
    for i, n in enumerate(protocol().get("non_negotiables", [])):
        hid = n.get("id") or f"nn{i + 1}"
        out.append({"id": hid, "title": n.get("title", ""),
                    "explanation": n.get("explanation", "")})
    return out


def _habit_streak(done_dates: set[str], date: str) -> int:
    """Consecutive days ending at `date`. Today not being ticked YET doesn't
    break the streak — a day is only a miss once it's over, so we start the walk
    at yesterday when today is unticked. Otherwise every morning would show 0
    and the number would be useless as a motivator."""
    d = dt.date.fromisoformat(date)
    if date not in done_dates:
        d -= dt.timedelta(days=1)
    n = 0
    while d.isoformat() in done_dates:
        n += 1
        d -= dt.timedelta(days=1)
    return n


@app.get("/api/habits")
def habits(s=Depends(db)):
    """Today's non-negotiables with tick state, streak, and a 7-day strip.
    `target_pct` comes from the protocol's own success_bar ("70% of days") — the
    UI marks it so the bar reads as 'the system is working', not 'you failed to
    hit 100%'."""
    date = today()
    defs = _habit_defs()
    ids = [h["id"] for h in defs]
    rows = (s.query(HabitLog)
            .filter(HabitLog.habit_id.in_(ids), HabitLog.done.is_(True)).all()
            if ids else [])
    by_habit: dict[str, set[str]] = {}
    for r in rows:
        by_habit.setdefault(r.habit_id, set()).add(r.date)

    window = [(dt.date.fromisoformat(date) - dt.timedelta(days=i)).isoformat()
              for i in range(HABIT_WINDOW - 1, -1, -1)]
    out = []
    for h in defs:
        done_dates = by_habit.get(h["id"], set())
        out.append({**h,
                    "done": date in done_dates,
                    "streak": _habit_streak(done_dates, date),
                    "week": [{"date": d, "done": d in done_dates} for d in window]})
    done_today = sum(h["done"] for h in out)
    return {"date": date, "habits": out,
            "done_today": done_today, "total": len(out),
            "target_pct": _target_pct()}


def _target_pct() -> int:
    """Parse the first percentage out of the protocol's success_bar sentence
    ('Hitting 70% of days = the system is working'). Falls back to 70 — the
    point is that the bar has a realistic mark, never that it demands 100%."""
    m = re.search(r"(\d{1,3})\s*%", protocol().get("success_bar", "") or "")
    return int(m.group(1)) if m else 70


class HabitToggle(BaseModel):
    done: bool | None = None  # omitted = flip whatever it is now


@app.post("/api/habits/{habit_id}/toggle")
def toggle_habit(habit_id: str, body: HabitToggle | None = None, s=Depends(db)):
    if habit_id not in {h["id"] for h in _habit_defs()}:
        raise HTTPException(404, "no such habit in Daily_protocol.json")
    date = today()
    row = s.get(HabitLog, {"date": date, "habit_id": habit_id})
    want = (not (row.done if row else False)) if (body is None or body.done is None) \
        else body.done
    if row is None:
        row = HabitLog(date=date, habit_id=habit_id)
        s.add(row)
    row.done = want
    row.ts = clock.now_utc().isoformat(timespec="seconds")
    s.commit()
    return {"habit_id": habit_id, "date": date, "done": row.done}


# ---------- time tracker: Today / Week / targets / checkpoints / mistakes ----------
# (2026-12-03 redesign, see REDESIGN_PLAN.md). Everything here is computed
# server-side from sessions + pauses + reviews; the client only displays.

AREA_LABELS = {"dsa": "DSA", "ml_depth": "ML depth", "project": "Project",
               "other": "Other"}
# Targets are no longer shown in the UI (owner: measure only); kept so they
# can return without a migration. Hours from the eight-week plan.
DEFAULT_TARGETS = {"dsa": 14, "ml_depth": 16, "project": 16, "other": 0}
PLACEHOLDER_CHECKPOINTS = [
    ("dsa", "Sunday timed contest — record rank and what you couldn't solve"),
    ("ml_depth", "Pass this week's Saturday exit test"),
    ("project", "Progress on this fortnight's project milestone"),
]
MAX_CHECKPOINTS_PER_AREA = 3
MIN_REVIEW_NOTES_CHARS = 20
PAST_WEEKS = 8


def _week_start(date: str) -> str:
    d = dt.date.fromisoformat(date)
    return (d - dt.timedelta(days=d.weekday())).isoformat()


def _week_dates(ws: str) -> list[str]:
    d = dt.date.fromisoformat(ws)
    return [(d + dt.timedelta(days=i)).isoformat() for i in range(7)]


def _shift(date: str, days: int) -> str:
    return (dt.date.fromisoformat(date) + dt.timedelta(days=days)).isoformat()


def _targets(s) -> dict[str, float]:
    t = dict(DEFAULT_TARGETS)
    t.update({r.area: r.hours for r in s.query(WeeklyTarget)})
    return {a: float(t.get(a, 0)) for a in AREAS}


def _iso(date: str) -> dict:
    y, w, wd = dt.date.fromisoformat(date).isocalendar()
    return {"iso_year": y, "iso_week": w, "weekday": wd}


def _norm_date(v: str | None, field: str) -> str | None:
    if v is None:
        return None
    try:
        d = dt.date.fromisoformat(v)
    except ValueError:
        raise HTTPException(422, f"{field} must be YYYY-MM-DD")
    if not 2000 <= d.year <= 2100:
        raise HTTPException(422, f"{field} must be between 2000 and 2100")
    return d.isoformat()


@app.get("/api/today")
def today_view(s=Depends(db)):
    """One payload for the whole Today screen."""
    global _LAST_CATCH_UP
    yday = _shift(today(), -1)
    if _LAST_CATCH_UP != today() or not s.get(DayLog, yday):
        _catch_up()  # past midnight, or yesterday waited on a recall note
        _LAST_CATCH_UP = today()
    _reconcile_sessions(s)
    date, now = today(), _now()
    rows = (s.query(WorkSession).filter(WorkSession.date == date)
            .order_by(WorkSession.id).all())
    open_ = s.query(WorkSession).filter(WorkSession.ended_at == "").first()
    pauses = _pauses_by_session(s, [w.id for w in rows] + ([open_.id] if open_ else []))
    views = [_session_view(w, pauses[w.id], now) for w in rows]
    # Yesterday's ended sessions still missing a recall: the day stays open
    # (see _day_pending) so writing the note today still counts them.
    pend = [w for w in s.query(WorkSession).filter(
                WorkSession.date == yday, WorkSession.area.isnot(None),
                WorkSession.ended_at != "", WorkSession.aborted.is_(False)).all()
            if not (w.recall or "").strip()] if not s.get(DayLog, yday) else []
    pend_pauses = _pauses_by_session(s, [w.id for w in pend])
    targets = _targets(s)
    by_area = {a: {"label": AREA_LABELS[a], "minutes": 0.0,
                   "target_minutes": round(targets[a] * 60 / 7, 1)} for a in AREAS}
    for v in views:
        if v["counted"]:
            by_area[v["area"]]["minutes"] += v["working_minutes"]
    for a in by_area.values():
        a["minutes"] = round(a["minutes"], 2)
    clean = _clean_day(s, date)
    return {
        "date": date, **_iso(date), "week_start": _week_start(date),
        "current": _session_view(open_, pauses[open_.id], now) if open_ else None,
        "sessions": views,
        "pending_recall": [_session_view(w, pend_pauses[w.id], now) for w in pend],
        "by_area": by_area,
        "total_minutes": round(sum(a["minutes"] for a in by_area.values()), 2),
        "target_total_minutes": round(sum(targets.values()) * 60 / 7, 1),
        "uncounted_minutes": round(sum(v["working_minutes"] for v in views
                                       if not v["counted"] and not v["running"]), 2),
        "habits": _habits_for_dates(s, [date])[date],
        "clean_day": {"provisional": clean["clean"], "conditions": clean["conditions"],
                      "grace_available": not _grace_used_this_week(s, date)},
        "reviews_due": _reviews_due_count(s, date),
        "reflection_written": s.get(TasteLog, date) is not None,
        "streak": _streak_dict(s),
        "idle": {"check_minutes": IDLE_CHECK_MIN, "grace_minutes": IDLE_GRACE_MIN,
                 "deep_block_minutes": DEEP_BLOCK_MIN,
                 "min_recall_chars": MIN_RECALL_CHARS},
    }


def _prev_week_unreviewed(s, ws: str) -> bool:
    """Gate: week W's checkpoints can't be set while W−1 had checkpoints and
    has no review row."""
    prev = _shift(ws, -7)
    return (s.query(Checkpoint).filter(Checkpoint.week_start == prev).count() > 0
            and s.get(WeekReview, prev) is None)


def _maybe_seed_checkpoints(s, ws: str):
    """Seed placeholder checkpoints for the CURRENT week, once. Idempotent via
    an app_setting marker (deleting every checkpoint does not re-seed). Not
    seeded while the previous week's review gate is closed."""
    if ws != _week_start(today()):
        return
    key = f"checkpoints_seeded:{ws}"
    if s.get(AppSetting, key):
        return
    if not s.query(Checkpoint).filter(Checkpoint.week_start == ws).count():
        if _prev_week_unreviewed(s, ws):
            return
        stamp = _ts(_now())
        for area, title in PLACEHOLDER_CHECKPOINTS:
            s.add(Checkpoint(week_start=ws, area=area, title=title, status="open",
                             note="", created_at=stamp))
    s.add(AppSetting(key=key, value=_ts(_now())))
    try:
        s.commit()
    except IntegrityError:  # a concurrent request seeded first
        s.rollback()


def _week_core(s, ws: str, grid: dict | None = None) -> dict:
    """Hours/active-share/checkpoints/habit% for one week (counted sessions)."""
    dates = _week_dates(ws)
    rows = (s.query(WorkSession)
            .filter(WorkSession.date >= dates[0], WorkSession.date <= dates[-1]).all())
    counted = [w for w in rows if _is_counted(w)]
    minutes = {a: 0.0 for a in AREAS}
    by_mode = {a: {m: 0.0 for m in MODES} for a in AREAS}
    active = 0.0
    for w in counted:
        m = w.actual_minutes or 0
        minutes[w.area] += m
        if w.mode in MODES:
            by_mode[w.area][w.mode] += m
        if _is_active(w):
            active += m
    total = sum(minutes.values())
    cps = s.query(Checkpoint).filter(Checkpoint.week_start == ws).all()
    grid = grid if grid is not None else _habits_for_dates(s, dates)
    return {"week_start": ws, "minutes": minutes, "by_mode": by_mode,
            "total_minutes": round(total, 2), "active_minutes": round(active, 2),
            "active_share": round(active / total, 3) if total else None,
            "checkpoints": cps,
            "checkpoints_met": sum(c.status == "done" for c in cps),
            "checkpoints_partial": sum(c.status == "partial" for c in cps),
            "checkpoints_total": len(cps),
            # None for a week with no sessions at all (e.g. before the tracker
            # existed) — an empty week would otherwise read as ~33% from the
            # vacuously-met review habit.
            "habit_pct": _habit_pct(grid) if rows else None, "grid": grid,
            "uncounted_minutes": round(sum((w.actual_minutes or 0) for w in rows
                                           if w.ended_at and not _is_counted(w)
                                           and not w.aborted), 2)}


@app.get("/api/week")
def week_view(start: str | None = None, s=Depends(db)):
    """Week screen: per-area counted minutes vs target + pace, active share,
    checkpoints, 5×7 habit grid, mistakes, review state, past 8 weeks. Any
    date is normalised to its ISO Monday. (The old week.yaml payload moved to
    GET /api/week/plan.)"""
    _reconcile_sessions(s)
    tdy = today()
    ws = _week_start(_norm_date(start, "start") or tdy)
    _maybe_seed_checkpoints(s, ws)
    dates = _week_dates(ws)
    days_elapsed = 0 if tdy < dates[0] else 7 if tdy > dates[-1] else \
        (dt.date.fromisoformat(tdy) - dt.date.fromisoformat(ws)).days + 1
    core = _week_core(s, ws)
    targets = _targets(s)
    areas = [{"area": a, "label": AREA_LABELS[a], "minutes": round(core["minutes"][a], 2),
              "target_hours": targets[a], "target_minutes": targets[a] * 60,
              "pace_minutes": round(targets[a] * 60 * days_elapsed / 7, 1),
              "by_mode": {m: round(v, 2) for m, v in core["by_mode"][a].items()}}
             for a in AREAS]
    mistakes = (s.query(Mistake).filter(Mistake.date >= dates[0], Mistake.date <= dates[-1])
                .order_by(Mistake.date, Mistake.id).all())
    cats: dict[str, int] = {}
    for m in mistakes:
        cats[m.category] = cats.get(m.category, 0) + 1
    review = s.get(WeekReview, ws)
    open_cps = [c.id for c in core["checkpoints"] if c.status == "open"]
    prev = _shift(ws, -7)
    prev_has_cps = s.query(Checkpoint).filter(Checkpoint.week_start == prev).count() > 0
    past = []
    for i in range(1, PAST_WEEKS + 1):
        pw = _week_core(s, _shift(ws, -7 * i))
        past.append({"week_start": pw["week_start"],
                     "hours": round(pw["total_minutes"] / 60, 2),
                     "active_pct": pw["active_share"],
                     "checkpoints_met": pw["checkpoints_met"],
                     "checkpoints_total": pw["checkpoints_total"],
                     "habit_pct": pw["habit_pct"]})
    grid = core["grid"]
    return {
        "week_start": ws, "week_end": dates[-1], "dates": dates, "today": tdy,
        **{k: v for k, v in _iso(ws).items() if k != "weekday"},
        "days_elapsed": days_elapsed,
        "areas": areas,
        "total_minutes": core["total_minutes"],
        "target_total_minutes": sum(targets.values()) * 60,
        "pace_total_minutes": round(sum(targets.values()) * 60 * days_elapsed / 7, 1),
        "uncounted_minutes": core["uncounted_minutes"],
        "active": {"minutes": core["active_minutes"], "share": core["active_share"],
                   "target_share": 0.6},
        "checkpoints": [c.as_dict() for c in sorted(core["checkpoints"],
                                                    key=lambda c: c.id)],
        "checkpoints_locked": _prev_week_unreviewed(s, ws),
        "habits": {"dates": dates,
                   "rows": [{"key": k, "label": HABIT_LABELS[k],
                             "required": k in REQUIRED_HABITS,
                             "days": [{"date": d, "status": h["status"],
                                       "detail": h["detail"]}
                                      for d in dates for h in grid[d] if h["key"] == k]}
                            for k in HABIT_LABELS],
                   "pct": core["habit_pct"]},
        "mistakes": [m.as_dict() for m in mistakes],
        "mistake_categories": dict(sorted(cats.items(), key=lambda kv: (-kv[1], kv[0]))),
        "review": {"done": review is not None,
                   "completed_at": review.completed_at if review else None,
                   "notes": review.notes if review else "",
                   "open_checkpoints": open_cps,
                   "can_complete": not open_cps},
        "prev_week": {"week_start": prev, "has_checkpoints": prev_has_cps,
                      "review_done": s.get(WeekReview, prev) is not None},
        "past_weeks": past,
    }


class TargetIn(BaseModel):
    hours: float

    @field_validator("hours")
    @classmethod
    def _hours(cls, v):
        if not 0 <= v <= 100:
            raise ValueError("hours must be between 0 and 100")
        return v


@app.get("/api/targets")
def get_targets(s=Depends(db)):
    return _targets(s)


@app.put("/api/targets/{area}")
def put_target(area: str, body: TargetIn, s=Depends(db)):
    if area not in AREAS:
        raise HTTPException(404, f"area must be one of {', '.join(AREAS)}")
    row = s.get(WeeklyTarget, area)
    if row:
        row.hours = body.hours
    else:
        s.add(WeeklyTarget(area=area, hours=body.hours))
    s.commit()
    return _targets(s)


def _check_area(v):
    if v is not None and v not in AREAS:
        raise ValueError(f"area must be one of {', '.join(AREAS)}")
    return v


class CheckpointIn(BaseModel):
    title: str
    area: str | None = None
    week_start: str | None = None
    note: str | None = None

    @field_validator("title")
    @classmethod
    def _title(cls, v):
        v = v.strip()
        if not 1 <= len(v) <= 200:
            raise ValueError("title must be 1–200 characters")
        return v

    _area = field_validator("area")(classmethod(lambda cls, v: _check_area(v)))

    @field_validator("note")
    @classmethod
    def _note(cls, v):
        return _clean_text(v, "note", 1000)


class CheckpointPatch(BaseModel):
    title: str | None = None
    status: str | None = None
    note: str | None = None
    area: str | None = None

    @field_validator("title")
    @classmethod
    def _title(cls, v):
        if v is None:
            return v
        v = v.strip()
        if not 1 <= len(v) <= 200:
            raise ValueError("title must be 1–200 characters")
        return v

    @field_validator("status")
    @classmethod
    def _status(cls, v):
        if v is not None and v not in CHECKPOINT_STATUSES:
            raise ValueError(f"status must be one of {', '.join(CHECKPOINT_STATUSES)}")
        return v

    _area = field_validator("area")(classmethod(lambda cls, v: _check_area(v)))

    @field_validator("note")
    @classmethod
    def _note(cls, v):
        return None if v is None else _clean_text(v, "note", 1000)


@app.post("/api/checkpoints", status_code=201)
def create_checkpoint(body: CheckpointIn, s=Depends(db)):
    ws = _week_start(_norm_date(body.week_start, "week_start") or today())
    if _prev_week_unreviewed(s, ws):
        raise HTTPException(409, f"review the week of {_shift(ws, -7)} before "
                                 "setting this week's checkpoints")
    if body.area and s.query(Checkpoint).filter(
            Checkpoint.week_start == ws, Checkpoint.area == body.area
    ).count() >= MAX_CHECKPOINTS_PER_AREA:
        raise HTTPException(409, f"at most {MAX_CHECKPOINTS_PER_AREA} checkpoints "
                                 "per area per week")
    c = Checkpoint(week_start=ws, area=body.area, title=body.title, status="open",
                   note=body.note or "", created_at=_ts(_now()))
    s.add(c)
    s.commit()
    return c.as_dict()


@app.patch("/api/checkpoints/{cid}")
def patch_checkpoint(cid: int, body: CheckpointPatch, s=Depends(db)):
    c = s.get(Checkpoint, cid)
    if not c:
        raise HTTPException(404, "no such checkpoint")
    for f in ("title", "status", "note"):
        v = getattr(body, f)
        if v is not None:
            setattr(c, f, v)
    if "area" in body.model_fields_set:
        c.area = body.area
    s.commit()
    return c.as_dict()


@app.delete("/api/checkpoints/{cid}")
def delete_checkpoint(cid: int, s=Depends(db)):
    c = s.get(Checkpoint, cid)
    if not c:
        raise HTTPException(404, "no such checkpoint")
    s.delete(c)
    s.commit()
    return {"deleted": cid}


class WeekReviewIn(BaseModel):
    week_start: str
    notes: str

    @field_validator("notes")
    @classmethod
    def _notes(cls, v):
        v = v.strip()
        if len(v) < MIN_REVIEW_NOTES_CHARS:
            raise ValueError(f"notes must be at least {MIN_REVIEW_NOTES_CHARS} characters")
        if len(v) > 5000:
            raise ValueError("notes must be at most 5000 characters")
        return v


@app.post("/api/week/review")
def week_review(body: WeekReviewIn, s=Depends(db)):
    """Sunday review: every checkpoint of the week must be marked (non-open).
    Re-submitting updates the notes (completed_at keeps the first stamp)."""
    ws = _week_start(_norm_date(body.week_start, "week_start"))
    # A week can only be judged once it's nearly over (Saturday onward) —
    # otherwise a mid-week review stamps MISSED on a week still in progress.
    opens = (dt.date.fromisoformat(ws) + dt.timedelta(days=5)).isoformat()
    if today() < opens:
        raise HTTPException(409, f"the review for this week opens on Saturday ({opens})")
    still_open = (s.query(Checkpoint)
                  .filter(Checkpoint.week_start == ws, Checkpoint.status == "open")
                  .order_by(Checkpoint.id).all())
    if still_open:
        return JSONResponse(status_code=409, content={
            "detail": "mark every checkpoint before reviewing the week",
            "open_checkpoints": [c.as_dict() for c in still_open]})
    row = s.get(WeekReview, ws)
    if row:
        row.notes = body.notes
    else:
        row = WeekReview(week_start=ws, completed_at=_ts(_now()), notes=body.notes)
        s.add(row)
    s.commit()
    return {"week_start": ws, "completed_at": row.completed_at, "notes": row.notes}


@app.delete("/api/week/review/{week_start}")
def reopen_week_review(week_start: str, s=Depends(db)):
    """Reopen a filed review (e.g. a checkpoint was marked wrongly)."""
    ws = _week_start(_norm_date(week_start, "week_start"))
    row = s.get(WeekReview, ws)
    if not row:
        raise HTTPException(404, "no review filed for that week")
    s.delete(row)
    s.commit()
    return {"week_start": ws, "reopened": True}


class MistakeIn(BaseModel):
    what: str
    why: str | None = None
    category: str | None = None
    area: str | None = None
    date: str | None = None

    @field_validator("what")
    @classmethod
    def _what(cls, v):
        v = v.strip()
        if not 3 <= len(v) <= 500:
            raise ValueError("what must be 3–500 characters")
        return v

    @field_validator("why")
    @classmethod
    def _why(cls, v):
        return _clean_text(v, "why", 1000)

    @field_validator("category")
    @classmethod
    def _cat(cls, v):
        return _clean_text(v, "category", 40).lower() or "other"

    _area = field_validator("area")(classmethod(lambda cls, v: _check_area(v)))


@app.post("/api/mistakes", status_code=201)
def create_mistake(body: MistakeIn, s=Depends(db)):
    m = Mistake(date=_norm_date(body.date, "date") or today(), area=body.area,
                what=body.what, why=body.why or "", category=body.category or "other",
                created_at=_ts(_now()))
    s.add(m)
    s.commit()
    return m.as_dict()


@app.get("/api/mistakes")
def list_mistakes(from_: str | None = Query(None, alias="from"),
                  to: str | None = None, s=Depends(db)):
    to = _norm_date(to, "to") or today()
    from_ = _norm_date(from_, "from") or _shift(to, -6)
    rows = (s.query(Mistake).filter(Mistake.date >= from_, Mistake.date <= to)
            .order_by(Mistake.date.desc(), Mistake.id.desc()).all())
    return [m.as_dict() for m in rows]


@app.delete("/api/mistakes/{mid}")
def delete_mistake(mid: int, s=Depends(db)):
    m = s.get(Mistake, mid)
    if not m:
        raise HTTPException(404, "no such mistake")
    s.delete(m)
    s.commit()
    return {"deleted": mid}


# Serve the built frontend (production). Mounted LAST so every /api route above
# takes precedence; skipped in local dev where the Vite dev server serves the UI
# and this directory doesn't exist.
_STATIC = os.getenv("SENTINEL_STATIC", str(ROOT / "frontend" / "dist"))
if Path(_STATIC).is_dir():
    app.mount("/", StaticFiles(directory=_STATIC, html=True), name="frontend")
