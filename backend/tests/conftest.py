import datetime as dt
import subprocess
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

ARTIFACT = ("Derived SVD from the spectral theorem: A^T A is symmetric PSD, so it "
            "admits an eigendecomposition V D V^T with orthonormal V. Set sigma_i "
            "= sqrt(d_i), u_i = A v_i / sigma_i, showed u_i orthonormal, extended "
            "to a full basis via Gram-Schmidt for rank-deficient A. NumPy check: "
            "reconstruction error 3e-15 on a rank-2 6x4 matrix.")
ANSWER = ("The gradient expression is unchanged because it never required full "
          "column rank; what changes is the solution set — the normal equations "
          "become singular and the minimizers form an affine set W* + null(X), "
          "so descent simply never moves along the flat directions.")


MODS = ("main", "db", "llm", "transcribe", "infra", "clock")


@pytest.fixture()
def app(tmp_path, monkeypatch):
    """Fresh app + fresh state root (db, data, logs, backups) per test."""
    monkeypatch.setenv("GATEKEEPER_STATE", str(tmp_path))
    monkeypatch.setenv("NVIDIA_API_KEY", "test-key-never-used")
    # Set (not deleted) to empty: `import main` below re-runs load_dotenv(),
    # which fills in any var that's absent from os.environ but leaves one
    # that's merely empty alone — so this reliably keeps the real .env's
    # GEMINI_API_KEY out of the default test path regardless of machine.
    # `_chat` treats "" as falsy, same as unset. Tests exercising the Gemini
    # path or the Gemini->NVIDIA fallback set a real value themselves (see
    # test_llm_gemini.py).
    monkeypatch.setenv("GEMINI_API_KEY", "")
    monkeypatch.delenv("GATEKEEPER_DB", raising=False)
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    for m in MODS:
        sys.modules.pop(m, None)
    import main
    yield main
    for m in MODS:
        sys.modules.pop(m, None)


@pytest.fixture()
def client(app):
    from fastapi.testclient import TestClient
    return TestClient(app.app)


@pytest.fixture()
def mock_llm(app, monkeypatch):
    """Deterministic evaluator; tests override attributes to change behavior."""
    calls = {"question": 0, "eval": 0,
             "real_evaluate_answer": app.llm.evaluate_answer}

    def gen_q(artifact, **kw):
        calls["question"] += 1
        calls["last_gen_kwargs"] = kw
        return f"Probing question #{calls['question']}: what breaks at n=1?"

    def ev(artifact, question, answer, **kw):
        calls["eval"] += 1
        return ("PASS", "specific and correct")

    monkeypatch.setattr(app.llm, "generate_question", gen_q)
    monkeypatch.setattr(app.llm, "evaluate_answer", ev)
    monkeypatch.setattr(app.llm, "audit_transcript",
                        lambda t, **kw: "AUDIT: be blunt")
    return calls


def make_webm(path: Path, seconds: int):
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
         "-i", f"sine=frequency=440:duration={seconds}",
         "-c:a", "libopus", "-b:a", "16k", str(path)],
        check=True, capture_output=True)
    return path


def gated(client, title="Gated"):
    r = client.post("/api/tasks", json={"title": title, "type": "gated"})
    assert r.status_code == 201
    return r.json()["id"]


def freeze(app, date_str, hour=12):
    """Freeze 'now' for a test. Patches app.today/app._now (what most route
    logic calls) AND app.clock.now_utc directly — llm.py's audit-trail
    timestamps (_record in llm.py) call clock.now_utc() straight, bypassing
    main._now, so a freeze that only patches the latter silently leaves
    llm_calls rows stamped with the real wall-clock time. Found via
    test_simulated_week_export failing off of its assumed date; see
    SESSION_LOG.md."""
    d = dt.date.fromisoformat(date_str)
    when = dt.datetime(d.year, d.month, d.day, hour, tzinfo=dt.timezone.utc)
    app.today = lambda: date_str
    app._now = lambda: when
    app.clock.now_utc = lambda: when


# ---------- time-tracker helpers (2026-12-03 redesign) ----------

RECALL = ("Two pointers on a sorted array: move the side whose sum overshoots; "
          "proved it never skips the answer pair.")


def at_time(app, iso):
    """Freeze 'now' to an exact instant, e.g. '2026-07-13T09:00:00+00:00'.
    today() is the instant's own calendar date (tests pick UTC hours that sit
    on the same IST date)."""
    when = dt.datetime.fromisoformat(iso)
    app._now = lambda: when
    app.clock.now_utc = lambda: when
    app.today = lambda: when.date().isoformat()
    return when


def work_session(client, app, date, minutes=60, *, area="dsa", mode="learn",
                 recall=RECALL, start="09:00", cold_attempt=None):
    """Run a full uninterrupted work session on `date` and end it (with a
    recall unless recall=None). Leaves the clock at the session's end."""
    t0 = at_time(app, f"{date}T{start}:00+00:00")
    body = {"area": area, "mode": mode}
    if cold_attempt:
        body["cold_attempt"] = cold_attempt
    r = client.post("/api/sessions/start", json=body)
    assert r.status_code == 201, r.text
    sid = r.json()["id"]
    at_time(app, (t0 + dt.timedelta(minutes=minutes)).isoformat())
    r = client.post(f"/api/sessions/{sid}/end", json={"recall": recall} if recall else {})
    assert r.status_code == 200, r.text
    return sid


def close_clean(client, app, clean: bool):
    """Close the (frozen) current day, first making it a clean day if asked.
    A non-clean day is simply one with no counted session."""
    date = app.today()
    if clean:
        work_session(client, app, date, minutes=60)
        at_time(app, f"{date}T15:00:00+00:00")
    return client.post("/api/day/close").json()
