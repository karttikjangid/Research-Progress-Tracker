"""Time-tracker redesign, step 1 (2026-12-03): pauses, the server-enforced
idle rule, recall-gated counting, Today/Week payloads, checkpoints + the
weekly review gate, mistakes, habits, and the clean-day streak rule.

Time is frozen with conftest.at_time (patches main._now/main.today/clock)."""
import datetime as dt
import sqlite3

from conftest import RECALL, at_time, close_clean, work_session

D = "2026-12-01"          # a Tuesday; week starts Mon 2026-11-30


def T(hhmm, date=D):
    return f"{date}T{hhmm}:00+00:00"


def start(client, app, hhmm, date=D, **body):
    at_time(app, T(hhmm, date))
    body.setdefault("area", "dsa")
    body.setdefault("mode", "learn")
    r = client.post("/api/sessions/start", json=body)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def post(client, app, hhmm, path, date=D, **json):
    at_time(app, T(hhmm, date))
    return client.post(path, json=json or None)


def row(app, sid):
    from db import SessionLocal, WorkSession
    s = SessionLocal()
    w = s.get(WorkSession, sid)
    s.close()
    return w


# ---------- pause math ----------

def test_pause_math_single_pause(client, app):
    sid = start(client, app, "09:00")
    assert post(client, app, "09:20", f"/api/sessions/{sid}/pause").status_code == 200
    assert post(client, app, "09:20", f"/api/sessions/{sid}/pause").status_code == 409  # twice
    at_time(app, T("09:25"))
    cur = client.get("/api/sessions/current").json()
    assert cur["paused"] and cur["pause_reason"] == "manual"
    assert cur["working_seconds"] == 20 * 60
    assert cur["break_seconds"] == 5 * 60 and cur["suggested_break_seconds"] == 4 * 60
    assert cur["next_checkin_due_at"] is None
    assert post(client, app, "09:30", f"/api/sessions/{sid}/resume").status_code == 200
    assert post(client, app, "09:31", f"/api/sessions/{sid}/resume").status_code == 409
    out = post(client, app, "10:00", f"/api/sessions/{sid}/end").json()
    assert out["actual_minutes"] == 50.0 and out["working_minutes"] == 50.0
    assert out["deep"] is False        # 50 working minutes, but broken by a pause


def test_multiple_pauses(client, app):
    sid = start(client, app, "09:00")
    post(client, app, "09:10", f"/api/sessions/{sid}/pause")
    post(client, app, "09:15", f"/api/sessions/{sid}/resume")
    post(client, app, "09:40", f"/api/sessions/{sid}/pause")
    post(client, app, "10:00", f"/api/sessions/{sid}/resume")
    out = post(client, app, "10:30", f"/api/sessions/{sid}/end").json()
    assert out["actual_minutes"] == 65.0          # 90 − 5 − 20
    assert len(out["pauses"]) == 2


def test_end_while_paused_ends_at_pause_time(client, app):
    sid = start(client, app, "09:00")
    post(client, app, "09:55", f"/api/sessions/{sid}/pause")
    out = post(client, app, "11:00", f"/api/sessions/{sid}/end").json()
    assert out["ended_at"] == "2026-12-01T09:55:00+00:00"
    assert out["actual_minutes"] == 55.0          # paused hour not counted
    assert out["pauses"][-1]["resumed_at"] == out["pauses"][-1]["paused_at"]
    assert out["deep"] is True                     # terminal pause doesn't break the block


def test_pause_resume_checkin_on_ended_session_409(client, app):
    sid = start(client, app, "09:00")
    post(client, app, "09:30", f"/api/sessions/{sid}/end")
    for verb in ("pause", "resume", "checkin", "end"):
        assert post(client, app, "09:31", f"/api/sessions/{sid}/{verb}").status_code == 409
    assert client.post("/api/sessions/999/pause").status_code == 404


# ---------- idle rule ----------

def test_idle_auto_pause_is_backdated(client, app):
    sid = start(client, app, "09:00")
    at_time(app, T("10:34"))                       # 94 min: inside the grace window
    cur = client.get("/api/sessions/current").json()
    assert not cur["paused"]
    assert cur["next_checkin_due_at"] == "2026-12-01T10:30:00+00:00"
    assert cur["auto_pause_at"] == "2026-12-01T10:35:00+00:00"
    at_time(app, T("10:36"))                       # 96 min: past 90 + 5
    cur = client.get("/api/sessions/current").json()
    assert cur["id"] == sid and cur["paused"] and cur["pause_reason"] == "idle"
    assert cur["paused_at"] == "2026-12-01T10:30:00+00:00"   # backdated to anchor + 90
    assert cur["working_seconds"] == 90 * 60


def test_closed_tab_recovery_applied_lazily_on_get(client, app):
    sid = start(client, app, "09:00")
    # tab closed; nothing touches the server for hours
    at_time(app, T("13:00"))
    today = client.get("/api/today").json()
    assert today["current"]["paused"] and today["current"]["working_seconds"] == 90 * 60
    out = post(client, app, "13:05", f"/api/sessions/{sid}/end").json()
    assert out["ended_at"] == "2026-12-01T10:30:00+00:00" and out["actual_minutes"] == 90.0


def test_checkin_resets_idle_clock(client, app):
    sid = start(client, app, "09:00")
    r = post(client, app, "10:20", f"/api/sessions/{sid}/checkin")
    assert r.status_code == 200 and r.json()["next_checkin_due_at"] == "2026-12-01T11:50:00+00:00"
    at_time(app, T("11:54"))
    assert not client.get("/api/sessions/current").json()["paused"]
    at_time(app, T("11:56"))
    cur = client.get("/api/sessions/current").json()
    assert cur["paused"] and cur["paused_at"] == "2026-12-01T11:50:00+00:00"
    assert cur["working_seconds"] == 170 * 60


def test_late_checkin_finds_session_already_paused(client, app):
    sid = start(client, app, "09:00")
    r = post(client, app, "10:40", f"/api/sessions/{sid}/checkin")   # 100 min, no read before
    assert r.status_code == 409
    # resume restarts the idle clock from the resume time
    r = post(client, app, "10:45", f"/api/sessions/{sid}/resume").json()
    assert r["next_checkin_due_at"] == "2026-12-01T12:15:00+00:00"
    assert r["working_seconds"] == 90 * 60


def test_work_session_paused_six_hours_is_auto_ended_not_aborted(client, app):
    sid = start(client, app, "09:00")
    post(client, app, "09:30", f"/api/sessions/{sid}/pause")
    at_time(app, T("15:31"))
    assert client.get("/api/sessions/current").json() is None
    w = row(app, sid)
    assert (w.ended_at, w.actual_minutes, w.aborted, w.abort_trigger) == (
        "2026-12-01T09:30:00+00:00", 30.0, False, "auto_end_paused")


# ---------- start / 409 / validation ----------

def test_start_409_includes_open_session(client, app):
    sid = start(client, app, "09:00", area="project", mode="learn")
    at_time(app, T("09:10"))
    r = client.post("/api/sessions/start", json={"area": "dsa", "mode": "practice"})
    assert r.status_code == 409
    body = r.json()
    assert "already running" in body["detail"]
    o = body["open_session"]
    assert o["id"] == sid and o["area"] == "project"
    assert o["started_at"] == "2026-12-01T09:00:00+00:00" and o["working_seconds"] == 600


def test_start_validation(client, app):
    at_time(app, T("09:00"))
    assert client.post("/api/sessions/start", json={"area": "dsa"}).status_code == 422
    assert client.post("/api/sessions/start",
                       json={"area": "cooking", "mode": "learn"}).status_code == 422
    assert client.post("/api/sessions/start",
                       json={"area": "dsa", "mode": "nap"}).status_code == 422
    # legacy kinds still require planned_minutes
    assert client.post("/api/sessions/start", json={"kind": "decode"}).status_code == 422
    r = client.post("/api/sessions/start", json={"area": "dsa", "mode": "practice",
                                                 "cold_attempt": "  guess: two pointers  "})
    assert r.status_code == 201
    d = r.json()
    assert d["kind"] == "work" and d["planned_minutes"] == 0
    assert d["cold_attempt"] == "guess: two pointers" and d["has_cold_attempt"]


def test_cold_attempt_only_while_running(client, app):
    sid = start(client, app, "09:00", mode="practice")
    r = post(client, app, "09:05", f"/api/sessions/{sid}/cold-attempt",
             cold_attempt="my guess: sort then sweep")
    assert r.status_code == 200 and r.json()["active"] is True
    post(client, app, "09:30", f"/api/sessions/{sid}/end")
    assert post(client, app, "09:31", f"/api/sessions/{sid}/cold-attempt",
                cold_attempt="post-hoc").status_code == 409


# ---------- recall-gated counting ----------

def test_recall_gates_counting(client, app):
    sid = start(client, app, "09:00")
    assert post(client, app, "09:30", f"/api/sessions/{sid}/recall",
                recall=RECALL).status_code == 409          # not ended yet
    out = post(client, app, "10:00", f"/api/sessions/{sid}/end").json()
    assert out["counted"] is False and out["has_recall"] is False
    t = client.get("/api/today").json()
    assert t["by_area"]["dsa"]["minutes"] == 0 and t["uncounted_minutes"] == 60
    assert post(client, app, "10:01", f"/api/sessions/{sid}/recall",
                recall="too short").status_code == 422
    r = post(client, app, "10:02", f"/api/sessions/{sid}/recall", recall=RECALL)
    assert r.status_code == 200 and r.json()["counted"] is True
    t = client.get("/api/today").json()
    assert t["by_area"]["dsa"]["minutes"] == 60 and t["total_minutes"] == 60
    assert t["uncounted_minutes"] == 0
    # editable
    edited = RECALL + " Also: the invariant is lo<hi."
    assert post(client, app, "10:03", f"/api/sessions/{sid}/recall",
                recall=edited).json()["recall"] == edited


def test_end_can_carry_recall(client, app):
    sid = work_session(client, app, D, minutes=30)
    assert row(app, sid).recall == RECALL


# ---------- delete ----------

def test_delete_rule(client, app):
    counted_long = work_session(client, app, D, minutes=30, start="08:00")
    assert client.delete(f"/api/sessions/{counted_long}").status_code == 409
    counted_short = work_session(client, app, D, minutes=3, start="09:00")
    assert client.delete(f"/api/sessions/{counted_short}").status_code == 200
    uncounted = work_session(client, app, D, minutes=40, start="10:00", recall=None)
    assert client.delete(f"/api/sessions/{uncounted}").status_code == 200
    running = start(client, app, "12:00")
    post(client, app, "12:10", f"/api/sessions/{running}/pause")
    assert client.delete(f"/api/sessions/{running}").status_code == 200
    from db import SessionLocal, SessionPause
    s = SessionLocal()
    assert s.query(SessionPause).filter(SessionPause.session_id == running).count() == 0
    s.close()
    assert [x["id"] for x in client.get("/api/today").json()["sessions"]] == [counted_long]


# ---------- habits ----------

def _habits(client):
    return {h["key"]: h for h in client.get("/api/today").json()["habits"]}


def test_habits_computation(client, app):
    at_time(app, T("08:00"))
    h = _habits(client)
    assert h["recall_notes"]["status"] == "unmet"            # requires ≥1 session
    assert h["cold_attempt"]["status"] == "n/a"
    assert h["reviews_clear"]["status"] == "met"
    assert h["deep_block"]["status"] == "unmet"
    assert h["mistakes_logged"]["status"] == "info" and h["mistakes_logged"]["count"] == 0

    work_session(client, app, D, minutes=30, mode="practice", start="09:00")  # no cold attempt
    h = _habits(client)
    assert h["recall_notes"]["status"] == "met"
    assert h["cold_attempt"]["status"] == "unmet"
    assert h["deep_block"]["status"] == "unmet"

    work_session(client, app, D, minutes=50, mode="practice", start="10:00",
                 cold_attempt="guess: DP over prefixes")
    h = _habits(client)
    assert h["cold_attempt"]["detail"] == "1/2 practice sessions had one"
    assert h["deep_block"]["status"] == "met"

    work_session(client, app, D, minutes=10, start="12:00", recall=None)
    assert _habits(client)["recall_notes"]["status"] == "unmet"

    client.post("/api/mistakes", json={"what": "off-by-one in the loop bound",
                                       "category": "Careless"})
    assert _habits(client)["mistakes_logged"]["count"] == 1

    from db import Review, SessionLocal
    s = SessionLocal()
    s.add(Review(source_task_id=1, due_date=D, fsrs_card_state="{}", status="due"))
    s.commit()
    s.close()
    assert _habits(client)["reviews_clear"]["status"] == "unmet"


def test_reviews_clear_is_historical(app, client):
    """A review graded on day X was due (unmet) on earlier days, clear on X."""
    import main
    from db import Review, SessionLocal
    s = SessionLocal()
    r = Review(source_task_id=1, due_date="2026-11-30", fsrs_card_state="{}",
               status="due", revealed_at="x")
    r.grade, r.status, r.graded_at = "recalled", "done", "2026-12-01T09:00:00+00:00"
    s.add(r)
    s.commit()
    at_time(app, T("12:00"))
    g = main._habits_for_dates(s, ["2026-11-30", "2026-12-01"])
    status = {d: next(h["status"] for h in rows if h["key"] == "reviews_clear")
              for d, rows in g.items()}
    s.close()
    assert status == {"2026-11-30": "unmet", "2026-12-01": "met"}


# ---------- clean day / streak ----------

def _conds(app, date):
    import main
    from db import SessionLocal
    s = SessionLocal()
    out = main._clean_day(s, date)
    s.close()
    return out["clean"], {c["key"]: c["met"] for c in out["conditions"]}


def test_clean_day_truth_table(client, app):
    # all four met
    work_session(client, app, "2026-12-01", minutes=60)
    assert _conds(app, "2026-12-01") == (True, dict.fromkeys(
        ("counted_session", "recall_notes", "reviews_clear", "deep_block"), True))

    # (1) no COUNTED session only: a legacy 60-min timer with a recall but no area
    at_time(app, T("09:00", "2026-12-02"))
    sid = client.post("/api/sessions/start",
                      json={"kind": "decode", "planned_minutes": 30}).json()["id"]
    at_time(app, T("10:00", "2026-12-02"))
    client.post(f"/api/sessions/{sid}/end", json={"recall": RECALL})
    clean, c = _conds(app, "2026-12-02")
    assert not clean and [k for k, v in c.items() if not v] == ["counted_session"]

    # (2) recall_notes only: a second, finished session without a recall
    work_session(client, app, "2026-12-03", minutes=60, start="08:00")
    work_session(client, app, "2026-12-03", minutes=10, start="10:00", recall=None)
    clean, c = _conds(app, "2026-12-03")
    assert not clean and [k for k, v in c.items() if not v] == ["recall_notes"]

    # (3) deep_block only: 55 working minutes but broken by a pause
    sid = start(client, app, "09:00", date="2026-12-04")
    post(client, app, "09:20", f"/api/sessions/{sid}/pause", date="2026-12-04")
    post(client, app, "09:25", f"/api/sessions/{sid}/resume", date="2026-12-04")
    post(client, app, "10:00", f"/api/sessions/{sid}/end", date="2026-12-04",
         recall=RECALL)
    clean, c = _conds(app, "2026-12-04")
    assert not clean and [k for k, v in c.items() if not v] == ["deep_block"]

    # (4) reviews_clear only: a review due that day
    work_session(client, app, "2026-12-05", minutes=60)
    from db import Review, SessionLocal
    s = SessionLocal()
    s.add(Review(source_task_id=1, due_date="2026-12-05", fsrs_card_state="{}",
                 status="due"))
    s.commit()
    s.close()
    clean, c = _conds(app, "2026-12-05")
    assert not clean and [k for k, v in c.items() if not v] == ["reviews_clear"]


def test_close_day_uses_clean_rule_and_grace_still_works(client, app):
    at_time(app, T("08:00", "2026-11-30"))              # Mon
    r = close_clean(client, app, True)
    assert r["current_streak"] == 1 and r["streak_day"] is True
    assert "clean day" in r["summary_line"] and "verbal" not in r["summary_line"]
    at_time(app, T("08:00", "2026-12-01"))              # Tue: miss → grace
    r = close_clean(client, app, False)
    assert r["current_streak"] == 1 and "not clean" in r["summary_line"]
    at_time(app, T("08:00", "2026-12-02"))              # Wed: second miss → break
    assert close_clean(client, app, False)["current_streak"] == 0
    at_time(app, T("08:00", "2026-12-07"))              # next Mon: rebuild
    assert close_clean(client, app, True)["current_streak"] == 1


def test_streak_today_reports_new_conditions(client, app):
    work_session(client, app, D, minutes=60)
    d = client.get("/api/streak/today").json()
    assert d["streak_day"] is True
    assert [c["key"] for c in d["conditions"]] == [
        "counted_session", "recall_notes", "reviews_clear", "deep_block"]


def test_catch_up_closes_session_only_day(client, app):
    work_session(client, app, "2026-11-30", minutes=60)
    at_time(app, T("08:00", "2026-12-01"))
    app._catch_up()
    from db import DayLog, SessionLocal
    s = SessionLocal()
    r = s.get(DayLog, "2026-11-30")
    s.close()
    assert r and r.late and r.streak_day and "[late]" in r.summary_line


# ---------- today payload ----------

def test_today_payload_shape(client, app):
    work_session(client, app, D, minutes=60, area="project")
    sid = start(client, app, "11:00", area="dsa")
    at_time(app, T("11:30"))
    t = client.get("/api/today").json()
    assert t["date"] == D and t["iso_week"] == 49 and t["week_start"] == "2026-11-30"
    assert t["current"]["id"] == sid and t["current"]["working_seconds"] == 1800
    assert len(t["sessions"]) == 2
    assert t["by_area"]["project"] == {"label": "Project", "minutes": 60.0,
                                        "target_minutes": round(16 * 60 / 7, 1)}
    assert t["total_minutes"] == 60.0
    assert t["target_total_minutes"] == round(46 * 60 / 7, 1)
    assert t["reviews_due"] == 0 and t["streak"]["current_streak"] == 0
    assert {h["key"] for h in t["habits"]} == {
        "recall_notes", "cold_attempt", "reviews_clear", "deep_block", "mistakes_logged"}


# ---------- week ----------

def test_week_aggregation_pace_and_active_share(client, app):
    W = "2026-11-30"
    work_session(client, app, W, minutes=60, area="dsa", mode="learn", start="08:00")
    work_session(client, app, W, minutes=30, area="dsa", mode="practice",
                 start="10:00")                                  # no cold → passive
    work_session(client, app, "2026-12-01", minutes=30, area="project",
                 mode="practice", cold_attempt="guess", start="08:00")   # active
    work_session(client, app, "2026-12-01", minutes=30, area="ml_depth",
                 mode="recall", start="10:00")                   # active
    work_session(client, app, "2026-12-02", minutes=20, area="other",
                 start="08:00", recall=None)                     # uncounted
    work_session(client, app, "2026-11-29", minutes=45, area="dsa")   # previous week
    at_time(app, T("12:00", "2026-12-02"))                       # Wed → 3 days elapsed
    w = client.get("/api/week").json()
    assert w["week_start"] == W and w["week_end"] == "2026-12-06"
    assert w["days_elapsed"] == 3
    a = {x["area"]: x for x in w["areas"]}
    assert a["dsa"]["minutes"] == 90 and a["dsa"]["target_hours"] == 14
    assert a["dsa"]["pace_minutes"] == round(14 * 60 * 3 / 7, 1)
    assert a["dsa"]["by_mode"] == {"learn": 60, "practice": 30, "recall": 0}
    assert a["other"]["minutes"] == 0 and w["uncounted_minutes"] == 20
    assert w["total_minutes"] == 150
    assert w["active"]["minutes"] == 60 and w["active"]["share"] == 0.4
    assert len(w["habits"]["rows"]) == 5
    assert all(len(r["days"]) == 7 for r in w["habits"]["rows"])
    deep = next(r for r in w["habits"]["rows"] if r["key"] == "deep_block")
    assert [d["status"] for d in deep["days"]] == ["met", "unmet", "unmet",
                                                   "future", "future", "future", "future"]
    assert w["past_weeks"][0]["week_start"] == "2026-11-23"
    assert w["past_weeks"][0]["hours"] == 0.75 and len(w["past_weeks"]) == 8
    # any date normalises to its Monday; past weeks have all 7 days elapsed
    p = client.get("/api/week?start=2026-11-26").json()
    assert p["week_start"] == "2026-11-23" and p["days_elapsed"] == 7
    assert client.get("/api/week?start=nope").status_code == 422


def test_targets_editable(client, app):
    at_time(app, T("12:00"))
    assert client.put("/api/targets/dsa", json={"hours": 20}).json()["dsa"] == 20
    a = {x["area"]: x for x in client.get("/api/week").json()["areas"]}
    assert a["dsa"]["target_hours"] == 20
    assert client.put("/api/targets/cooking", json={"hours": 2}).status_code == 404
    assert client.put("/api/targets/dsa", json={"hours": -1}).status_code == 422


# ---------- checkpoints + review gate ----------

def test_checkpoint_placeholders_seed_once(client, app):
    at_time(app, T("12:00"))
    w1 = client.get("/api/week").json()["checkpoints"]
    assert [c["title"] for c in w1[:2]] == [
        "Sunday timed contest — record rank and what you couldn't solve",
        "Pass this week's Saturday exit test"]
    assert len(w1) == 3 and {c["area"] for c in w1} == {"dsa", "ml_depth", "project"}
    assert client.get("/api/week").json()["checkpoints"] == w1       # idempotent
    for c in w1:
        assert client.delete(f"/api/checkpoints/{c['id']}").status_code == 200
    assert client.get("/api/week").json()["checkpoints"] == []       # no re-seed
    # past weeks are never seeded
    assert client.get("/api/week?start=2026-11-23").json()["checkpoints"] == []


def test_checkpoint_crud(client, app):
    at_time(app, T("12:00"))
    r = client.post("/api/checkpoints", json={"title": "Solve 3 hard graph problems",
                                              "area": "dsa"})
    assert r.status_code == 201 and r.json()["week_start"] == "2026-11-30"
    cid = r.json()["id"]
    r = client.patch(f"/api/checkpoints/{cid}", json={"status": "partial",
                                                      "note": "2 of 3"})
    assert r.json()["status"] == "partial" and r.json()["note"] == "2 of 3"
    assert client.patch(f"/api/checkpoints/{cid}", json={"status": "meh"}).status_code == 422
    assert client.post("/api/checkpoints", json={"title": "x", "area": "nope"}).status_code == 422
    for _ in range(2):
        client.post("/api/checkpoints", json={"title": "more", "area": "dsa"})
    assert client.post("/api/checkpoints",
                       json={"title": "4th", "area": "dsa"}).status_code == 409
    assert client.patch("/api/checkpoints/999", json={"note": "x"}).status_code == 404


def test_review_gate(client, app):
    prev, cur = "2026-11-23", "2026-11-30"
    at_time(app, T("12:00"))
    cp = client.post("/api/checkpoints", json={"title": "Last week's goal",
                                               "area": "project",
                                               "week_start": prev}).json()
    # previous week has checkpoints and no review → this week is locked
    w = client.get("/api/week").json()
    assert w["checkpoints_locked"] is True and w["checkpoints"] == []   # not seeded
    assert w["prev_week"] == {"week_start": prev, "has_checkpoints": True,
                              "review_done": False}
    assert client.post("/api/checkpoints", json={"title": "new"}).status_code == 409
    # review refused while a checkpoint is still open
    notes = "Ship smaller milestones; contest on Saturday morning."
    r = client.post("/api/week/review", json={"week_start": prev, "notes": notes})
    assert r.status_code == 409 and [c["id"] for c in r.json()["open_checkpoints"]] == [cp["id"]]
    client.patch(f"/api/checkpoints/{cp['id']}", json={"status": "missed"})
    assert client.post("/api/week/review",
                       json={"week_start": prev, "notes": "too short"}).status_code == 422
    r = client.post("/api/week/review", json={"week_start": "2026-11-27", "notes": notes})
    assert r.status_code == 200 and r.json()["week_start"] == prev
    # gate open: this week seeds and accepts checkpoints
    w = client.get("/api/week").json()
    assert w["checkpoints_locked"] is False and len(w["checkpoints"]) == 3
    assert client.post("/api/checkpoints", json={"title": "new"}).status_code == 201
    pw = client.get(f"/api/week?start={prev}").json()
    assert pw["review"]["done"] and pw["review"]["notes"] == notes
    assert client.get(f"/api/week?start={cur}").json()["prev_week"]["review_done"] is True


# ---------- mistakes ----------

def test_mistakes_crud_and_week_counts(client, app):
    at_time(app, T("12:00"))
    a = client.post("/api/mistakes", json={"what": "Forgot the empty-array case",
                                           "why": "rushed", "category": " Edge-Case ",
                                           "area": "dsa"})
    assert a.status_code == 201 and a.json()["category"] == "edge-case"
    client.post("/api/mistakes", json={"what": "Misread the constraint",
                                       "category": "edge-case"})
    client.post("/api/mistakes", json={"what": "Sign error in gradient",
                                       "date": "2026-11-20"})
    assert client.post("/api/mistakes", json={"what": "x"}).status_code == 422
    assert len(client.get("/api/mistakes").json()) == 2                  # default last 7d
    assert len(client.get("/api/mistakes?from=2026-11-01&to=2026-12-31").json()) == 3
    w = client.get("/api/week").json()
    assert w["mistake_categories"] == {"edge-case": 2} and len(w["mistakes"]) == 2
    assert client.delete(f"/api/mistakes/{a.json()['id']}").status_code == 200
    assert client.delete(f"/api/mistakes/{a.json()['id']}").status_code == 404


# ---------- legacy paths still work ----------

def test_week_yaml_plan_moved_and_theme_still_works(client):
    assert isinstance(client.get("/api/week/plan").json(), dict)
    assert client.get("/api/theme").status_code == 200


def test_legacy_struggle_timer_still_honored(client, app):
    at_time(app, T("09:00"))
    sid = client.post("/api/sessions/start",
                      json={"kind": "struggle_timer", "planned_minutes": 20}).json()["id"]
    at_time(app, T("09:25"))
    out = client.post(f"/api/sessions/{sid}/end").json()
    assert out["actual_minutes"] == 25.0
    import main
    from db import SessionLocal
    s = SessionLocal()
    assert main._timer_honored(s, D) is True
    s.close()


# ---------- migration on an existing pre-023 DB ----------

def test_migrations_apply_on_pre_023_db(app, tmp_path):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript("CREATE TABLE schema_version (version INTEGER PRIMARY KEY)")
    for f in sorted(app.infra.MIGRATIONS.glob("[0-9]*.sql")):
        v = int(f.name.split("_", 1)[0])
        if v >= 23:
            continue
        conn.executescript(f.read_text())
        conn.execute("INSERT INTO schema_version VALUES (?)", (v,))
    conn.execute("INSERT INTO sessions (date, kind, planned_minutes, actual_minutes, "
                 "started_at, ended_at, aborted, abort_trigger, notes) VALUES "
                 "('2026-07-13','struggle_timer',20,25.0,'2026-07-13T09:00:00+00:00',"
                 "'2026-07-13T09:25:00+00:00',0,'','')")
    conn.commit()
    conn.close()

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    eng = create_engine(f"sqlite:///{path}")
    app.infra.migrate(eng)
    app.infra.migrate(eng)          # idempotent

    conn = sqlite3.connect(path)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(sessions)")}
    assert {"area", "mode", "cold_attempt", "recall", "last_checkin_at"} <= cols
    assert conn.execute("SELECT area, mode, cold_attempt, recall FROM sessions").fetchone() \
        == (None, None, "", "")
    assert dict(conn.execute("SELECT area, hours FROM weekly_targets")) == {
        "dsa": 14, "ml_depth": 16, "project": 16, "other": 0}
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"session_pauses", "checkpoints", "week_reviews", "mistakes"} <= tables
    conn.close()

    from db import WorkSession
    s = sessionmaker(bind=eng)()
    w = s.query(WorkSession).one()
    assert w.area is None and w.actual_minutes == 25.0
    s.close()


def test_empty_days_after_tracker_start_close_as_not_clean(client, monkeypatch):
    """A skipped day (nothing logged) must not be invisible to the streak."""
    import main
    from db import SessionLocal, WorkSession, DayLog
    s = SessionLocal()
    s.add(WorkSession(date="2026-11-01", kind="work", area="dsa", mode="learn",
                      planned_minutes=0, started_at="2026-11-01T09:00:00+05:30",
                      ended_at="2026-11-01T10:00:00+05:30", actual_minutes=60,
                      aborted=False, abort_trigger="", notes=""))
    s.commit()
    monkeypatch.setattr(main, "today", lambda: "2026-11-04")
    main._catch_up()
    rows = {r.date: r for r in s.query(DayLog).all()}
    s.close()
    assert {"2026-11-01", "2026-11-02", "2026-11-03"} <= set(rows)
    assert "2026-11-04" not in rows          # today is never auto-closed
    assert not rows["2026-11-02"].streak_day
    assert "2026-10-31" not in rows          # pre-tracker days untouched


def test_review_opens_saturday_and_can_be_reopened(client, app):
    ws = "2026-11-30"
    notes = "Book the contest slot earlier; fewer, sharper checkpoints."
    at_time(app, "2026-12-03T06:30:00+00:00")              # Thursday
    client.get("/api/week")                                 # seeds placeholders
    for c in client.get("/api/week").json()["checkpoints"]:
        client.patch(f"/api/checkpoints/{c['id']}", json={"status": "done"})
    r = client.post("/api/week/review", json={"week_start": ws, "notes": notes})
    assert r.status_code == 409 and "Saturday" in r.json()["detail"]
    at_time(app, "2026-12-05T06:30:00+00:00")              # Saturday
    assert client.post("/api/week/review", json={"week_start": ws, "notes": notes}).status_code == 200
    assert client.delete(f"/api/week/review/{ws}").status_code == 200
    assert client.get(f"/api/week?start={ws}").json()["review"]["done"] is False
    assert client.delete(f"/api/week/review/{ws}").status_code == 404


# ---------- pre-merge review fixes (2026-12-03) ----------

def test_overlapping_pauses_are_not_double_subtracted(client, app):
    """Two overlapping pause rows (e.g. from a race) must subtract the union."""
    import main
    from db import SessionLocal, SessionPause, WorkSession
    s = SessionLocal()
    w = WorkSession(date="2026-12-01", kind="work", area="dsa", mode="learn",
                    planned_minutes=0, started_at="2026-12-01T09:00:00+00:00",
                    ended_at="2026-12-01T10:30:00+00:00", aborted=False,
                    abort_trigger="", notes="")
    s.add(w); s.commit()
    ps = [SessionPause(session_id=w.id, reason="idle", paused_at="2026-12-01T10:00:00+00:00",
                       resumed_at="2026-12-01T10:10:00+00:00"),
          SessionPause(session_id=w.id, reason="idle", paused_at="2026-12-01T10:00:00+00:00",
                       resumed_at="2026-12-01T10:10:00+00:00"),
          SessionPause(session_id=w.id, reason="manual", paused_at="2026-12-01T10:05:00+00:00",
                       resumed_at="2026-12-01T10:15:00+00:00")]
    secs = main._compute_working_seconds(w, ps, None)
    s.close()
    assert secs == 75 * 60          # 90 min − union(10:00–10:15)


def test_resume_closes_every_open_pause(client, app):
    from db import SessionLocal, SessionPause
    at_time(app, T("09:00"))
    sid = client.post("/api/sessions/start", json={"area": "dsa", "mode": "learn"}).json()["id"]
    at_time(app, T("09:20"))
    client.post(f"/api/sessions/{sid}/pause")
    s = SessionLocal()   # simulate a stray duplicate open pause
    s.add(SessionPause(session_id=sid, reason="idle", paused_at=T("09:21")))
    s.commit()
    at_time(app, T("09:30"))
    r = client.post(f"/api/sessions/{sid}/resume")
    assert r.status_code == 200 and r.json()["paused"] is False
    assert s.query(SessionPause).filter(SessionPause.session_id == sid,
                                        SessionPause.resumed_at.is_(None)).count() == 0
    s.close()


def test_yesterday_stays_open_while_work_is_pending(client, app):
    """A session still running (or missing its recall) keeps yesterday open, so
    finishing it after midnight still counts; two days later it closes anyway."""
    from db import SessionLocal, DayLog
    work_session(client, app, "2026-11-30", minutes=60)          # tracker started
    at_time(app, "2026-12-01T22:30:00+00:00")
    sid = client.post("/api/sessions/start", json={"area": "dsa", "mode": "learn"}).json()["id"]
    at_time(app, "2026-12-02T00:10:00+00:00")                   # past midnight, still working
    t = client.get("/api/today").json()
    s = SessionLocal()
    assert s.get(DayLog, "2026-12-01") is None                   # not closed under the session
    assert t["current"]["id"] == sid
    at_time(app, "2026-12-02T00:30:00+00:00")
    client.post(f"/api/sessions/{sid}/end", json={})              # ended, no recall yet
    t = client.get("/api/today").json()
    assert [p["id"] for p in t["pending_recall"]] == [sid]       # shown for a late recall
    assert s.get(DayLog, "2026-12-01") is None
    client.post(f"/api/sessions/{sid}/recall", json={"recall": RECALL})
    t = client.get("/api/today").json()
    s.expire_all()
    row = s.get(DayLog, "2026-12-01")
    assert row is not None and "1h 30m counted" in row.summary_line  # idle rule caps at 90 min
    assert "clean day" in row.summary_line
    assert t["pending_recall"] == []
    # a recall that never comes: closed anyway once two days old
    at_time(app, "2026-12-03T09:00:00+00:00")
    sid2 = client.post("/api/sessions/start", json={"area": "dsa", "mode": "learn"}).json()["id"]
    at_time(app, "2026-12-03T09:30:00+00:00")
    client.post(f"/api/sessions/{sid2}/end", json={})
    at_time(app, "2026-12-05T09:00:00+00:00")
    client.get("/api/today")
    s.expire_all()
    assert s.get(DayLog, "2026-12-03") is not None
    s.close()


def test_week_start_out_of_range_is_422(client, app):
    at_time(app, T("12:00"))
    assert client.get("/api/week?start=0001-01-01").status_code == 422
    assert client.get("/api/week?start=9999-12-31").status_code == 422


def test_migration_file_is_atomic(tmp_path):
    """A failing migration leaves no partial schema and no version row."""
    import infra
    from sqlalchemy import create_engine
    mig = tmp_path / "migs"; mig.mkdir()
    (mig / "001_ok.sql").write_text("CREATE TABLE a (x INT);")
    (mig / "002_bad.sql").write_text("ALTER TABLE a ADD COLUMN y INT;\nTHIS IS NOT SQL;")
    db = tmp_path / "t.db"
    old = infra.MIGRATIONS
    infra.MIGRATIONS = mig
    try:
        try:
            infra.migrate(create_engine(f"sqlite:///{db}"))
        except sqlite3.Error:
            pass
    finally:
        infra.MIGRATIONS = old
    c = sqlite3.connect(db)
    assert [r[0] for r in c.execute("select version from schema_version")] == [1]
    assert [r[1] for r in c.execute("pragma table_info(a)")] == ["x"]   # y rolled back
