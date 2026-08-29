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
import time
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


async def _noop_warm():
    pass


def make_client():
    from fastapi.testclient import TestClient
    import app as app_module
    # The scripted-TTS cache would otherwise swallow text_to_speech calls that
    # these tests use to observe what was spoken: clear it per test, and disable
    # the background warmer so cache misses happen exactly at speak time, keeping
    # call_log's "tts" entries in true spoken order.
    app_module._scripted_pcm_cache.clear()
    app_module.warm_scripted_cache = _noop_warm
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
    # Turn processing now runs as a concurrent task: after the last audio chunk
    # is received here, the task still needs a beat to re-open the listening
    # window, and anything sent before that is (correctly) discarded as
    # talk-over. Give it that beat so the next burst counts as an answer.
    time.sleep(0.15)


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
            # The empty-transcript turn runs as a task; anything sent before it
            # re-opens the listening window would be discarded as talk-over.
            time.sleep(0.3)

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


async def fake_add_call_turn_raises(stream_sid, turn_index, field, question_text, raw_transcript):
    call_log.append(("db_add_call_turn_attempt", turn_index, field))
    raise RuntimeError("db unavailable")


def test_add_call_turn_failure_does_not_crash_call():
    # database.add_call_turn has no internal error handling, and this is the one
    # write in the eligible-field branch that runs inline (not backgrounded) --
    # so a transient DB failure here must be caught locally and cost only this
    # turn's raw-transcript logging, not abort the whole call for the caller.
    call_log.clear()
    stt = make_fake_speech_to_text({1: "Shiva", 2: "not sure, a few"})
    with patch("ai_engine.text_to_speech", fake_text_to_speech), \
         patch("ai_engine.speech_to_text", stt), \
         patch("ai_engine.judge_answer", return_value={"needs_followup": False, "followup_text": None}), \
         patch("ai_engine.normalize_and_extract_data", return_value={"hours": 5}), \
         patch("database.create_call", fake_create_call), \
         patch("database.add_call_turn", fake_add_call_turn_raises), \
         patch("database.save_teacher_data", fake_save_teacher_data), \
         patch("database.finish_call", fake_finish_call), \
         patch("database.init_db", lambda: asyncio.sleep(0)), \
         patch("audio_utils.analyze_vad", fake_analyze_vad):

        client = make_client()
        with client.websocket_connect("/ws") as ws:
            ws.send_text(json.dumps({"event": "start", "stream_sid": "sid-6"}))
            drain_chunks(ws, 1)  # opening "name" question

            send_media_burst(ws, marker=1)
            drain_chunks(ws, 2)  # filler + "hours" question

            # add_call_turn raises here -- call must survive and still advance
            # to "students" (filler + question), not crash or hang.
            send_media_burst(ws, marker=2)
            drain_chunks(ws, 2)  # filler + "students" question

    spoken = [c[1] for c in call_log if c[0] == "tts"]
    assert spoken[-1] == "நல்லது! உங்க கிட்ட மொத்தம் எத்தனை மாணவங்க படிக்குறாங்க?", spoken
    # The "name" field also hits fake_add_call_turn_raises via its own backgrounded
    # transcribe_and_save task -- that failure is pre-existing, isolated behavior
    # (fire-and-forget task, no crash) and out of scope here. This assertion only
    # checks the "hours" (foreground) attempt this fix targets.
    hours_attempts = [c for c in call_log if c[0] == "db_add_call_turn_attempt" and c[2] == "hours"]
    assert len(hours_attempts) == 1, hours_attempts
    print("test_add_call_turn_failure_does_not_crash_call PASS")


def test_talkover_audio_discarded():
    # Audio that arrives while the bot is speaking (talk-over, echo) must be
    # discarded when the bot's turn ends, not processed as the caller's answer
    # to the question that was just asked -- processing it shifts every
    # subsequent answer one turn late (proven by the instrumented live call
    # e64d6bd1: hours answer judged as students, students answer judged as story).
    call_log.clear()
    stt = make_fake_speech_to_text({7: "WRONG-EARLY", 1: "Shiva"})
    with patch("ai_engine.text_to_speech", fake_text_to_speech), \
         patch("ai_engine.speech_to_text", stt), \
         patch("ai_engine.judge_answer", return_value={"needs_followup": False, "followup_text": None}), \
         patch("ai_engine.normalize_and_extract_data", return_value={"tamil": "சிவா", "english": "Shiva"}), \
         patch("database.create_call", fake_create_call), \
         patch("database.add_call_turn", fake_add_call_turn), \
         patch("database.save_teacher_data", fake_save_teacher_data), \
         patch("database.finish_call", fake_finish_call), \
         patch("database.init_db", lambda: asyncio.sleep(0)), \
         patch("audio_utils.analyze_vad", fake_analyze_vad):

        client = make_client()
        with client.websocket_connect("/ws") as ws:
            ws.send_text(json.dumps({"event": "start", "stream_sid": "sid-7"}))
            # Talk over the opening question: this burst arrives while the
            # bot is still streaming its greeting, so the reader loop must
            # discard it in real time.
            send_media_burst(ws, marker=7)
            drain_chunks(ws, 1)  # opening "name" question
            time.sleep(0.3)  # ensure the listening window has re-opened
            # Now answer for real, after the bot finished speaking.
            send_media_burst(ws, marker=1)
            drain_chunks(ws, 2)  # filler + "hours" question
            time.sleep(0.2)  # let the backgrounded name transcription land

    assert not any("WRONG-EARLY" in str(c) for c in call_log), \
        [c for c in call_log if "WRONG-EARLY" in str(c)]
    name_rows = [c for c in call_log if c[0] == "db_add_call_turn" and c[2] == "name"]
    assert name_rows and name_rows[0][4] == "Shiva", name_rows
    print("test_talkover_audio_discarded PASS")


class FakeWebSocket:
    def __init__(self):
        self.closed = False

    async def close(self):
        self.closed = True


def test_timeout_monitor_tiers():
    # An engaged caller (has_ever_spoken=True) idle for 20s must NOT be cut
    # (mid-call threshold is 30s), but a caller who never spoke idle for 20s
    # must be cut (abandoned-call threshold stays 14s).
    import app as app_module

    async def run_monitor_once(has_ever_spoken):
        ws = FakeWebSocket()
        sid = f"sid-timeout-{has_ever_spoken}"
        now = asyncio.get_event_loop().time()
        app_module.session_states[sid] = {
            "user_started_speaking": False,
            "has_ever_spoken": has_ever_spoken,
            "last_activity_time": now - 20.0,  # 20s idle: between the two thresholds
            "current_q_index": 1,
            "followup_count": 0,
            "seq": 0,
            "call_start_time": now,
        }
        monitor = asyncio.ensure_future(app_module.call_timeout_monitor(ws, sid))
        await asyncio.sleep(1.3)  # monitor ticks once per second
        monitor.cancel()
        del app_module.session_states[sid]
        return ws.closed

    assert asyncio.run(run_monitor_once(has_ever_spoken=True)) is False, "engaged caller cut too early"
    assert asyncio.run(run_monitor_once(has_ever_spoken=False)) is True, "abandoned call not cut at 14s"
    print("test_timeout_monitor_tiers PASS")


if __name__ == "__main__":
    test_single_followup_then_resolves()
    test_cap_enforced_even_if_llm_always_says_yes()
    test_empty_transcript_relistens()
    test_name_field_unaffected()
    test_judge_answer_failure_fails_open()
    test_add_call_turn_failure_does_not_crash_call()
    test_talkover_audio_discarded()
    test_timeout_monitor_tiers()
    print("ALL TESTS PASSED")
