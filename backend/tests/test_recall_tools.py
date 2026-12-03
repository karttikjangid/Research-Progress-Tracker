"""Step 4 (2026-12-03): recall-note dictation (POST /api/transcribe) and the
optional quiz-me on a session's recall (POST /api/sessions/{id}/quiz[/gap])."""
import glob
import os
import tempfile
from types import SimpleNamespace

from conftest import RECALL, at_time, make_webm, work_session

DAY = "2026-12-03"


# ---------------------------------------------------------------- dictation --

def _fake_response(*texts):
    return SimpleNamespace(results=[
        SimpleNamespace(alternatives=[SimpleNamespace(transcript=t)]) for t in texts])


def _dictation_temps():
    return set(glob.glob(os.path.join(tempfile.gettempdir(), "gk-dictation-*")))


def _upload(client, path):
    with open(path, "rb") as f:
        return client.post("/api/transcribe",
                           files={"file": ("dictation.webm", f, "audio/webm")})


def test_transcribe_success_returns_text_and_keeps_nothing(app, client, tmp_path, monkeypatch):
    seen = {}

    def fake_recognize(data, config):
        seen["bytes"] = len(data)
        seen["rate"] = config.sample_rate_hertz
        return _fake_response("Two pointers move inward.", "The sum invariant holds.")

    monkeypatch.setattr(app.transcribe, "_offline_recognize", fake_recognize)
    before = _dictation_temps()
    audio = make_webm(tmp_path / "a.webm", 5)
    r = _upload(client, audio)
    assert r.status_code == 200, r.text
    assert r.json()["text"] == "Two pointers move inward. The sum invariant holds."
    assert seen["rate"] == 16000 and seen["bytes"] > 0   # real ffmpeg → 16 kHz WAV
    assert _dictation_temps() == before                  # temp upload deleted
    # no recordings row, nothing written under the data dir's audio folder
    from db import Recording, SessionLocal
    with SessionLocal() as s:
        assert s.query(Recording).count() == 0
    assert not (app.DATA_DIR / "audio").exists() or not any((app.DATA_DIR / "audio").rglob("*"))


def test_transcribe_too_short(app, client, tmp_path, monkeypatch):
    called = []
    monkeypatch.setattr(app.transcribe, "_offline_recognize",
                        lambda d, c: called.append(1) or _fake_response("x"))
    before = _dictation_temps()
    r = _upload(client, make_webm(tmp_path / "s.webm", 1))
    assert r.status_code == 400 and "too short" in r.json()["detail"]
    assert not called and _dictation_temps() == before


def test_transcribe_too_long(app, client, tmp_path, monkeypatch):
    called = []
    monkeypatch.setattr(app.transcribe, "_offline_recognize",
                        lambda d, c: called.append(1) or _fake_response("x"))
    before = _dictation_temps()
    r = _upload(client, make_webm(tmp_path / "l.webm", 200))
    assert r.status_code == 400 and "too long" in r.json()["detail"]
    assert not called and _dictation_temps() == before


def test_transcribe_no_minimum_of_recordings_pipeline(app, client, tmp_path, monkeypatch):
    """The recordings 4:30 minimum must NOT apply: 10 s is fine here."""
    monkeypatch.setattr(app.transcribe, "_offline_recognize",
                        lambda d, c: _fake_response("fine"))
    assert _upload(client, make_webm(tmp_path / "t.webm", 10)).status_code == 200


def test_transcribe_503_when_riva_fails(app, client, tmp_path, monkeypatch):
    def boom(data, config):
        raise RuntimeError("Riva ASR failed: UNAUTHENTICATED: bad key")

    monkeypatch.setattr(app.transcribe, "_offline_recognize", boom)
    before = _dictation_temps()
    r = _upload(client, make_webm(tmp_path / "a.webm", 5))
    assert r.status_code == 503
    assert "Transcription unavailable" in r.json()["detail"]
    assert _dictation_temps() == before


def test_transcribe_503_without_key(app, client, tmp_path, monkeypatch):
    monkeypatch.setenv("NVIDIA_API_KEY", "")
    r = _upload(client, make_webm(tmp_path / "a.webm", 5))
    assert r.status_code == 503 and "Transcription unavailable" in r.json()["detail"]


def test_transcribe_rejects_garbage(app, client, tmp_path):
    p = tmp_path / "junk.webm"
    p.write_bytes(b"not audio at all")
    before = _dictation_temps()
    assert _upload(client, p).status_code == 400
    assert _dictation_temps() == before


# --------------------------------------------------------------------- quiz --

QUIZ = {"questions": ["Why does moving the overshooting side never skip the pair?",
                      "What happens with duplicate values?"],
        "gap": "Why the two-pointer invariant holds with duplicates"}


def _mock_quiz(app, monkeypatch, result=QUIZ):
    calls = []

    def fake(area, mode, recall):
        calls.append((area, mode, recall))
        if isinstance(result, Exception):
            raise result
        return dict(result)

    monkeypatch.setattr(app.llm, "recall_quiz", fake)
    return calls


def test_quiz_stored_and_idempotent(app, client, monkeypatch):
    calls = _mock_quiz(app, monkeypatch)
    sid = work_session(client, app, DAY, 60)
    r = client.post(f"/api/sessions/{sid}/quiz")
    assert r.status_code == 200, r.text
    q = r.json()["quiz"]
    assert q["questions"] == QUIZ["questions"] and q["gap"] == QUIZ["gap"]
    assert q["gap_review_id"] is None
    assert calls == [("DSA", "learn", RECALL)]
    # second call: served from storage, no new LLM call
    r2 = client.post(f"/api/sessions/{sid}/quiz")
    assert r2.status_code == 200 and r2.json()["quiz"]["questions"] == QUIZ["questions"]
    assert len(calls) == 1
    # visible in the Today payload too
    today = client.get("/api/today").json()
    assert [v["quiz"] for v in today["sessions"] if v["id"] == sid][0]["gap"] == QUIZ["gap"]


def test_quiz_requires_recall(app, client, monkeypatch):
    calls = _mock_quiz(app, monkeypatch)
    sid = work_session(client, app, DAY, 60, recall=None)
    r = client.post(f"/api/sessions/{sid}/quiz")
    assert r.status_code == 409 and "recall" in r.json()["detail"]
    # running session: also 409
    at_time(app, f"{DAY}T12:00:00+00:00")
    run = client.post("/api/sessions/start", json={"area": "dsa", "mode": "learn"}).json()
    assert client.post(f"/api/sessions/{run['id']}/quiz").status_code == 409
    assert client.post("/api/sessions/99999/quiz").status_code == 404
    assert not calls


def test_quiz_503_leaves_session_untouched(app, client, monkeypatch):
    _mock_quiz(app, monkeypatch, result=app.llm.LLMError("gemini HTTP 500"))
    sid = work_session(client, app, DAY, 60)
    before = client.get("/api/today").json()["sessions"][0]
    r = client.post(f"/api/sessions/{sid}/quiz")
    assert r.status_code == 503 and r.json()["detail"] == "Quiz unavailable right now"
    after = client.get("/api/today").json()["sessions"][0]
    assert after == before and after["quiz"] is None and after["counted"]


def test_quiz_llm_path_records_purpose_and_rejects_garbage(app, client, monkeypatch):
    """The real llm.recall_quiz: recorded in llm_calls as 'recall_quiz'; a reply
    without the strict format is an error (503), never a stored quiz."""
    replies = iter(["Q1: Why A?\nQ2: What if B?\nGAP: The A/B boundary",
                    "Sure! Here are some thoughts."])
    monkeypatch.setattr(app.llm, "_chat", lambda system, user, **kw: next(replies))
    sid = work_session(client, app, DAY, 60)
    sid2 = work_session(client, app, DAY, 60, start="11:00")
    r = client.post(f"/api/sessions/{sid}/quiz")
    assert r.status_code == 200 and r.json()["quiz"]["gap"] == "The A/B boundary"
    assert client.post(f"/api/sessions/{sid2}/quiz").status_code == 503
    from db import LLMCall, SessionLocal
    with SessionLocal() as s:
        rows = s.query(LLMCall).filter(LLMCall.purpose == "recall_quiz").all()
        assert len(rows) == 2 and rows[1].parsed_verdict == "UNPARSEABLE"


def test_parse_quiz_accepts_three_questions(app):
    q = app.llm.parse_quiz("Q1: a?\nQ2: b?\nQ3: c?\nGAP: d")
    assert q == {"questions": ["a?", "b?", "c?"], "gap": "d"}


def test_add_gap_creates_review_due_tomorrow_idempotent(app, client, monkeypatch):
    _mock_quiz(app, monkeypatch)
    sid = work_session(client, app, DAY, 60)
    assert client.post(f"/api/sessions/{sid}/quiz/gap").status_code == 409  # no quiz yet
    client.post(f"/api/sessions/{sid}/quiz")
    r = client.post(f"/api/sessions/{sid}/quiz/gap")
    assert r.status_code == 201, r.text
    rid = r.json()["quiz"]["gap_review_id"]
    assert rid
    # idempotent
    assert client.post(f"/api/sessions/{sid}/quiz/gap").json()["quiz"]["gap_review_id"] == rid
    from db import Review, SessionLocal, Task
    with SessionLocal() as s:
        assert s.query(Review).count() == 1
        rev = s.get(Review, rid)
        assert rev.due_date == "2026-12-04" and rev.status == "due"
        t = s.get(Task, rev.source_task_id)
        assert t.type == "reflection" and t.title.startswith("QUIZ GAP — ")
        assert QUIZ["gap"] in t.artifact and RECALL in t.artifact
    # not due today (today's clean day is unaffected), due tomorrow
    assert client.get("/api/reviews/due").json() == []
    at_time(app, "2026-12-04T09:00:00+00:00")
    assert [x["id"] for x in client.get("/api/reviews/due").json()] == [rid]


def test_today_reports_reflection_written(app, client):
    at_time(app, f"{DAY}T09:00:00+00:00")
    assert client.get("/api/today").json()["reflection_written"] is False
    r = client.post("/api/tastelog", json={"understood": "x" * 40})
    assert r.status_code == 201, r.text
    assert client.get("/api/today").json()["reflection_written"] is True
