"""Bridge framing, pacing, barge-in and engine message parsing for /ws-live."""
import asyncio
import base64
import json
import os
import struct
import sys
import time
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("SARVAM_KEY", "test")
os.environ.setdefault("OPENROUTER_API_KEY", "test")

import live_bridge
import live_engines
from live_bridge import BYTES_PER_SECOND, CHUNK_BYTES, LEAD_SECONDS, Player, SpeechDetector, take_chunk


def tone(seconds, amplitude=8000):
    samples = int(seconds * live_bridge.RATE)
    return struct.pack(f"<{samples}h", *((amplitude if i % 20 < 10 else -amplitude) for i in range(samples)))


def silence(seconds):
    return b"\x00\x00" * int(seconds * live_bridge.RATE)


def test_backchannels_do_not_split_words_or_names():
    # The pattern of the 2026-12-05 call: "mm" from the bot cut a child's name
    # in two, and name removal missed both pieces.
    turns = []
    for role, text in [("facilitator", " இவங்க ரெண்டு பேரும் நல்லா கத்துக்கிட்டாங்க. கார்த்த"), ("bot", " ம்"),
                       ("facilitator", "ிக்கும்"), ("bot", "."), ("facilitator", " நல்லா கத்துக்கிட்டாங்க"),
                       ("bot", " ஓ! பரவாயில்லையே, அது எப்படி நடந்துச்சு?"), ("facilitator", " ஆமா")]:
        live_bridge.add_delta(turns, role, text, 0.0)
    assert [t["role"] for t in turns] == ["facilitator", "bot", "facilitator"], turns
    assert "கார்த்திக்கும் நல்லா கத்துக்கிட்டாங்க" in turns[0]["text"]
    redacted = live_bridge.live_extract.redact(turns, ["கார்த்திக்கும்"])
    assert "கார்த்" not in json.dumps(redacted, ensure_ascii=False)
    assert turns[-1] == {"role": "facilitator", "t": 0.0, "text": " ஆமா"}, "a long bot turn still starts a new turn"
    print("test_backchannels_do_not_split_words_or_names PASS")


def test_take_chunk_sends_full_chunks_and_pads_the_rest():
    buffer = bytearray(b"\x01" * (CHUNK_BYTES * 2 + 100))
    assert take_chunk(buffer, flush=False) == b"\x01" * CHUNK_BYTES
    assert take_chunk(buffer, flush=False) == b"\x01" * CHUNK_BYTES
    assert take_chunk(buffer, flush=False) is None, "partial chunk sent before the engine paused"
    last = take_chunk(buffer, flush=True)
    assert len(last) == CHUNK_BYTES and len(last) % 320 == 0
    assert last[:100] == b"\x01" * 100 and last[100:] == b"\x00" * (CHUNK_BYTES - 100)
    assert not buffer and take_chunk(buffer, flush=True) is None
    print("test_take_chunk_sends_full_chunks_and_pads_the_rest PASS")


class FakeClock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t

    async def sleep(self, seconds):
        self.t += seconds
        await asyncio.sleep(0)


def run_player(enqueue_plan, until):
    """Run a Player on a fake clock; returns [(time, chunk, seconds queued ahead)]."""
    clock = FakeClock()
    sent = []

    async def send(chunk):
        sent.append((clock.t, chunk, player.play_until - clock.t))

    player = Player(send, clock=clock, sleep=clock.sleep)

    async def main():
        task = asyncio.create_task(player.run())
        for pcm in enqueue_plan:
            player.enqueue(pcm)
        while not until(sent):
            await asyncio.sleep(0)
        task.cancel()

    asyncio.run(asyncio.wait_for(main(), 5))
    return sent


def test_player_paces_audio_in_real_time():
    one_second = tone(1.0)
    sent = run_player([one_second], until=lambda sent: len(sent) == 10)
    assert all(len(chunk) == CHUNK_BYTES for _, chunk, _ in sent)
    assert b"".join(chunk for _, chunk, _ in sent) == one_second
    # Never more than LEAD_SECONDS of audio queued ahead of playback when a
    # chunk is sent, so a clear drops little; and no burst of the whole second.
    assert all(ahead <= LEAD_SECONDS + 0.001 for _, _, ahead in sent)
    elapsed = sent[-1][0] - sent[0][0]
    assert 0.9 - LEAD_SECONDS - 0.01 <= elapsed <= 0.9, elapsed
    print("test_player_paces_audio_in_real_time PASS")


def test_player_pads_the_tail_after_the_engine_pauses():
    sent = run_player([b"\x02" * (CHUNK_BYTES + 1800)], until=lambda sent: len(sent) == 2)
    tail = sent[1][1]
    assert len(tail) == CHUNK_BYTES and tail[:1800] == b"\x02" * 1800 and tail[1800:] == b"\x00" * (CHUNK_BYTES - 1800)
    print("test_player_pads_the_tail_after_the_engine_pauses PASS")


def test_player_clear_drops_queued_audio():
    clock = FakeClock()
    player = Player(None, clock=clock, sleep=clock.sleep)
    player.enqueue(b"\x00" * BYTES_PER_SECOND)
    player.play_until = clock.t + 0.2
    assert player.busy()
    assert abs(player.clear() - 1.2) < 1e-9
    assert not player.busy()
    print("test_player_clear_drops_queued_audio PASS")


def test_speech_detector_reports_sustained_speech_once():
    detector = SpeechDetector(threshold_dbfs=-35, sustain_seconds=0.3)
    frame = 0.1
    assert not detector.feed(silence(frame), 0.0)
    assert detector.last_voice_at is None
    assert [detector.feed(tone(frame), t / 10) for t in range(1, 6)] == [False, False, True, False, False]
    assert detector.last_voice_at == 0.5
    assert not detector.feed(silence(frame), 0.6), "a pause is not speech"
    assert not detector.feed(tone(frame), 0.7), "a short burst is not a barge-in"
    assert not detector.feed(tone(frame, amplitude=200), 0.8), "quiet line noise is not speech"
    print("test_speech_detector_reports_sustained_speech_once PASS")


def test_openings_are_in_each_engine_voice_and_language():
    import live_prompts
    for engine in ("gpt", "gemini"):
        for lang in ("kn", "ta"):
            pcm = live_bridge.OPENING_PCM[engine, lang]
            seconds = len(pcm) / BYTES_PER_SECOND
            assert len(pcm) % 2 == 0 and 2.0 <= seconds <= 8.0, (engine, lang, seconds)
            # Trimmed: sound starts within the first 0.2 s, so the caller hears
            # the greeting at once.
            assert live_bridge.dbfs(pcm[3200:6400]) > -50, (engine, lang)
            closing = live_bridge.CLOSING_PCM[engine, lang]
            assert len(closing) % 2 == 0 and 2.0 <= len(closing) / BYTES_PER_SECOND <= 6.0, (engine, lang)
    assert "ಈ ವಾರ ನಿಮ್ಮ ಕ್ಲಾಸ್ ಹೇಗಿತ್ತು?" in live_prompts.OPENING_TEXT["kn"]
    assert "ಎಷ್ಟು ಕ್ಲಾಸ್ ತಗೊಂಡ್ರಿ" not in live_prompts.instructions("kn", "gpt"), "old scripted question still in the prompt"
    print("test_openings_are_in_each_engine_voice_and_language PASS")


def test_gpt_live_session_start_and_events():
    engine = live_engines.GptLive("ta")
    start = engine.start_event()["session"]
    assert start["model"] == "gpt-live-1.1"
    assert start["audio"]["format"] == {"type": "audio/pcm", "rate": 16000}
    assert "இந்த வாரம் உங்க கிளாஸ் எப்படி போச்சு?" in start["instructions"], "opening line missing from the context"
    assert "delegation" not in start and "record_fact" not in start["instructions"], "GPT-Live has no tools"
    assert "இந்த நம்பருக்கு முன்னாடி எந்த தகவலும் இல்லை" in start["instructions"], "unknown caller must not get made-up context"
    engine.facilitator = {"name": "Meena", "urgent_note": None,
                          "last": {"date": "28 Nov", "classes": 4, "children": 9, "taught": "letters", "highlight": None}}
    known = engine.start_event()["session"]["instructions"]
    assert "பெயர்: Meena" in known and "போன தடவை (28 Nov) சொன்னது: 4 கிளாஸ்" in known and "letters" in known

    pcm = b"\x01\x02" * 80
    assert engine.parse({"type": "session.started", "session": {"id": "live_1"}}) == [{"kind": "ready", "session_id": "live_1"}]
    assert engine.parse({"type": "session.output_audio.delta", "delta": base64.b64encode(pcm).decode()}) == [{"kind": "audio", "pcm": pcm}]
    assert engine.parse({"type": "session.input_transcript.delta", "delta": "மூணு"}) == [{"kind": "input_text", "text": "மூணு"}]
    assert engine.parse({"type": "session.closed", "reason": "expired", "usage": {"seconds": 61}}) == [
        {"kind": "usage", "usage": {"seconds": 61}}, {"kind": "closed", "reason": "expired"}]
    print("test_gpt_live_session_start_and_events PASS")


def test_gemini_live_setup_and_events():
    engine = live_engines.GeminiLive("kn")
    setup = engine.setup_event()["setup"]
    assert setup["generationConfig"]["speechConfig"]["languageCode"] == "kn-IN"
    declaration = setup["tools"][0]["functionDeclarations"][0]
    assert declaration["parameters"]["type"] == "OBJECT"
    assert declaration["parameters"]["properties"]["topic"]["type"] == "STRING"
    assert "ಈ ವಾರ ನಿಮ್ಮ ಕ್ಲಾಸ್ ಹೇಗಿತ್ತು?" in setup["systemInstruction"]["parts"][0]["text"]
    assert setup["generationConfig"]["speechConfig"]["voiceConfig"]["prebuiltVoiceConfig"]["voiceName"] == "Zephyr"

    out_24k = struct.pack("<2400h", *([1000] * 2400))  # 100 ms at 24 kHz
    events = engine.parse({"serverContent": {"modelTurn": {"parts": [
        {"inlineData": {"mimeType": "audio/pcm;rate=24000", "data": base64.b64encode(out_24k).decode()}}]},
        "outputTranscription": {"text": "ಸರಿ"}}})
    assert events[0]["kind"] == "audio" and abs(len(events[0]["pcm"]) - 3200) <= 4, "not resampled to 16 kHz"
    assert events[1] == {"kind": "output_text", "text": "ಸರಿ"}
    assert engine.parse({"serverContent": {"interrupted": True}}) == [{"kind": "interrupted"}]
    assert engine.parse({"toolCall": {"functionCalls": [{"id": "c1", "name": "flag_urgent", "args": {"note": "x"}}]}}) == [
        {"kind": "tool_call", "id": "c1", "name": "flag_urgent", "args": {"note": "x"}}]
    assert engine.parse({"setupComplete": {}}) == [{"kind": "ready"}]
    print("test_gemini_live_setup_and_events PASS")


class FakeEngine:
    """Streams silence like GPT-Live, replies once the caller has spoken and
    paused, then records facts and ends the call."""
    name = "fake"
    MODEL = "fake-live"
    uses_tools = True
    instances = []

    def __init__(self, lang):
        self.queue = asyncio.Queue()
        self.audio_in = 0
        self.results = []
        self.notes = []
        self.replied = False
        self.facilitator = None
        FakeEngine.instances.append(self)

    async def connect(self):
        await self.queue.put({"kind": "ready"})

    async def send_audio(self, pcm):
        if not self.audio_in:
            await self.queue.put({"kind": "audio", "pcm": silence(0.5)})
        self.audio_in += len(pcm)
        if not self.replied and self.audio_in >= int(1.3 * BYTES_PER_SECOND):
            self.replied = True
            await self.queue.put({"kind": "input_text", "text": "மூணு கிளாஸ் எடுத்தேன்"})
            await self.queue.put({"kind": "output_text", "text": "சரி, அப்புறம் என்ன ஆச்சு?"})
            await self.queue.put({"kind": "audio", "pcm": tone(1.0)})

    async def add_note(self, text):
        self.notes.append(text)

    async def tool_result(self, call, output):
        self.results.append((call["name"], output))

    async def close(self):
        await self.queue.put({"kind": "closed", "reason": "test"})

    async def events(self):
        while True:
            yield await self.queue.get()


def fake_extract(turns, lang):
    return {
        "sessions": {"value": 3, "confidence": "high", "quote": "மூணு கிளாஸ்"},
        "children_per_class": {"value": None, "confidence": "low", "quote": None},
        "taught": {"value": None, "confidence": "low", "quote": None},
        "highlight": {"value": None, "confidence": "low", "quote": None},
        "urgent": {"flag": False, "note": None, "confidence": "high", "quote": None},
        "narrative": "Took three classes.", "quotes": [], "work_observed": ["teaching"],
        "missing": ["children_per_class", "taught", "highlight"], "child_names": [],
    }


def test_call_end_to_end_with_a_fake_engine():
    from fastapi.testclient import TestClient
    import app as app_module

    FakeEngine.instances.clear()
    saved = []

    def fake_db(name):
        async def record(*args, **kwargs):
            saved.append((name, args, kwargs))
        return record

    db = {name: fake_db(name) for name in
          ("create_call", "finish_call", "save_call_parties", "add_staff_note", "save_teacher_data", "save_call_turns")}

    async def find_facilitator(number):
        saved.append(("find_facilitator", (number,), {}))
        return {"name": "Meena", "last": None, "urgent_note": None}
    db["find_facilitator"] = find_facilitator
    frame = 0.1
    with patch.dict(live_engines.ENGINES, {"gpt": FakeEngine}), \
            patch.dict(live_bridge.OPENING_PCM, {("gpt", "ta"): tone(0.3)}), \
            patch.object(live_bridge.live_extract, "extract", fake_extract), \
            patch.object(live_bridge, "SAVE_TO_DB", True), \
            patch.multiple(live_bridge.database, **db), \
            patch("builtins.print", wraps=print) as printed:
        client = TestClient(app_module.app)
        with client.websocket_connect("/ws-live/gpt/ta?sample-rate=16000") as ws:
            ws.send_text(json.dumps({"event": "connected"}))
            ws.send_text(json.dumps({"event": "start", "stream_sid": "sid-live-1", "start": {
                "call_sid": "exo-call-1", "from": "09876501234", "to": "08047112233",
                "media_format": {"encoding": "base64", "sample_rate": "16000"}}}))

            def send(pcm):
                ws.send_text(json.dumps({"event": "media", "media": {"payload": base64.b64encode(pcm).decode()}}))
                time.sleep(0.05)

            received = []

            def receive_until(predicate):
                while not predicate():
                    received.append(json.loads(ws.receive_text()))

            # The opening plays first: three chunks of 100 ms. Caller audio
            # before it ends is dropped, so wait for its playback to finish.
            receive_until(lambda: sum(m["event"] == "media" for m in received) >= 3)
            time.sleep(0.5)
            # Caller answers over silent bot audio (not a barge-in) and pauses;
            # the fake engine replies with one second of audio.
            for _ in range(8):
                send(tone(frame))
            for _ in range(5):
                send(silence(frame))
            receive_until(lambda: sum(m["event"] == "media" for m in received) >= 10)
            # The caller talks over the bot: the bridge must clear playback.
            for _ in range(4):
                send(tone(frame))
            receive_until(lambda: any(m["event"] == "clear" for m in received))
            engine = FakeEngine.instances[-1]
            engine.queue.put_nowait({"kind": "tool_call", "id": "1", "name": "record_fact",
                                     "args": {"topic": "sessions", "value": "3", "quote": "மூணு"}})
            engine.queue.put_nowait({"kind": "tool_call", "id": "2", "name": "end_call", "args": {"reason": "done"}})
            try:
                receive_until(lambda: False)
            except Exception:
                pass  # the bridge closed the Exotel socket after end_call
            # The extraction runs after the socket closes; leaving this block
            # would cancel the handler, so wait for the logged record.
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and not any(
                    str(call.args[0]).startswith("[LIVE-RECORD") for call in printed.call_args_list if call.args):
                time.sleep(0.05)

    media = [m for m in received if m["event"] == "media"]
    assert all(len(base64.b64decode(m["media"]["payload"])) == CHUNK_BYTES for m in media)
    assert all(m["streamSid"] == "sid-live-1" for m in media)
    assert [m for m in received if m["event"] == "clear"] == [{"event": "clear", "stream_sid": "sid-live-1"}]
    assert ("record_fact", {"ok": True, "still_open": ["children_per_class", "taught", "highlight", "urgent"]}) in engine.results
    assert engine.audio_in > 0

    lines = [str(call.args[0]) for call in printed.call_args_list if call.args]
    parts = [line.split("] ", 1)[1] for line in lines if line.startswith("[LIVE-RECORD sid-live-1 ")]
    record = json.loads("".join(parts))
    assert record["status"] == "completed" and record["end_reason"] == "end_call"
    assert record["facts"]["sessions"]["value"] == "3"
    assert record["metrics"]["barge_ins"] == 1
    assert record["metrics"]["reply_gaps_s"], "reply latency not measured"
    assert record["transcript"][0]["role"] == "bot" and "எப்படி போச்சு?" in record["transcript"][0]["text"]
    assert record["transcript"][1] == {"role": "facilitator", "t": record["transcript"][1]["t"], "text": "மூணு கிளாஸ் எடுத்தேன்"}
    assert record["portal"]["feedback"]["classes"] == 3
    assert record["portal"]["calls"]["staff_note"].startswith("Call summary: Took three classes.")
    assert record["portal"]["calls"]["needs_review"] is True
    names = [name for name, _, _ in saved]
    assert sorted(names[:2]) == ["create_call", "find_facilitator"], saved
    assert names[2:] == ["finish_call", "save_call_parties", "add_staff_note", "save_teacher_data", "save_call_turns"], saved
    assert dict((n, a) for n, a, _ in saved)["find_facilitator"] == ("9876501234",)
    assert engine.facilitator == {"name": "Meena", "last": None, "urgent_note": None}, "context not passed to the engine"
    assert saved[3][1] == ("sid-live-1", "09876501234", "08047112233", "exo-call-1")
    assert saved[4][2] == {"urgent": False, "needs_review": True}
    assert saved[5][1] == ("sid-live-1", {"classes": 3}), "null fields must not overwrite"
    assert saved[6][1][1][0]["question_text"].endswith("எப்படி போச்சு?")
    assert saved[6][1][1][0]["raw_transcript"] == "மூணு கிளாஸ் எடுத்தேன்"
    everything_logged = "\n".join(lines) + json.dumps(record)
    assert "9876501234" not in everything_logged and "8047112233" not in everything_logged and "01234" not in everything_logged, \
        "a phone number reached the logs"
    assert record["metrics"]["facilitator_known"] is True
    print("test_call_end_to_end_with_a_fake_engine PASS")


class FakeSocket:
    def __init__(self):
        self.sent = []
        self.closed = False

    async def send_text(self, text):
        self.sent.append(json.loads(text))

    async def close(self):
        self.closed = True


def test_clock_sends_reminders_in_pauses_and_stops_the_call():
    async def main():
        call = live_bridge.LiveCall(FakeSocket(), "gpt", "kn")
        call.engine = FakeEngine("kn")
        call.sid = "sid-clock"
        call.started = time.monotonic()
        call.opening_done_at = 0.0
        call.detector.last_voice_at = 0.1  # the caller has spoken
        call.engine_ready = True
        call.facts["sessions"] = {"value": "3", "quote": "", "t": 0}
        # The bot speaks until 1.5 s, so the first reminder waits for the pause.
        call.bot_voice_until = 1.5
        call.closing = tone(0.3)
        player = asyncio.create_task(call.player.run())
        clock = asyncio.create_task(call.run_clock())
        await asyncio.wait_for(call.hung_up.wait(), 8)
        await clock
        player.cancel()
        return call

    with patch.object(live_bridge, "REMIND_AT", (0.5,)), patch.object(live_bridge, "CLOSE_AT", 3.0), \
            patch.object(live_bridge, "HARD_STOP_AT", 4.0), patch.object(live_bridge, "FINAL_NOTE_BEFORE_STOP", 0.5), \
            patch("builtins.print"):
        call = asyncio.run(main())
    notes = call.engine.notes
    assert notes[0].startswith("[Call system] Still open: children per class, what was taught"), notes
    assert "sessions held" not in notes[0], "a recorded goal is still listed as open"
    assert call.metrics["notes_sent"] == 3 and "Start closing now" in notes[1] and "must end now" in notes[2], notes
    assert call.ws.closed and call.status == "hard_stop"
    assert [m["event"] for m in call.ws.sent] == ["media"] * 3, "the closing clip must play before the hang-up"
    assert call.turns[-1]["text"].endswith("வணக்கம்!") or call.turns[-1]["text"].endswith("ನಮಸ್ಕಾರ!")
    print("test_clock_sends_reminders_in_pauses_and_stops_the_call PASS")


def test_goal_tracker_fills_goals_flags_urgent_and_ends_after_goodbye():
    checks = []

    def fake_check_goals(turns, lang):
        checks.append(len(turns))
        done = len(checks) >= 2
        return {"covered": {"sessions": True, "children_per_class": done, "taught": False, "highlight": False, "urgent": done},
                "values": {"sessions": "7", "children_per_class": "10-12" if done else None, "taught": None, "highlight": None},
                "urgent_flag": done, "urgent_note": "A child stopped coming." if done else None, "goodbye_said": done}

    class ToolFree(FakeEngine):
        uses_tools = False

    async def main():
        call = live_bridge.LiveCall(FakeSocket(), "gpt", "ta")
        call.engine = ToolFree("ta")
        call.sid = "sid-goals"
        call.started = time.monotonic()
        call.opening_done_at = 0.0
        call.detector.last_voice_at = 0.1
        call.engine_ready = True
        call.turns = [{"role": "facilitator", "t": 0.1, "text": "ஏழு கிளாஸ்"}]
        clock = asyncio.create_task(call.run_clock())
        await asyncio.sleep(0.8)
        call.turns.append({"role": "bot", "t": 0.9, "text": "ரொம்ப நன்றி, வணக்கம்."})
        await asyncio.wait_for(call.hung_up.wait(), 6)
        clock.cancel()
        return call

    with patch.object(live_bridge, "TRACK_EVERY", 0.5), \
            patch.object(live_bridge.live_extract, "check_goals", fake_check_goals), patch("builtins.print"):
        call = asyncio.run(main())
    assert len(checks) == 2, "the tracker must wait for new transcript text"
    assert call.facts["sessions"]["value"] == "7" and call.facts["children_per_class"]["value"] == "10-12"
    assert call.urgent_notes == ["A child stopped coming."] and call.facts["urgent"]["value"] == "flagged"
    assert call.ending == "goodbye" and call.status == "completed" and call.ws.closed
    print("test_goal_tracker_fills_goals_flags_urgent_and_ends_after_goodbye PASS")


if __name__ == "__main__":
    test_take_chunk_sends_full_chunks_and_pads_the_rest()
    test_player_paces_audio_in_real_time()
    test_player_pads_the_tail_after_the_engine_pauses()
    test_player_clear_drops_queued_audio()
    test_speech_detector_reports_sustained_speech_once()
    test_openings_are_in_each_engine_voice_and_language()
    test_gpt_live_session_start_and_events()
    test_gemini_live_setup_and_events()
    test_call_end_to_end_with_a_fake_engine()
    test_clock_sends_reminders_in_pauses_and_stops_the_call()
    test_backchannels_do_not_split_words_or_names()
    test_goal_tracker_fills_goals_flags_urgent_and_ends_after_goodbye()
    print("ALL TESTS PASSED")
