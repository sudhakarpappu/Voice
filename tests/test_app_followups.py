"""Exercise the weekly survey over the Exotel WebSocket with fake providers."""
import asyncio
import base64
import json
import sys
import os
import time
from threading import Event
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


async def fake_add_staff_note(stream_sid, note, *, urgent):
    call_log.append(("staff_note", note, urgent))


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


def drain_opening(ws):
    import app

    for _ in range((len(app.OPENING_PCM) + 319) // 320):
        ws.receive_json()
    time.sleep(0.15)


def test_opening_media_does_not_wait_for_database():
    import app

    call_log.clear()
    release_database = Event()
    registered = Event()

    async def delayed_create_call(stream_sid):
        await asyncio.to_thread(release_database.wait, 3)
        await fake_create_call(stream_sid)
        registered.set()

    with patch("database.create_call", delayed_create_call), \
         patch("database.finish_call", fake_finish_call), \
         patch("ai_engine.text_to_speech") as tts:
        with make_client().websocket_connect("/ws") as ws:
            started = time.monotonic()
            ws.send_json({"event": "start", "stream_sid": "opening"})
            try:
                message = ws.receive_json()
                elapsed = time.monotonic() - started
                assert elapsed < 1.0, elapsed
                assert not registered.is_set()
                assert base64.b64decode(message["media"]["payload"]) == app.OPENING_PCM[:320]
                tts.assert_not_called()
            finally:
                release_database.set()
            ws.send_json({"event": "stop"})
    assert ("db_create_call", "opening") in call_log
    assert ("db_finish_call", "ended_by_caller") in call_log
    print(f"Opening first media: {elapsed * 1000:.1f}ms with call registration held open")


def verdict(action, say=None, note=None, **extracted):
    return {"action": action, "say": say, "staff_note": note, "extracted": extracted}


def readback(*, confirmed=False, field=None, value=None, other_wrong=False):
    return {"confirmed": confirmed, "other_wrong": other_wrong, "field": field, "value": value, "urgent": False, "staff_note": None}


def test_weekly_survey_and_number_correction():
    from fastapi import WebSocketDisconnect
    import app

    call_log.clear()
    transcripts = {
        1: "3", 2: "30 நிமிடம்", 3: "12", 4: "Maya learned addition",
        5: "இல்லை", 6: "இல்லை, வகுப்புகள்", 7: "4", 8: "ஆம்",
        9: "WRONG-EARLY", 10: "",
    }
    with patch("ai_engine.text_to_speech", fake_text_to_speech), \
         patch("ai_engine.speech_to_text", side_effect=make_fake_speech_to_text(transcripts)) as stt, \
         patch("ai_engine.judge_answer", side_effect=[
             verdict("clarify", say="ஒரு வகுப்பு எவ்வளவு நேரம்?", classes=3),
             verdict("accept", minutes_per_class=30),
             verdict("accept", children_per_class=12),
             verdict("accept", taught="A child learned addition"),
             verdict("accept"),
         ]) as judge, \
         patch("ai_engine.summarize_details", return_value="கூட்டல் சொல்லிக் கொடுத்தீங்க") as summarize, \
         patch("ai_engine.judge_readback", side_effect=[
             readback(field="classes"), readback(field="classes", value=4), readback(confirmed=True),
         ]) as judge_readback, \
         patch("database.create_call", fake_create_call), \
         patch("database.save_teacher_data", fake_save_teacher_data), \
         patch("database.finish_call", fake_finish_call), \
         patch("audio_utils.analyze_vad", fake_analyze_vad):
        with make_client().websocket_connect("/ws") as ws:
            ws.send_json({"event": "start", "stream_sid": "weekly"})
            send_media_burst(ws, 9)   # Talk-over must be discarded.
            drain_opening(ws)
            send_media_burst(ws, 10)  # Empty STT must reopen listening.
            time.sleep(0.15)
            for marker, output in [(1, 2), (2, 2), (3, 2), (4, 2), (5, 2), (6, 1), (7, 1), (8, 1)]:
                send_media_burst(ws, marker)
                drain_chunks(ws, output)
            try:
                ws.receive_json()
            except WebSocketDisconnect:
                pass
            else:
                raise AssertionError("Confirmed call should disconnect")

    assert stt.call_count == 9
    assert judge.call_args_list[0].args[:3] == ("classes", "3", 0)
    assert judge.call_args_list[1].args[:3] == ("classes", "3 30 நிமிடம்", 1)
    assert judge.call_args_list[2].args[:3] == ("children", "12", 0)
    assert judge_readback.call_args_list[1].args[2] == "classes"
    assert ("db_save_teacher_data", {"minutes_per_class": 30, "hours_taught": 1.5}) in call_log
    assert ("db_save_teacher_data", {"classes": 4, "hours_taught": 2.0}) in call_log
    assert ("db_finish_call", "completed") in call_log
    spoken = [row[1] for row in call_log if row[0] == "tts"]
    assert app._lang["corrections"]["classes"] in spoken
    numbers = app._lang["readback"].format(classes=4, minutes_per_class=30, children_per_class=12)
    assert f"{numbers}. கூட்டல் சொல்லிக் கொடுத்தீங்க, {app._lang['no_highlight']}. {app._lang['confirm']}" in spoken
    summarize.assert_called_once_with("A child learned addition", None, app.SARVAM_LANG_CODE)
    assert "Maya" not in str(call_log)


def test_off_topic_urgent_and_one_followup_limit():
    import app

    call_log.clear()
    with patch("ai_engine.text_to_speech", fake_text_to_speech), \
         patch("ai_engine.speech_to_text", make_fake_speech_to_text({
             1: "about pay", 2: "a few", 3: "not sure", 4: "child at risk", 5: "art",
         })), \
         patch("ai_engine.judge_answer", side_effect=[
             verdict("off_topic", note="Asked about pay"),
             verdict("clarify", say="How many classes?"),
             verdict("clarify", say="Asked twice"),
             verdict("urgent", note="A child may be at risk"),
             None,
         ]) as judge, \
         patch("database.create_call", fake_create_call), \
         patch("database.add_staff_note", fake_add_staff_note), \
         patch("database.save_teacher_data", fake_save_teacher_data), \
         patch("database.finish_call", fake_finish_call), \
         patch("audio_utils.analyze_vad", fake_analyze_vad):
        with make_client().websocket_connect("/ws") as ws:
            ws.send_json({"event": "start", "stream_sid": "staff-notes"})
            drain_opening(ws)
            for marker, output in [(1, 3), (2, 2), (3, 2), (4, 3), (5, 2)]:
                send_media_burst(ws, marker)
                drain_chunks(ws, output)

    assert judge.call_args_list[1].args[:3] == ("classes", "a few", 0)
    assert judge.call_args_list[2].args[:3] == ("classes", "a few not sure", 1)
    assert ("staff_note", "Asked about pay", False) in call_log
    assert ("staff_note", "A child may be at risk", True) in call_log
    spoken = [row[1] for row in call_log if row[0] == "tts"]
    assert app._lang["urgent"] in spoken
    assert "Asked twice" not in spoken
    assert spoken[-1] == app.QUESTIONS[3]["text"]


def run_readback_loop(readbacks, sid):
    # Four answers, then one burst per read-back reply.
    call_log.clear()
    transcripts = {1: "3", 2: "30", 3: "12", 4: "art", 5: "no", 6: "different", 7: "not a number"}
    with patch("ai_engine.text_to_speech", fake_text_to_speech), \
         patch("ai_engine.speech_to_text", side_effect=make_fake_speech_to_text(transcripts)), \
         patch("ai_engine.judge_answer", side_effect=[
             verdict("accept", classes=3, minutes_per_class=30),
             verdict("accept", children_per_class=12),
             verdict("accept", taught="Art"),
             verdict("accept", highlight="A child read alone"),
         ]), \
         patch("ai_engine.summarize_details", return_value="art"), \
         patch("ai_engine.judge_readback", side_effect=readbacks), \
         patch("database.create_call", fake_create_call), \
         patch("database.add_staff_note", fake_add_staff_note), \
         patch("database.save_teacher_data", fake_save_teacher_data), \
         patch("database.finish_call", fake_finish_call), \
         patch("audio_utils.analyze_vad", fake_analyze_vad):
        with make_client().websocket_connect("/ws") as ws:
            ws.send_json({"event": "start", "stream_sid": sid})
            drain_opening(ws)
            outputs = [2, 2, 2, 2] + [1] * len(readbacks)
            for marker, output in enumerate(outputs, start=1):
                send_media_burst(ws, marker)
                drain_chunks(ws, output)
    return [row[1] for row in call_log if row[0] == "tts"]


def test_readback_asks_for_a_number_only_once():
    import app

    spoken = run_readback_loop([readback(), readback()], "no-loop")
    assert spoken.count(app._lang["which_number"]) == 1
    assert spoken[-1] == app.CLOSING_TEXT
    assert ("staff_note", "Caller did not confirm the read-back and named no number.", False) in call_log
    assert ("db_finish_call", "completed") in call_log


def test_disputed_summary_ends_politely_without_number_question():
    import app

    spoken = run_readback_loop([{**readback(), "other_wrong": True}], "disputed")
    assert app._lang["which_number"] not in spoken
    assert spoken[-1] == app.CLOSING_TEXT
    assert ("staff_note", "Caller said the spoken summary was not right.", False) in call_log


def test_thank_you_replaces_okay_lines():
    import app

    for lines in (app.LANGUAGES["ta"], app.LANGUAGES["kn"]):
        for key in ("filler_text", "closing_text", "off_topic"):
            assert "சரி" not in lines[key] and "ಸರಿ" not in lines[key], key
    assert app.LANGUAGES["ta"]["filler_text"].startswith("நன்றி")
    assert app.LANGUAGES["kn"]["filler_text"].startswith("ಧನ್ಯವಾದ")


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
    test_opening_media_does_not_wait_for_database()
    test_weekly_survey_and_number_correction()
    test_off_topic_urgent_and_one_followup_limit()
    test_readback_asks_for_a_number_only_once()
    test_disputed_summary_ends_politely_without_number_question()
    test_thank_you_replaces_okay_lines()
    test_timeout_monitor_tiers()
    print("ALL TESTS PASSED")
