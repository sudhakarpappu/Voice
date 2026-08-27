# Dynamic Follow-up Questions Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let the bot ask one natural, LLM-generated follow-up question (up to 2) when a caller's answer to `hours`, `students`, or `story` is too vague to be useful, while leaving the `name` question and the existing fixed-question latency fix untouched.

**Architecture:** A new `ai_engine.judge_answer()` call judges each eligible answer and, when warranted, generates a follow-up in the survey's active language. `app.py`'s per-call session state gains a small per-topic tracker (`followup_count`, `topic_transcripts`, `last_spoken_text`); the turn-handling loop branches on field eligibility, keeping the `name` path exactly as it is today and only accepting a short (STT + one LLM call) pause on the three eligible fields.

**Tech Stack:** Python, FastAPI/uvicorn, Sarvam AI SDK (STT/TTS, already installed), OpenRouter SDK (already installed), asyncpg/Postgres. No new dependencies. Tests are plain Python scripts with `assert` (no pytest in this repo) — run directly via `python3 tests/<file>.py`, exiting non-zero on any uncaught `AssertionError`.

## Global Constraints

- Follow-up eligible fields: `hours`, `students`, `story`. `name` is never eligible.
- Max 2 follow-ups per topic, enforced in `app.py` code (`followup_count < MAX_FOLLOWUPS`), not left to the LLM.
- No database schema changes. `call_turns` already supports multiple rows per `field`; `feedback` is still written once per topic.
- `judge_answer` failures (exceptions, malformed JSON, missing `followup_text`) always fail open — treated as "topic resolved," never block the call.
- The `name` field's turn-handling is completely unaffected: STT/DB-write/extraction stay fully backgrounded, next question spoken immediately, no waiting.
- Follow-up-eligible turns are allowed a short pause (one awaited STT call + one awaited `judge_answer` call) — this is an accepted, deliberate trade-off, not a regression to fix later in this plan.

---

## Task 1: `ai_engine.judge_answer`

**Files:**
- Modify: `ai_engine.py` (add `LANGUAGE_NAMES` dict and `judge_answer` function, after `normalize_and_extract_data`)
- Test: `tests/test_judge_answer.py`

**Interfaces:**
- Produces: `ai_engine.judge_answer(field: str, transcript: str, followup_count: int, language_code: str) -> dict | None`. Returns `{"needs_followup": bool, "followup_text": str | None}` on success, or `None` on any failure (network error, malformed JSON, or `field` not in `{"hours", "students", "story"}`).

- [ ] **Step 1: Write the failing test**

Create `tests/test_judge_answer.py`:

```python
import sys
import os
from unittest.mock import patch, MagicMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ai_engine


def _fake_response(content):
    msg = MagicMock()
    msg.content = content
    choice = MagicMock()
    choice.message = msg
    resp = MagicMock()
    resp.choices = [choice]
    return resp


def test_valid_followup_response():
    with patch.object(ai_engine.openrouter_client.chat, "send",
                       return_value=_fake_response(
                           '{"needs_followup": true, "followup_text": "சரி, இன்னும் குறைச்ச் சொல்லுங்க?"}'
                       )):
        result = ai_engine.judge_answer("story", "it was good", 0, "ta-IN")
    assert result == {
        "needs_followup": True,
        "followup_text": "சரி, இன்னும் குறைச்சு சொல்லுங்க?",
    }
    print("test_valid_followup_response PASS")


def test_valid_no_followup_response():
    with patch.object(ai_engine.openrouter_client.chat, "send",
                       return_value=_fake_response('{"needs_followup": false, "followup_text": null}')):
        result = ai_engine.judge_answer("hours", "6 hours", 0, "ta-IN")
    assert result == {"needs_followup": False, "followup_text": None}
    print("test_valid_no_followup_response PASS")


def test_malformed_json_returns_none():
    with patch.object(ai_engine.openrouter_client.chat, "send",
                       return_value=_fake_response("not json at all")):
        result = ai_engine.judge_answer("hours", "6 hours", 0, "ta-IN")
    assert result is None
    print("test_malformed_json_returns_none PASS")


def test_exception_returns_none():
    with patch.object(ai_engine.openrouter_client.chat, "send", side_effect=RuntimeError("boom")):
        result = ai_engine.judge_answer("students", "not sure", 0, "ta-IN")
    assert result is None
    print("test_exception_returns_none PASS")


def test_ineligible_field_returns_none_without_calling_llm():
    with patch.object(ai_engine.openrouter_client.chat, "send") as mock_send:
        result = ai_engine.judge_answer("name", "Shiva", 0, "ta-IN")
    assert result is None
    mock_send.assert_not_called()
    print("test_ineligible_field_returns_none_without_calling_llm PASS")


if __name__ == "__main__":
    test_valid_followup_response()
    test_valid_no_followup_response()
    test_malformed_json_returns_none()
    test_exception_returns_none()
    test_ineligible_field_returns_none_without_calling_llm()
    print("ALL TESTS PASSED")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 tests/test_judge_answer.py`
Expected: `AttributeError: module 'ai_engine' has no attribute 'judge_answer'`

- [ ] **Step 3: Implement `judge_answer` in `ai_engine.py`**

Add this after the existing `normalize_and_extract_data` function (after its closing `except` block, i.e. after the line `return None` that ends it):

```python
LANGUAGE_NAMES = {"ta-IN": "Tamil", "kn-IN": "Kannada"}

FOLLOWUP_TOPICS = {
    "hours": "how many hours they taught this week",
    "students": "how many total students they teach",
    "story": "a specific, concrete story about something good that happened with their students",
}

def judge_answer(field, transcript, followup_count, language_code):
    """Judges whether a caller's answer needs a natural follow-up question.
    Returns {'needs_followup': bool, 'followup_text': str|None}, or None on
    any failure -- callers must treat None as 'no follow-up' (fail open)."""
    if field not in FOLLOWUP_TOPICS:
        return None

    try:
        TARGET_MODEL = "openrouter/free"
        language_label = LANGUAGE_NAMES.get(language_code, "the caller's language")
        topic = FOLLOWUP_TOPICS[field]

        prompt = (
            f"You are reviewing a teacher's spoken phone-survey answer about {topic}. "
            f"Everything they've said on this question so far: '{transcript}'. "
            f"They have already been asked {followup_count} follow-up question(s) on this topic. "
            f"Decide if the answer is specific and usable, or too vague/incomplete and worth one natural follow-up. "
            f"Respond strictly with a single valid JSON object using keys 'needs_followup' (boolean) and "
            f"'followup_text' (a short, warm, casual spoken-{language_label} follow-up question written in "
            f"{language_label} script, or null when needs_followup is false). "
            f'Example: {{"needs_followup": true, "followup_text": "..."}}. '
            f"Do not include markdown code fences or conversational text."
        )

        response = openrouter_client.chat.send(
            model=TARGET_MODEL,
            messages=[{"role": "user", "content": prompt}]
        )
        result_text = response.choices[0].message.content.strip()
        cleaned_json = result_text.replace("```json", "").replace("```", "").strip()
        parsed = json.loads(cleaned_json)

        if not isinstance(parsed, dict) or "needs_followup" not in parsed:
            return None

        return {
            "needs_followup": bool(parsed.get("needs_followup")),
            "followup_text": parsed.get("followup_text") or None,
        }
    except Exception as e:
        print(f"[AI ERROR] judge_answer failed for field '{field}': {e}")
        return None
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python3 tests/test_judge_answer.py`
Expected: `ALL TESTS PASSED`

- [ ] **Step 5: Commit**

```bash
git add ai_engine.py tests/test_judge_answer.py
git commit -m "Add ai_engine.judge_answer for dynamic follow-up decisions"
```

---

## Task 2: Manual prompt sanity check (not automated)

**Files:**
- Create: `tests/manual_judge_answer_check.py`

**Interfaces:**
- Consumes: `ai_engine.judge_answer(field, transcript, followup_count, language_code)` from Task 1.

This is deliberately not an assertion-based test — judging phrasing/tone quality of an LLM's free-form output isn't something to assert on. It exists to let a human eyeball real `judge_answer` behavior against representative sample transcripts before it's wired into the live call flow, since the automated test in Task 1 only checks the plumbing (JSON parsing, error handling), not judgment quality.

- [ ] **Step 1: Write the script**

Create `tests/manual_judge_answer_check.py`:

```python
"""
Manual sanity check for ai_engine.judge_answer -- NOT an automated test.
Makes real OpenRouter calls against hand-picked sample transcripts per
eligible field. Read the output yourself: is needs_followup reasonable,
and is followup_text a natural, correctly-phrased Tamil/Kannada question?

Run: python3 tests/manual_judge_answer_check.py
"""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ai_engine

SAMPLES = [
    ("hours", "6 hours", 0, "ta-IN"),
    ("hours", "not sure, a few", 0, "ta-IN"),
    ("hours", "ஆறு மணி நேரம்", 0, "ta-IN"),
    ("students", "50", 0, "ta-IN"),
    ("students", "நிறைய பேர் இருக்காங்க", 0, "ta-IN"),
    ("story", "it was good", 0, "ta-IN"),
    (
        "story",
        "நேத்து ஒரு பையன் கடினமான கணக்கை முதல் தடவை தனியா செஞ்சு முடிச்சான், "
        "ரொம்ப சந்தோஷமா இருந்தது",
        0,
        "ta-IN",
    ),
    ("hours", "ಆರು ಗಂಟೆ", 0, "kn-IN"),
    ("students", "ಗೊತ್ತಿಲ್ಲ", 0, "kn-IN"),
]

for field, transcript, followup_count, language_code in SAMPLES:
    result = ai_engine.judge_answer(field, transcript, followup_count, language_code)
    print(f"field={field!r} lang={language_code!r} transcript={transcript!r}")
    print(f"  -> {result}")
    print()
```

- [ ] **Step 2: Run it and review the output**

Run: `python3 tests/manual_judge_answer_check.py`

Read each result: does `needs_followup` look right for that answer (e.g. "6 hours" → `false`, "not sure, a few" → `true`)? Is `followup_text` natural, short, and in the correct script/language? If the phrasing is off, adjust the prompt in `ai_engine.judge_answer` (from Task 1) and re-run — this script has no pass/fail gate, so iterate here until satisfied before moving to Task 3.

- [ ] **Step 3: Commit**

```bash
git add tests/manual_judge_answer_check.py
git commit -m "Add manual sanity-check script for judge_answer prompt quality"
```

---

## Task 3: Wire follow-ups into the call flow

**Files:**
- Modify: `app.py`
- Test: `tests/test_app_followups.py`

**Interfaces:**
- Consumes: `ai_engine.judge_answer(field, transcript, followup_count, language_code) -> dict | None` (Task 1).
- Produces: `app.py`'s `FOLLOWUP_ELIGIBLE_FIELDS` (set), `MAX_FOLLOWUPS` (int, `2`), and `advance_to_next_topic(websocket, stream_sid, state) -> bool` (returns `True` when the call is complete, `False` when it should keep listening) — used only within `app.py`, but later tasks reading this file should know the name and return-type contract.

### Step 1: Write the failing integration test

Create `tests/test_app_followups.py`:

```python
"""
Mocked integration test for the dynamic follow-up flow. Fakes ai_engine and
database, drives the real exotel_voice_handler over a TestClient websocket.

IMPORTANT: ai_engine.speech_to_text is called from two places that can run
concurrently -- the backgrounded transcription for the ineligible "name"
field, and the foreground (awaited) transcription for eligible fields. A
plain `side_effect=[...]` list would race between those two call sites and
produce a flaky test. Instead, fake audio bytes are tagged with a marker
byte, and fake_speech_to_text looks the transcript up by marker -- this
makes the result depend on *which audio was sent*, not *call order*.
judge_answer, by contrast, is only ever called from the foreground path
(never backgrounded), so plain side_effect lists are safe for it.

Run: python3 tests/test_app_followups.py
"""
import asyncio
import base64
import json
import sys
import os
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAKE_TTS_BYTES = b"\x00\x00" * 1600  # 3200 bytes -> exactly 10 chunks of 320 bytes
FAKE_TTS_CHUNKS = 10

call_log = []


def fake_text_to_speech(text, target_language_code="ta-IN"):
    call_log.append(("tts", text))
    return FAKE_TTS_BYTES


def make_fake_speech_to_text(marker_to_transcript):
    def fake(audio_bytes, language_code="ta-IN"):
        marker = audio_bytes[0] if audio_bytes else 0
        return marker_to_transcript.get(marker, "")
    return fake


async def fake_create_call(stream_sid):
    call_log.append(("db_create_call", stream_sid))


async def fake_add_call_turn(stream_sid, turn_index, field, question_text, raw_transcript):
    call_log.append(("db_add_call_turn", turn_index, field, question_text, raw_transcript))


async def fake_save_teacher_data(stream_sid, data):
    call_log.append(("db_save_teacher_data", data))


async def fake_finish_call(stream_sid, status):
    call_log.append(("db_finish_call", status))


def fake_analyze_vad(buf, started):
    # Deliberately simple: first packet starts speech, buffer reaching 3200
    # bytes ends it. Real VAD math is untouched by this feature and already
    # covered elsewhere -- this harness only needs to exercise the state
    # machine, so it drives "finished" off byte count, not real audio.
    if not started:
        return True, False
    if len(buf) >= 3200:
        return True, True
    return True, False


def make_client():
    from fastapi.testclient import TestClient
    import app as app_module
    return TestClient(app_module.app)


def send_media_burst(ws, marker, n_packets=8, packet_size=400):
    # All bytes in the burst are the marker value, so the resulting
    # audio_snapshot in app.py is exactly bytes([marker]) * (n_packets * packet_size)
    # -- fake_speech_to_text reads marker back from byte 0.
    chunk = base64.b64encode(bytes([marker]) * packet_size).decode()
    for _ in range(n_packets):
        ws.send_text(json.dumps({"event": "media", "media": {"payload": chunk}}))


def drain_chunks(ws, n_speaks):
    for _ in range(n_speaks * FAKE_TTS_CHUNKS):
        ws.receive_json()


def test_single_followup_then_resolves():
    call_log.clear()
    stt = make_fake_speech_to_text({1: "Shiva", 2: "not sure, a few", 3: "maybe 8 hours"})
    with patch("ai_engine.text_to_speech", fake_text_to_speech), \
         patch("ai_engine.speech_to_text", stt), \
         patch("ai_engine.judge_answer", side_effect=[
             {"needs_followup": True, "followup_text": "தோராயமா எத்தனை மணி நேரம்?"},
             {"needs_followup": False, "followup_text": None},
         ]), \
         patch("ai_engine.normalize_and_extract_data", return_value={"hours": 8}) as mock_extract, \
         patch("database.create_call", fake_create_call), \
         patch("database.add_call_turn", fake_add_call_turn), \
         patch("database.save_teacher_data", fake_save_teacher_data), \
         patch("database.finish_call", fake_finish_call), \
         patch("database.init_db", lambda: asyncio.sleep(0)), \
         patch("audio_utils.analyze_vad", fake_analyze_vad):

        client = make_client()
        with client.websocket_connect("/ws") as ws:
            ws.send_text(json.dumps({"event": "start", "stream_sid": "sid-1"}))
            drain_chunks(ws, 1)  # opening "name" question

            # Answer "name" (not eligible) -- fast path, unaffected by this feature.
            send_media_burst(ws, marker=1)
            drain_chunks(ws, 2)  # filler + "hours" question

            # Answer "hours" vaguely -- expect one follow-up.
            send_media_burst(ws, marker=2)
            drain_chunks(ws, 2)  # filler + follow-up text

            follow_up_texts = [c[1] for c in call_log if c[0] == "tts"]
            assert "தோராயமா எத்தனை மணி நேரம்?" in follow_up_texts, follow_up_texts

            # Answer the follow-up -- expect it to resolve and move to "students".
            send_media_burst(ws, marker=3)
            drain_chunks(ws, 2)  # filler + "students" question

    turn_rows = [c for c in call_log if c[0] == "db_add_call_turn"]
    hours_rows = [r for r in turn_rows if r[2] == "hours"]
    assert len(hours_rows) == 2, hours_rows
    # question_text for the second "hours" row must be the follow-up text just spoken,
    # not the original fixed question -- proves last_spoken_text tracking works.
    assert hours_rows[1][3] == "தோராயமா எத்தனை மணி நேரம்?", hours_rows[1]

    # Proves the two transcripts were joined and extraction ran on the combined
    # text, not just the last answer alone.
    mock_extract.assert_any_call("hours", "not sure, a few maybe 8 hours")
    print("test_single_followup_then_resolves PASS")


def test_cap_enforced_even_if_llm_always_says_yes():
    call_log.clear()
    stt = make_fake_speech_to_text({1: "Shiva", 2: "vague 1", 3: "vague 2", 4: "vague 3"})
    with patch("ai_engine.text_to_speech", fake_text_to_speech), \
         patch("ai_engine.speech_to_text", stt), \
         patch("ai_engine.judge_answer", side_effect=[
             {"needs_followup": True, "followup_text": "follow-up A"},
             {"needs_followup": True, "followup_text": "follow-up B"},
             {"needs_followup": True, "followup_text": "follow-up C"},
         ]), \
         patch("ai_engine.normalize_and_extract_data", return_value={"hours": 0}), \
         patch("database.create_call", fake_create_call), \
         patch("database.add_call_turn", fake_add_call_turn), \
         patch("database.save_teacher_data", fake_save_teacher_data), \
         patch("database.finish_call", fake_finish_call), \
         patch("database.init_db", lambda: asyncio.sleep(0)), \
         patch("audio_utils.analyze_vad", fake_analyze_vad):

        client = make_client()
        with client.websocket_connect("/ws") as ws:
            ws.send_text(json.dumps({"event": "start", "stream_sid": "sid-2"}))
            drain_chunks(ws, 1)  # opening "name" question

            send_media_burst(ws, marker=1)
            drain_chunks(ws, 2)  # filler + "hours" question

            send_media_burst(ws, marker=2)
            drain_chunks(ws, 2)  # filler + follow-up A (count=1)

            send_media_burst(ws, marker=3)
            drain_chunks(ws, 2)  # filler + follow-up B (count=2, hits cap)

            send_media_burst(ws, marker=4)
            drain_chunks(ws, 2)  # cap hit -- filler + "students" question, NOT follow-up C

    spoken = [c[1] for c in call_log if c[0] == "tts"]
    assert "follow-up C" not in spoken, spoken
    assert spoken.count("follow-up A") == 1 and spoken.count("follow-up B") == 1, spoken
    print("test_cap_enforced_even_if_llm_always_says_yes PASS")


def test_empty_transcript_relistens():
    call_log.clear()
    stt = make_fake_speech_to_text({1: "Shiva", 2: "", 3: "6 hours"})
    with patch("ai_engine.text_to_speech", fake_text_to_speech), \
         patch("ai_engine.speech_to_text", stt), \
         patch("ai_engine.judge_answer", return_value={"needs_followup": False, "followup_text": None}) as mock_judge, \
         patch("ai_engine.normalize_and_extract_data", return_value={"hours": 6}), \
         patch("database.create_call", fake_create_call), \
         patch("database.add_call_turn", fake_add_call_turn), \
         patch("database.save_teacher_data", fake_save_teacher_data), \
         patch("database.finish_call", fake_finish_call), \
         patch("database.init_db", lambda: asyncio.sleep(0)), \
         patch("audio_utils.analyze_vad", fake_analyze_vad):

        client = make_client()
        with client.websocket_connect("/ws") as ws:
            ws.send_text(json.dumps({"event": "start", "stream_sid": "sid-3"}))
            drain_chunks(ws, 1)  # opening "name" question

            send_media_burst(ws, marker=1)
            drain_chunks(ws, 2)  # filler + "hours" question

            # First attempt: empty transcript -- should re-listen, no bot speech at all.
            send_media_burst(ws, marker=2)

            # Second attempt: real answer -- now it should resolve and advance.
            send_media_burst(ws, marker=3)
            drain_chunks(ws, 2)  # filler + "students" question

    assert mock_judge.call_count == 1, mock_judge.call_count
    print("test_empty_transcript_relistens PASS")


def test_name_field_unaffected():
    call_log.clear()
    stt = make_fake_speech_to_text({1: "Shiva"})
    with patch("ai_engine.text_to_speech", fake_text_to_speech), \
         patch("ai_engine.speech_to_text", stt), \
         patch("ai_engine.judge_answer") as mock_judge, \
         patch("ai_engine.normalize_and_extract_data", return_value={"tamil": "சிவா", "english": "Shiva"}), \
         patch("database.create_call", fake_create_call), \
         patch("database.add_call_turn", fake_add_call_turn), \
         patch("database.save_teacher_data", fake_save_teacher_data), \
         patch("database.finish_call", fake_finish_call), \
         patch("database.init_db", lambda: asyncio.sleep(0)), \
         patch("audio_utils.analyze_vad", fake_analyze_vad):

        client = make_client()
        with client.websocket_connect("/ws") as ws:
            ws.send_text(json.dumps({"event": "start", "stream_sid": "sid-4"}))
            drain_chunks(ws, 1)  # opening "name" question

            send_media_burst(ws, marker=1)
            drain_chunks(ws, 2)  # filler + "hours" question, spoken immediately

    mock_judge.assert_not_called()
    print("test_name_field_unaffected PASS")


def test_judge_answer_failure_fails_open():
    # judge_answer's real implementation (Task 1) always catches its own
    # exceptions and returns None -- app.py trusts that contract rather than
    # re-wrapping the call in its own try/except (matching how it already
    # trusts speech_to_text/text_to_speech/normalize_and_extract_data to
    # never raise). So this test only exercises the documented None-on-failure
    # case; the "an exception was caught and converted to None" half is
    # already covered by Task 1's test_exception_returns_none.
    call_log.clear()
    stt = make_fake_speech_to_text({1: "Shiva", 2: "not sure"})
    with patch("ai_engine.text_to_speech", fake_text_to_speech), \
         patch("ai_engine.speech_to_text", stt), \
         patch("ai_engine.judge_answer", return_value=None), \
         patch("ai_engine.normalize_and_extract_data", return_value={"hours": 0}), \
         patch("database.create_call", fake_create_call), \
         patch("database.add_call_turn", fake_add_call_turn), \
         patch("database.save_teacher_data", fake_save_teacher_data), \
         patch("database.finish_call", fake_finish_call), \
         patch("database.init_db", lambda: asyncio.sleep(0)), \
         patch("audio_utils.analyze_vad", fake_analyze_vad):

        client = make_client()
        with client.websocket_connect("/ws") as ws:
            ws.send_text(json.dumps({"event": "start", "stream_sid": "sid-5"}))
            drain_chunks(ws, 1)  # opening "name" question

            send_media_burst(ws, marker=1)
            drain_chunks(ws, 2)  # filler + "hours" question

            send_media_burst(ws, marker=2)
            drain_chunks(ws, 2)  # judge_answer -> None -> fail open -> filler + "students"

    spoken = [c[1] for c in call_log if c[0] == "tts"]
    assert spoken[-1] == "நல்லது! உங்க கிட்ட மொத்தம் எத்தனை மாணவங்க படிக்குறாங்க?", spoken
    print("test_judge_answer_failure_fails_open PASS")


if __name__ == "__main__":
    test_single_followup_then_resolves()
    test_cap_enforced_even_if_llm_always_says_yes()
    test_empty_transcript_relistens()
    test_name_field_unaffected()
    test_judge_answer_failure_fails_open()
    print("ALL TESTS PASSED")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 tests/test_app_followups.py`
Expected: `AssertionError` in `test_single_followup_then_resolves`, on the line asserting the follow-up text was spoken — `app.py` doesn't yet have `judge_answer`-aware branching, so today's code just advances straight to "students" instead of asking a follow-up (verified: this fails cleanly, not a hang).

- [ ] **Step 3: Implement the state model and turn-handling branch in `app.py`**

Add these two constants right after the `SARVAM_LANG_CODE = _lang["sarvam_code"]` line (currently line 57):

```python
FOLLOWUP_ELIGIBLE_FIELDS = {"hours", "students", "story"}
MAX_FOLLOWUPS = 2
```

Add three fields to the `session_states[stream_sid] = {...}` dict (currently lines 167-175), inside the same dict literal:

```python
                    "followup_count": 0,
                    "topic_transcripts": [],
                    "last_spoken_text": QUESTIONS[0]["text"],
```

Add a new function after `speak_to_phone` (after its closing `await stream_pcm_to_phone(...)` line, currently line 128):

```python
async def advance_to_next_topic(websocket, stream_sid, state):
    """Moves past the current topic: resets per-topic follow-up state, then speaks
    the next question or, if this was the last topic, the closing message and waits
    for pending background tasks. Returns True when the call is complete, False when
    it should keep listening. Assumes the caller already queued any DB/extraction
    work for the topic just finished."""
    state["current_q_index"] += 1
    state["followup_count"] = 0
    state["topic_transcripts"] = []

    await stream_pcm_to_phone(websocket, stream_sid, await get_filler_pcm())

    if state["current_q_index"] < len(QUESTIONS):
        next_text = QUESTIONS[state["current_q_index"]]["text"]
        state["last_spoken_text"] = next_text
        await speak_to_phone(websocket, stream_sid, next_text)
        state["audio_buffer"].clear()
        state["is_processing_api"] = False
        state["user_started_speaking"] = False
        state["last_activity_time"] = asyncio.get_event_loop().time()
        return False

    await speak_to_phone(websocket, stream_sid, CLOSING_TEXT)
    await asyncio.sleep(2.0)
    await asyncio.gather(*state["pending_bg_tasks"], return_exceptions=True)
    return True
```

Now replace the entire body of the `if finished and not state["is_processing_api"]:` block (currently lines 197-243, from `state["is_processing_api"] = True` through the line before `elif event_type == "stop":`) with:

```python
                if finished and not state["is_processing_api"]:
                    state["is_processing_api"] = True
                    print(f"\n[SYSTEM] Phrase break boundary reached. Processing Question index: {state['current_q_index']}")

                    audio_snapshot = bytes(state["audio_buffer"])
                    state["audio_buffer"].clear()

                    current_q_index = state["current_q_index"]
                    current_field = QUESTIONS[current_q_index]["field"]
                    current_question_text = QUESTIONS[current_q_index]["text"]

                    if current_field not in FOLLOWUP_ELIGIBLE_FIELDS:
                        # Transcription, turn logging, and extraction all run in the
                        # background -- the next question doesn't depend on any of it,
                        # so it no longer has to wait on a Sarvam round trip to be spoken.
                        bg_task = asyncio.create_task(
                            transcribe_and_save(stream_sid, current_q_index, current_field, current_question_text, audio_snapshot)
                        )
                        state["pending_bg_tasks"].append(bg_task)
                        call_complete = await advance_to_next_topic(websocket, stream_sid, state)
                    else:
                        # Follow-up-eligible field: STT is awaited (not backgrounded),
                        # since this turn genuinely needs the transcript to decide
                        # what to say next -- an accepted, short pause.
                        transcribed_text = await asyncio.to_thread(ai_engine.speech_to_text, audio_snapshot, SARVAM_LANG_CODE)

                        if len(transcribed_text.strip()) <= 1:
                            # Noise, not even a vague answer -- re-listen without
                            # counting it as a follow-up or losing topic progress.
                            state["audio_buffer"].clear()
                            state["is_processing_api"] = False
                            state["user_started_speaking"] = False
                            state["last_activity_time"] = asyncio.get_event_loop().time()
                            call_complete = False
                        else:
                            print(f"[RAW TRANSCRIPTION]: {transcribed_text}")
                            state["topic_transcripts"].append(transcribed_text)
                            await database.add_call_turn(
                                stream_sid, current_q_index, current_field, state["last_spoken_text"], transcribed_text
                            )

                            combined_transcript = " ".join(state["topic_transcripts"])
                            judgment = await asyncio.to_thread(
                                ai_engine.judge_answer, current_field, combined_transcript,
                                state["followup_count"], SARVAM_LANG_CODE,
                            )

                            if (
                                judgment
                                and judgment.get("needs_followup")
                                and judgment.get("followup_text")
                                and state["followup_count"] < MAX_FOLLOWUPS
                            ):
                                followup_text = judgment["followup_text"]
                                state["followup_count"] += 1
                                state["last_spoken_text"] = followup_text
                                await stream_pcm_to_phone(websocket, stream_sid, await get_filler_pcm())
                                await speak_to_phone(websocket, stream_sid, followup_text)
                                state["audio_buffer"].clear()
                                state["is_processing_api"] = False
                                state["user_started_speaking"] = False
                                state["last_activity_time"] = asyncio.get_event_loop().time()
                                call_complete = False
                            else:
                                # Topic resolved -- either the answer was good enough,
                                # judge_answer failed open, or the follow-up cap was hit.
                                state["pending_bg_tasks"].append(
                                    asyncio.create_task(extract_and_save(stream_sid, current_field, combined_transcript))
                                )
                                call_complete = await advance_to_next_topic(websocket, stream_sid, state)

                    if call_complete:
                        call_status = "completed"
                        print(f"[SYSTEM] Session {stream_sid} completed successfully. Hanging up.")
                        await websocket.close()
                        break
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python3 tests/test_app_followups.py`
Expected: `ALL TESTS PASSED`

- [ ] **Step 5: Run Task 1's test again to confirm no regression**

Run: `python3 tests/test_judge_answer.py`
Expected: `ALL TESTS PASSED`

- [ ] **Step 6: Commit**

```bash
git add app.py tests/test_app_followups.py
git commit -m "Wire dynamic follow-up questions into the call flow"
```

---

## Task 4: Deploy a preview and verify with a real call

**Files:** none (deployment + manual verification only)

- [ ] **Step 1: Deploy a preview**

```bash
cd /Users/siva/Vismaye_sudhakar
vercel deploy --yes
```

Note the resulting preview URL from the output (`https://ivr-voice-assistant-<hash>-siva143viji-4530s-projects.vercel.app`).

- [ ] **Step 2: Confirm Deployment Protection is still off**

```bash
curl -s -o /dev/null -w "GET /ws -> %{http_code}\n" "https://ivr-voice-assistant-<hash>-siva143viji-4530s-projects.vercel.app/ws"
```

Expected: `404` (reaches the app's own routing). If it's `302`, Deployment Protection has been re-enabled on the project since the last session — turn it back off in the Vercel dashboard (`ivr-voice-assistant` project → Settings → Deployment Protection → Vercel Authentication) before continuing.

- [ ] **Step 3: Point Exotel at the new URL and place a call**

Update the Voicebot Applet's URL field to `wss://ivr-voice-assistant-<hash>-siva143viji-4530s-projects.vercel.app/ws` (no query params needed) and click Save. Place a real call, giving deliberately vague answers to the hours/students/story questions to trigger follow-ups.

- [ ] **Step 4: Check the logs**

```bash
vercel logs "https://ivr-voice-assistant-<hash>-siva143viji-4530s-projects.vercel.app" --since 30m -n 200 --expand
```

Confirm: `[SYSTEM] Call line handshaked from Exotel!` appears (proves the call reached this deployment, not a stale one), a follow-up question was spoken for at least one vague answer, and the call completed with `[SYSTEM] Session ... completed successfully.`

- [ ] **Step 5: No commit needed** — this task only deploys and verifies work already committed in Tasks 1-3.
