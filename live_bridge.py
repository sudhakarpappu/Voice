"""Exotel Voicebot <-> native speech engine bridge for free-flowing test calls.

Route: /ws-live/{engine}/{lang}, engine "gpt" (GPT-Live) or "gemini" (Gemini
Live), lang "kn" or "ta". Point the Exotel Voicebot applet at
wss://<host>/ws-live/<engine>/<lang>?sample-rate=16000 so both legs carry
16 kHz PCM16 and audio passes through without resampling.

The opening plays first, pre-generated in the engine's own voice
(live_openings.py); then the engine leads the conversation from the context
prompt in live_prompts. The call record always goes to the function logs. It
is also written to the database (calls, feedback, call_turns) only when
LIVE_SAVE_TO_DB=1, which is set per deployment on the test preview whose
DATABASE_URL is the separate test database.
"""
import asyncio
import audioop  # Removed in Python 3.13; .python-version pins 3.12, and pydub needs it too.
import base64
import json
import math
import os
import statistics
import time
from datetime import datetime, timezone
from pathlib import Path

import fastapi

import database
import live_engines
import live_extract
import live_prompts

router = fastapi.APIRouter()

RATE = 16000
BYTES_PER_SECOND = RATE * 2
# Exotel takes media in multiples of 320 bytes and at least 3,200 bytes:
# 100 ms at 16 kHz.
CHUNK_BYTES = 3200
# Audio is sent at most this far ahead of playback, so a clear drops little.
LEAD_SECONDS = 0.2
# A partial chunk is padded and sent once the engine pauses this long.
FLUSH_AFTER_SECONDS = 0.08

# Caller speech this loud for this long while the bot is talking is a
# barge-in: queued bot audio is cleared on Exotel's side and ours. -38 dBFS is
# the speech-start level the scripted pipeline uses (audio_utils.analyze_vad).
BARGE_IN_DBFS = float(os.getenv("LIVE_BARGE_IN_DBFS", "-38"))
BARGE_IN_SECONDS = float(os.getenv("LIVE_BARGE_IN_SECONDS", "0.3"))
# GPT-Live streams output audio all the time, silence included: only bot audio
# louder than this counts as bot speech.
BOT_VOICE_DBFS = -50.0

# Time budget from the start event. The latest hang-up (END_BY) plus the
# extraction (live_extract.TIMEOUT_SECONDS) must stay under the function's
# maxDuration in vercel.json: 300 s on the current Vercel plan. On a plan that
# allows 800 s, use close 300 and hard stop 480.
CLOSE_AT = float(os.getenv("LIVE_CLOSE_AT_SECONDS", "200"))
HARD_STOP_AT = float(os.getenv("LIVE_HARD_STOP_SECONDS", "240"))
REMIND_AT = (CLOSE_AT * 0.5, CLOSE_AT * 0.8)
FINAL_NOTE_BEFORE_STOP = 30.0
SILENT_CALLER_TIMEOUT = 30.0
# Before hanging up, the bot may finish its sentence: at most this long after
# an end_call or goodbye, and never later than END_GRACE after the hard stop.
# At the hard stop it gets HARD_STOP_DRAIN, then the closing clip plays.
END_CALL_DRAIN_TIMEOUT = 15.0
HARD_STOP_DRAIN = 5.0
END_GRACE = 12.0
# For engines without tools, the goals are checked from the transcript this
# often while it grows (live_extract.check_goals).
TRACK_EVERY = 10.0
# A turn of at most this many characters from the other speaker ("mm", "ஆஹா,")
# is a backchannel and does not split the current speaker's words.
BACKCHANNEL_CHARS = 12
# A call-system note waits for a pause in bot speech, at most this long.
NOTE_MAX_WAIT = 8.0

# USD rates for the cost estimate. GPT-Live bills active session seconds;
# Gemini is estimated from audio minutes (report section 5, gemini-3.8-live).
GPT_LIVE_USD_PER_MINUTE = 0.05
GEMINI_INPUT_USD_PER_MINUTE = 0.005
GEMINI_OUTPUT_USD_PER_MINUTE = 0.018

# Off by default, so a deployment with the production DATABASE_URL never
# stores test calls.
SAVE_TO_DB = os.getenv("LIVE_SAVE_TO_DB") == "1"

# Log lines longer than this are split, so the record survives log transports.
LOG_PART_CHARS = 3000


def clips(kind):
    return {
        (engine, lang): (Path(__file__).parent / "assets" / f"live-{kind}-{engine}-{lang}.pcm").read_bytes()
        for engine in live_engines.ENGINES for lang in live_prompts.OPENING_TEXT
    }


OPENING_PCM = clips("opening")
CLOSING_PCM = clips("closing")


def add_delta(turns, role, text, t):
    """Add transcript text to the turns. Deltas from the two speakers
    interleave; a short backchannel from the other speaker must not cut a word
    or a name in two, or name removal misses the pieces."""
    if turns and turns[-1]["role"] == role:
        turns[-1]["text"] += text
    elif len(turns) >= 2 and turns[-2]["role"] == role and len(turns[-1]["text"].strip()) <= BACKCHANNEL_CHARS:
        turns[-2]["text"] += text
    else:
        turns.append({"role": role, "t": t, "text": text})


def last_digits(number, count=10):
    digits = "".join(ch for ch in str(number or "") if ch.isdigit())
    return digits[-count:] if digits else None


def take_chunk(buffer, flush):
    """Pop the next Exotel media chunk from buffer: CHUNK_BYTES, or on flush the
    rest padded with silence to CHUNK_BYTES. None when nothing is ready."""
    if len(buffer) >= CHUNK_BYTES:
        chunk = bytes(buffer[:CHUNK_BYTES])
        del buffer[:CHUNK_BYTES]
        return chunk
    if flush and buffer:
        chunk = bytes(buffer).ljust(CHUNK_BYTES, b"\x00")
        buffer.clear()
        return chunk
    return None


class Player:
    """Sends queued 16 kHz PCM to Exotel in real time, LEAD_SECONDS ahead of
    the playback clock, instead of in bursts."""

    def __init__(self, send, clock=time.monotonic, sleep=asyncio.sleep):
        self.send = send
        self.clock = clock
        self.sleep = sleep
        self.buffer = bytearray()
        self.play_until = 0.0  # clock time when the audio already sent ends
        self.last_enqueue = 0.0
        self.wake = asyncio.Event()

    def enqueue(self, pcm):
        self.buffer.extend(pcm)
        self.last_enqueue = self.clock()
        self.wake.set()

    def clear(self):
        """Drop queued audio; Exotel drops what it holds on a clear event."""
        dropped = self.queued_seconds()
        self.buffer.clear()
        self.play_until = self.clock()
        return dropped

    def busy(self):
        return bool(self.buffer) or self.play_until > self.clock()

    def queued_seconds(self):
        """Audio not yet played: in our buffer or sent ahead to Exotel."""
        return len(self.buffer) / BYTES_PER_SECOND + max(0.0, self.play_until - self.clock())

    async def run(self):
        while True:
            if not self.buffer:
                self.wake.clear()
                await self.wake.wait()
                continue
            ahead = self.play_until - self.clock()
            # The 1 ms margin stops float rounding from looping on tiny sleeps.
            if ahead > LEAD_SECONDS + 0.001:
                await self.sleep(ahead - LEAD_SECONDS)
                continue
            chunk = take_chunk(self.buffer, self.clock() - self.last_enqueue >= FLUSH_AFTER_SECONDS)
            if chunk is None:
                await self.sleep(FLUSH_AFTER_SECONDS / 4)
                continue
            await self.send(chunk)
            self.play_until = max(self.play_until, self.clock()) + len(chunk) / BYTES_PER_SECOND


def dbfs(pcm):
    rms = audioop.rms(pcm, 2) if pcm else 0
    return 20 * math.log10(rms / 32768) if rms else -math.inf


class SpeechDetector:
    """Energy check on caller audio. feed() returns True once per run of speech
    that lasts BARGE_IN_SECONDS; last_voice_at feeds the reply latency."""

    def __init__(self, threshold_dbfs=BARGE_IN_DBFS, sustain_seconds=BARGE_IN_SECONDS):
        self.threshold = threshold_dbfs
        self.sustain = sustain_seconds
        self.voiced_seconds = 0.0
        self.fired = False
        self.last_voice_at = None

    def feed(self, pcm, now):
        if dbfs(pcm) <= self.threshold:
            self.voiced_seconds = 0.0
            self.fired = False
            return False
        self.last_voice_at = now
        self.voiced_seconds += len(pcm) / BYTES_PER_SECOND
        if not self.fired and self.voiced_seconds >= self.sustain:
            self.fired = True
            return True
        return False


class LiveCall:
    def __init__(self, websocket, engine, lang):
        self.ws = websocket
        self.lang = lang
        self.opening = OPENING_PCM[engine, lang]
        self.closing = CLOSING_PCM[engine, lang]
        self.closing_started = False
        self.engine = live_engines.ENGINES[engine](lang)
        self.player = Player(self.send_media)
        self.detector = SpeechDetector()
        self.sid = None
        self.exotel_rate = RATE
        self.inbound_state = self.outbound_state = None
        self.started = None
        self.started_at = None
        self.status = "disconnected"
        self.ending = None
        self.opening_done_at = None
        self.engine_ready = False
        self.turns = []
        self.facts = {}
        self.urgent_notes = []
        self.notes = []
        self.notes_since = None
        self.usage = {}
        self.metrics = {"engine_ready_s": None, "first_reply_s": None, "reply_gaps_s": [], "barge_ins": 0,
                        "engine_interruptions": 0, "dropped_opening_audio_s": 0.0, "caller_audio_s": 0.0,
                        "bot_audio_s": 0.0, "bot_speech_s": 0.0, "bot_overlaps": 0,
                        "tool_calls": 0, "notes_sent": 0, "goal_checks": 0, "facilitator_known": False}
        # When the last audible bot audio was received, and when it ends playing.
        self.last_bot_voice_at = self.bot_voice_until = 0.0
        self.reply_pending = False
        self.tasks = []
        self.hung_up = asyncio.Event()
        self.registration = None
        # Phone numbers and the Exotel call id: kept in memory and stored only
        # in the test database, never logged or written to a file.
        self.parties = {}
        self.tracking = False
        self.tracked_chars = 0
        self.tracked_at = -TRACK_EVERY

    def now(self):
        return time.monotonic() - self.started if self.started else 0.0

    def log(self, msg):
        print(f"[LIVE {self.engine.name}/{self.lang} sid={str(self.sid)[-6:]} +{self.now():6.2f}s] {msg}")

    async def run(self):
        # The call ends when Exotel stops or disconnects, or when the bridge
        # hangs up; a hang-up must not wait for Exotel's side of the close.
        reader = asyncio.create_task(self.read_exotel())
        hung_up = asyncio.create_task(self.hung_up.wait())
        try:
            await asyncio.wait({reader, hung_up}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in (reader, hung_up, *self.tasks):
                task.cancel()
            await asyncio.gather(reader, hung_up, *self.tasks, return_exceptions=True)
            try:
                await asyncio.wait_for(self.engine.close(), 5)
            except Exception:
                pass
            if self.sid:
                await self.finish()

    async def read_exotel(self):
        try:
            while True:
                packet = json.loads(await self.ws.receive_text())
                event = packet.get("event")
                if event == "start" and self.sid is None:
                    self.on_start(packet)
                elif event == "media" and self.sid:
                    await self.on_caller_audio(base64.b64decode(packet["media"]["payload"]))
                elif event == "stop":
                    self.status = "ended_by_caller"
                    self.log("[EXOTEL] Stop received.")
                    return
        except (fastapi.WebSocketDisconnect, RuntimeError):
            self.log("[EXOTEL] Connection closed.")
        except Exception as e:
            self.log(f"[ERROR] Exotel loop: {type(e).__name__}: {e}")

    def on_start(self, packet):
        start = packet.get("start", {})
        self.sid = packet.get("stream_sid") or start.get("stream_sid") or start.get("streamSid")
        self.started = time.monotonic()
        self.started_at = datetime.now(timezone.utc)
        self.exotel_rate = int(start.get("media_format", {}).get("sample_rate") or RATE)
        self.parties = {"caller": start.get("from"), "called": start.get("to"),
                        "call_sid": start.get("call_sid") or packet.get("call_sid")}
        # Field names only, so the start event can be checked without numbers in the logs.
        self.log(f"[EXOTEL] Start; Exotel rate {self.exotel_rate} Hz; start fields {sorted(start)}; "
                 f"caller number {'present' if self.parties['caller'] else 'missing'}")
        if self.exotel_rate != RATE:
            self.log(f"[WARN] Exotel is not at {RATE} Hz; resampling both ways. Add ?sample-rate={RATE} to the Voicebot URL.")
        self.tasks = [asyncio.create_task(coro) for coro in
                      (self.player.run(), self.play_opening(), self.run_engine(), self.run_clock())]
        if SAVE_TO_DB:
            # Registered at once, so a call cut off mid-way still shows.
            self.registration = asyncio.create_task(database.create_call(self.sid))

    async def send_media(self, pcm):
        if self.exotel_rate != RATE:
            pcm, self.outbound_state = audioop.ratecv(pcm, 2, 1, RATE, self.exotel_rate, self.outbound_state)
        # Same packet shape as the scripted /ws pipeline.
        await self.ws.send_text(json.dumps({"event": "media", "streamSid": self.sid,
                                            "media": {"payload": base64.b64encode(pcm).decode("ascii")}}))

    async def clear_playback(self, why):
        dropped = self.player.clear()
        self.bot_voice_until = min(self.bot_voice_until, self.now())
        await self.ws.send_text(json.dumps({"event": "clear", "stream_sid": self.sid}))
        self.log(f"[BARGE-IN] {why}; cleared {dropped:.2f}s of bot audio.")

    async def play_opening(self):
        # The engines do not hear the opening clip, so it is added to the
        # transcript here: the extraction and the portal need the question.
        self.add_transcript("bot", live_prompts.OPENING_TEXT[self.lang])
        self.player.enqueue(self.opening)
        while self.player.busy():
            await asyncio.sleep(0.05)
        self.opening_done_at = self.now()
        self.log("[OPENING] Opening finished; caller audio now goes to the engine.")

    async def on_caller_audio(self, pcm):
        if self.exotel_rate != RATE:
            pcm, self.inbound_state = audioop.ratecv(pcm, 2, 1, self.exotel_rate, RATE, self.inbound_state)
        if self.opening_done_at is None:
            return
        self.metrics["caller_audio_s"] += len(pcm) / BYTES_PER_SECOND
        if self.detector.feed(pcm, self.now()):
            if self.bot_speaking() and not self.ending:
                self.metrics["barge_ins"] += 1
                await self.clear_playback("Caller speech over the bot")
        if self.detector.last_voice_at is not None and self.detector.last_voice_at > self.last_bot_voice_at:
            self.reply_pending = True
        if self.engine_ready:
            try:
                await self.engine.send_audio(pcm)
            except Exception as e:
                self.engine_ready = False
                self.log(f"[ERROR] Sending audio to the engine failed: {type(e).__name__}")

    async def find_facilitator(self):
        """Context from earlier calls from this number (test database only)."""
        number = last_digits(self.parties.get("caller"))
        if not (SAVE_TO_DB and number):
            return None
        try:
            found = await asyncio.wait_for(database.find_facilitator(number), 2.0)
        except Exception as e:
            self.log(f"[ERROR] Facilitator lookup failed: {type(e).__name__}")
            return None
        self.metrics["facilitator_known"] = found is not None
        self.log(f"[CONTEXT] Earlier call from this number: {'yes' if found else 'no'}")
        return found

    async def run_engine(self):
        try:
            # The context is fixed at session start; the opening clip covers the wait.
            self.engine.facilitator = await self.find_facilitator()
            await self.engine.connect()
            async for event in self.engine.events():
                if event["kind"] == "closed":
                    self.log(f"[ENGINE] Closed: {event['reason']}")
                    break
                await self.on_engine_event(event)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            self.log(f"[ERROR] Engine: {type(e).__name__}: {e}")
        self.engine_ready = False
        if not self.ending:
            await self.hang_up("engine_closed")

    async def on_engine_event(self, event):
        kind = event["kind"]
        if kind == "ready":
            self.engine_ready = True
            self.metrics["engine_ready_s"] = round(self.now(), 2)
            self.log("[ENGINE] Session ready.")
        elif kind == "audio":
            if self.closing_started:
                return
            if self.opening_done_at is None:
                self.metrics["dropped_opening_audio_s"] += len(event["pcm"]) / BYTES_PER_SECOND
                return
            pcm = event["pcm"]
            self.player.enqueue(pcm)
            self.metrics["bot_audio_s"] += len(pcm) / BYTES_PER_SECOND
            if dbfs(pcm) <= BOT_VOICE_DBFS:
                return
            now = self.now()
            self.metrics["bot_speech_s"] += len(pcm) / BYTES_PER_SECOND
            if self.metrics["first_reply_s"] is None:
                self.metrics["first_reply_s"] = round(now, 2)
            if self.reply_pending and self.detector.last_voice_at is not None:
                gap = now - self.detector.last_voice_at
                if gap < 0.2:
                    # Speech while the caller is still talking (a backchannel
                    # such as "mm"), not a reply.
                    self.metrics["bot_overlaps"] += 1
                else:
                    self.metrics["reply_gaps_s"].append(round(gap, 2))
                    self.log(f"[LATENCY] Bot reply started {gap:.2f}s after the caller's last speech.")
            self.reply_pending = False
            self.last_bot_voice_at = now
            self.bot_voice_until = now + self.player.queued_seconds()
        elif kind == "interrupted":
            self.metrics["engine_interruptions"] += 1
            if self.bot_speaking():
                await self.clear_playback("Engine stopped its own speech")
        elif kind in ("input_text", "output_text"):
            self.add_transcript("facilitator" if kind == "input_text" else "bot", event["text"])
        elif kind == "tool_call":
            await self.on_tool_call(event)
        elif kind == "usage":
            self.usage = event["usage"]
        elif kind == "error":
            self.log(f"[ENGINE] Error event: {event['message']}")

    def bot_speaking(self):
        return self.now() < self.bot_voice_until + 0.1

    def add_transcript(self, role, text):
        add_delta(self.turns, role, text, round(self.now(), 1))

    def open_goals(self):
        covered = set(self.facts) | ({"urgent"} if self.urgent_notes else set())
        return [goal for goal in live_prompts.GOALS if goal not in covered]

    async def on_tool_call(self, call):
        self.metrics["tool_calls"] += 1
        name, args = call["name"], call["args"]
        if name == "record_fact" and args.get("topic") in live_prompts.GOALS:
            self.facts[args["topic"]] = {"value": str(args.get("value", "")), "quote": str(args.get("quote", "")),
                                         "t": round(self.now(), 1)}
            self.log(f"[TOOL] record_fact {args['topic']} = {args.get('value')!r}; open: {self.open_goals()}")
            result = {"ok": True, "still_open": self.open_goals()}
        elif name == "flag_urgent":
            self.urgent_notes.append(str(args.get("note", "")))
            self.log("[TOOL] flag_urgent")
            result = {"ok": True}
        elif name == "end_call":
            self.log(f"[TOOL] end_call: {args.get('reason')!r}")
            result = {"ok": True}
            if not self.ending:
                self.ending = "end_call"
                self.tasks.append(asyncio.create_task(self.hang_up_after_speech("end_call")))
        else:
            self.log(f"[TOOL] Unknown or malformed call {name!r}")
            result = {"ok": False, "error": "unknown tool or topic"}
        try:
            await self.engine.tool_result(call, result)
        except Exception as e:
            self.log(f"[ERROR] Tool result not sent: {type(e).__name__}")

    async def hang_up_after_speech(self, reason):
        deadline = min(self.now() + END_CALL_DRAIN_TIMEOUT, HARD_STOP_AT + END_GRACE)
        while self.now() < deadline and self.now() - self.bot_voice_until < 1.5:
            await asyncio.sleep(0.1)
        await self.hang_up(reason)

    async def hang_up(self, reason):
        self.ending = self.ending or reason
        self.status = "completed" if reason in ("end_call", "goodbye") else reason
        self.log(f"[END] Hanging up: {reason}")
        try:
            await self.ws.close()
        except Exception:
            pass
        self.hung_up.set()

    async def close_with_goodbye(self):
        """Hard stop without a goodbye from the bot: let it finish its sentence,
        then play the closing in its voice and hang up."""
        deadline = self.now() + HARD_STOP_DRAIN
        while self.now() < deadline and self.now() - self.bot_voice_until < 1.0:
            await asyncio.sleep(0.1)
        self.closing_started = True
        if self.bot_speaking():
            await self.clear_playback("Hard stop")
        self.log("[END] Playing the closing line.")
        self.add_transcript("bot", live_prompts.CLOSING_TEXT[self.lang])
        self.player.enqueue(self.closing)
        while self.player.busy() and self.now() < HARD_STOP_AT + END_GRACE:
            await asyncio.sleep(0.05)
        await self.hang_up("hard_stop")

    def queue_note(self, text):
        self.notes.append(text)
        self.notes_since = self.notes_since or self.now()

    async def run_clock(self):
        reminders = list(REMIND_AT)
        close_sent = final_sent = False
        while True:
            await asyncio.sleep(0.5)
            now = self.now()
            if reminders and now >= reminders[0]:
                reminders.pop(0)
                if self.open_goals():
                    self.queue_note(live_prompts.open_goals_note(self.open_goals()))
            if not close_sent and now >= CLOSE_AT:
                close_sent = True
                self.queue_note(live_prompts.closing_note(self.open_goals()))
            if not final_sent and now >= HARD_STOP_AT - FINAL_NOTE_BEFORE_STOP:
                final_sent = True
                self.queue_note(live_prompts.FINAL_NOTE)
            if now >= HARD_STOP_AT and not self.ending:
                self.ending = "hard_stop"
                self.tasks.append(asyncio.create_task(self.close_with_goodbye()))
                return
            if not self.engine.uses_tools and not self.tracking and not self.ending and self.tracking_due(now):
                self.tasks.append(asyncio.create_task(self.track_goals()))
            caller_spoke = self.detector.last_voice_at is not None or any(t["role"] == "facilitator" for t in self.turns)
            if self.opening_done_at is not None and not caller_spoke and now - self.opening_done_at >= SILENT_CALLER_TIMEOUT:
                await self.hang_up("idle_timeout")
                return
            bot_quiet = now - self.bot_voice_until > 1.0
            if self.notes and self.engine_ready and (bot_quiet or now - self.notes_since >= NOTE_MAX_WAIT):
                text = "\n".join(self.notes)
                self.notes, self.notes_since = [], None
                try:
                    await self.engine.add_note(text)
                    self.metrics["notes_sent"] += 1
                    self.log(f"[NOTE] {text}")
                except Exception as e:
                    self.log(f"[ERROR] Note not sent: {type(e).__name__}")

    def tracking_due(self, now):
        return sum(len(turn["text"]) for turn in self.turns) > self.tracked_chars and now - self.tracked_at >= TRACK_EVERY

    async def track_goals(self):
        """Goals, urgent items and the goodbye, read from the transcript by a
        checker model, for engines that make no tool calls."""
        self.tracking = True
        self.tracked_at = self.now()
        self.tracked_chars = sum(len(turn["text"]) for turn in self.turns)
        try:
            result = await asyncio.to_thread(live_extract.check_goals, [dict(turn) for turn in self.turns], self.lang)
        except Exception as e:
            self.log(f"[ERROR] Goal check failed: {type(e).__name__}: {e}")
            return
        finally:
            self.tracking = False
        self.metrics["goal_checks"] += 1
        for goal in live_prompts.GOALS:
            if result["covered"][goal] and goal not in self.facts:
                value = result["values"].get(goal) if goal != "urgent" else ("flagged" if result["urgent_flag"] else "none")
                self.facts[goal] = {"value": str(value or ""), "quote": "", "t": round(self.now(), 1)}
                self.log(f"[GOALS] {goal} = {value!r}; open: {self.open_goals()}")
        if result["urgent_flag"] and not self.urgent_notes:
            self.urgent_notes.append(result["urgent_note"] or "Urgent item raised in the call.")
            self.log("[GOALS] urgent flagged")
        if result["goodbye_said"] and not self.ending:
            self.log("[GOALS] The bot said goodbye; ending the call after its speech.")
            self.ending = "goodbye"
            self.tasks.append(asyncio.create_task(self.hang_up_after_speech("goodbye")))

    def cost_usd(self):
        if self.engine.name == "gpt":
            seconds = self.usage.get("seconds") or 0
            return round(seconds / 60 * GPT_LIVE_USD_PER_MINUTE, 4)
        return round(self.metrics["caller_audio_s"] / 60 * GEMINI_INPUT_USD_PER_MINUTE
                     + self.metrics["bot_audio_s"] / 60 * GEMINI_OUTPUT_USD_PER_MINUTE, 4)

    async def finish(self):
        duration = round(self.now(), 1)
        ended_at = datetime.now(timezone.utc)
        if self.ending in ("end_call", "goodbye"):
            self.status = "completed"
        self.log(f"[END] Call over after {duration}s ({self.status}); running the extraction.")
        extraction, error = None, None
        extract_started = time.monotonic()
        try:
            extraction = await asyncio.to_thread(live_extract.extract, self.turns, self.lang)
        except Exception as e:
            error = f"{type(e).__name__}: {e}"
            self.log(f"[ERROR] Extraction failed: {error}")
        self.log(f"[END] Extraction took {time.monotonic() - extract_started:.1f}s")
        names = extraction["child_names"] if extraction else []
        turns = live_extract.redact(self.turns, names)
        facts = live_extract.redact(self.facts, names)
        reasons = live_extract.review_reasons(extraction, self.facts, self.urgent_notes) if extraction else ["extraction failed"]
        gaps = self.metrics["reply_gaps_s"]
        bot_text = " ".join(turn["text"] for turn in self.turns if turn["role"] == "bot")
        metrics = {
            **self.metrics,
            "duration_s": duration,
            "caller_audio_s": round(self.metrics["caller_audio_s"], 1),
            "bot_audio_s": round(self.metrics["bot_audio_s"], 1),
            "bot_speech_s": round(self.metrics["bot_speech_s"], 1),
            "dropped_opening_audio_s": round(self.metrics["dropped_opening_audio_s"], 1),
            "reply_gap_median_s": round(statistics.median(gaps), 2) if gaps else None,
            "bot_script_share": live_extract.script_share(bot_text, self.lang),
            "cost_usd_estimate": self.cost_usd(),
        }
        record = {
            "stream_sid": self.sid, "engine": self.engine.name, "model": self.engine.MODEL, "lang": self.lang,
            "status": self.status, "end_reason": self.ending, "started_at": self.started_at.isoformat(),
            "ended_at": ended_at.isoformat(), "metrics": metrics, "usage": self.usage,
            "facts": facts, "urgent_notes": self.urgent_notes, "extraction": extraction,
            "extraction_error": error, "review_reasons": reasons,
            "names_removed": len(names), "transcript": turns,
            "portal": live_extract.portal_rows(
                self.sid, self.status, self.started_at.isoformat(), ended_at.isoformat(),
                turns, extraction, self.urgent_notes, reasons),
        }
        text = json.dumps(record, ensure_ascii=False)
        parts = [text[i:i + LOG_PART_CHARS] for i in range(0, len(text), LOG_PART_CHARS)]
        for index, part in enumerate(parts, 1):
            print(f"[LIVE-RECORD {self.sid} {index}/{len(parts)}] {part}")
        self.log(f"[END] Record logged in {len(parts)} parts; review reasons: {reasons}")
        if SAVE_TO_DB:
            try:
                await self.save_to_database(record["portal"])
                self.log("[DATABASE] Call, feedback and turns saved.")
            except Exception as e:
                self.log(f"[ERROR] Database save failed: {type(e).__name__}: {e}")

    async def save_to_database(self, portal):
        if self.registration is not None:
            await self.registration
        else:
            await database.create_call(self.sid)
        calls = portal["calls"]
        await database.finish_call(self.sid, calls["status"])
        if any(self.parties.values()):
            await database.save_call_parties(self.sid, self.parties["caller"], self.parties["called"], self.parties["call_sid"])
        await database.add_staff_note(self.sid, calls["staff_note"], urgent=calls["urgent"],
                                      needs_review=calls["needs_review"])
        if portal["feedback"]:
            values = {k: v for k, v in portal["feedback"].items() if k != "stream_sid" and v is not None}
            await database.save_teacher_data(self.sid, values)
        await database.save_call_turns(self.sid, portal["call_turns"])


@router.websocket("/ws-live/{engine}/{lang}")
async def live_call(websocket: fastapi.WebSocket, engine: str, lang: str):
    if (engine, lang) not in OPENING_PCM:
        await websocket.close(code=1008)
        return
    await websocket.accept()
    await LiveCall(websocket, engine, lang).run()
