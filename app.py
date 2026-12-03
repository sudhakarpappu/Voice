import asyncio
import json
import base64
import os
from contextlib import asynccontextmanager
from pathlib import Path
from time import monotonic

WORKER_STARTED = monotonic()

import fastapi
import uvicorn

import ai_engine
import audio_utils
import database


@asynccontextmanager
async def lifespan(app: fastapi.FastAPI):
    warm_task = asyncio.create_task(warm_scripted_cache())
    try:
        yield
    finally:
        warm_task.cancel()
        await asyncio.gather(warm_task, return_exceptions=True)


app = fastapi.FastAPI(lifespan=lifespan)

# Each entry holds everything that's language-specific: the survey questions
# (natural spoken register, not formal/literary), the filler acknowledgement,
# the closing line, and the Sarvam BCP-47 code used for both STT and TTS.
LANGUAGES = {
    # NEEDS REVIEW: Kannada script, read-back, fallback and thank-you lines.
    "kn": {
        "sarvam_code": "kn-IN",
        "filler_text": "ಧನ್ಯವಾದ...",
        "patience_text": "ಒಂದು ಕ್ಷಣ ಇರಿ...",
        "closing_text": "ಮಾತಾಡಿದ್ದಕ್ಕೆ ತುಂಬಾ ಧನ್ಯವಾದ. ನಮಸ್ಕಾರ!",
        "readback": "ಈ ವಾರ {classes} ಕ್ಲಾಸ್, ಒಂದಕ್ಕೆ ಸುಮಾರು {minutes_per_class} ನಿಮಿಷ, ಸುಮಾರು {children_per_class} ಮಕ್ಕಳು",
        "confirm": "ಸರಿನಾ?",
        "no_highlight": "ವಿಶೇಷವಾಗಿ ಏನೂ ಆಗಿಲ್ಲ",
        "unknown": "ಗೊತ್ತಿಲ್ಲ",
        "which_number": "ಯಾವ ನಂಬರ್ ಸರಿಯಿಲ್ಲ?",
        "corrections": {
            "classes": "ಎಷ್ಟು ಕ್ಲಾಸ್ ತಗೊಂಡ್ರಿ?",
            "minutes_per_class": "ಒಂದು ಕ್ಲಾಸ್ ಸುಮಾರು ಎಷ್ಟು ನಿಮಿಷ ಇತ್ತು?",
            "children_per_class": "ಒಂದು ಕ್ಲಾಸ್‌ಗೆ ಸುಮಾರು ಎಷ್ಟು ಮಕ್ಕಳು ಬಂದ್ರು?",
        },
        "off_topic": "ಧನ್ಯವಾದ, ಅರ್ಥ ಆಯ್ತು.",
        "urgent": "ನಮ್ಮ ಟೀಮ್‌ನಿಂದ ಯಾರಾದ್ರೂ ನಿಮಗೆ ಕಾಲ್ ಮಾಡ್ತಾರೆ.",
        "questions": [
            {"field": "classes", "text": "ನಮಸ್ಕಾರ! ಈ ವಾರ ಎಷ್ಟು ಕ್ಲಾಸ್ ತಗೊಂಡ್ರಿ? ಒಂದು ಕ್ಲಾಸ್ ಸುಮಾರು ಎಷ್ಟು ಹೊತ್ತು ಇತ್ತು?"},
            {"field": "children", "text": "ಒಂದು ಕ್ಲಾಸ್‌ಗೆ ಸುಮಾರು ಎಷ್ಟು ಮಕ್ಕಳು ಬಂದ್ರು?"},
            {"field": "taught", "text": "ಈ ವಾರ ಮಕ್ಕಳಿಗೆ ಏನು ಕಲಿಸಿದ್ರಿ?"},
            {"field": "highlight", "text": "ಈ ವಾರ ಮಕ್ಕಳ ಜೊತೆ ಏನಾದ್ರೂ ಒಳ್ಳೇದು ಅಥವಾ ಇಂಟ್ರೆಸ್ಟಿಂಗ್ ಆಗಿದ್ದು ನಡೀತಾ?"},
        ],
    },
    "ta": {
        "sarvam_code": "ta-IN",
        "filler_text": "நன்றி...",
        "patience_text": "ஒரு செகண்ட் இருங்க...",
        "closing_text": "பேசினதுக்கு ரொம்ப நன்றி. வணக்கம்!",
        "readback": "இந்த வாரம் {classes} கிளாஸ், ஒரு கிளாஸுக்கு கிட்டத்தட்ட {minutes_per_class} நிமிஷம், {children_per_class} குழந்தைங்க",
        "confirm": "சரியா?",
        "no_highlight": "ஸ்பெஷலா எதுவும் நடக்கல",
        "unknown": "தெரியல",
        "which_number": "எந்த நம்பர் சரியில்ல?",
        "corrections": {
            "classes": "எத்தனை கிளாஸ் எடுத்தீங்க?",
            "minutes_per_class": "ஒரு கிளாஸ் கிட்டத்தட்ட எத்தனை நிமிஷம்?",
            "children_per_class": "ஒரு கிளாஸுக்கு கிட்டத்தட்ட எத்தனை குழந்தைங்க வந்தாங்க?",
        },
        "off_topic": "நன்றிங்க, புரியுது.",
        "urgent": "நம்ம டீம்ல இருந்து உங்களுக்கு போன் பண்ணுவாங்க.",
        "questions": [
            {"field": "classes", "text": "வணக்கம்! இந்த வாரம் எத்தனை கிளாஸ் எடுத்தீங்க? ஒரு கிளாஸ் கிட்டத்தட்ட எவ்வளவு நேரம்?"},
            {"field": "children", "text": "ஒரு கிளாஸுக்கு கிட்டத்தட்ட எத்தனை குழந்தைங்க வந்தாங்க?"},
            {"field": "taught", "text": "இந்த வாரம் குழந்தைங்களுக்கு என்ன சொல்லிக் கொடுத்தீங்க?"},
            {"field": "highlight", "text": "இந்த வாரம் குழந்தைங்களோட ஏதாவது நல்லா அல்லது சுவாரஸ்யமா நடந்துச்சா?"},
        ],
    },
}

# Switch the survey language here (or set SURVEY_LANGUAGE in the environment) --
# defaults to Tamil for now.
ACTIVE_LANGUAGE = os.getenv("SURVEY_LANGUAGE", "ta")
_lang = LANGUAGES[ACTIVE_LANGUAGE]
QUESTIONS = _lang["questions"]
FILLER_TEXT = _lang["filler_text"]
PATIENCE_TEXT = _lang["patience_text"]
CLOSING_TEXT = _lang["closing_text"]
SARVAM_LANG_CODE = _lang["sarvam_code"]

# The first question is bundled as 8 kHz, signed 16-bit mono PCM so that
# neither Sarvam nor the database is needed to send the greeting. Regenerate
# both assets if the spoken opening question changes.
OPENING_PCM = (Path(__file__).parent / "assets" / f"opening-{ACTIVE_LANGUAGE}.pcm").read_bytes()

# If the follow-up judge hasn't answered after this long, speak a short "hold
# on" line: honest UX for the caller, and it keeps outbound audio flowing --
# Exotel fails voicebot sessions that go ~10s with no server response, which
# matches where live calls kept dying.
PATIENCE_AFTER_SECONDS = 4.0

MAX_FOLLOWUPS = 1

# Idle thresholds for call_timeout_monitor: keep the aggressive cutoff only while
# the caller has never spoken (a truly abandoned call); once they've engaged,
# turns legitimately involve STT + LLM + TTS round trips plus thinking time for
# unscripted follow-up questions, so give them more room.
IDLE_TIMEOUT_NEVER_SPOKE = 14.0
IDLE_TIMEOUT_ENGAGED = 30.0

# 8 kHz, 16-bit mono -- one second of caller audio is 16000 bytes.
PCM_BYTES_PER_SECOND = 16000

# Track metrics cleanly per workspace connection thread
session_states = {}

# Synthesized PCM for fixed scripted lines (questions, filler, closing), keyed by
# text. Follow-up questions are dynamic and never cached. A failed synthesis is
# not cached so it can be retried.
_scripted_pcm_cache = {}

async def get_scripted_pcm(text):
    pcm = _scripted_pcm_cache.get(text)
    if pcm is None:
        pcm = await asyncio.to_thread(ai_engine.text_to_speech, text, SARVAM_LANG_CODE)
        if pcm is not None:
            _scripted_pcm_cache[text] = pcm
    return pcm

async def get_filler_pcm():
    return await get_scripted_pcm(FILLER_TEXT)

async def warm_scripted_cache():
    """Pre-synthesize frequently used fixed lines after startup."""
    for text in [FILLER_TEXT, PATIENCE_TEXT, *(q["text"] for q in QUESTIONS[1:]), CLOSING_TEXT]:
        await get_scripted_pcm(text)

def log_call(stream_sid, msg):
    """Call-scoped log line with a per-call sequence number and state context, so
    the true event order can be reconstructed even when the log transport
    (Vercel) delivers concurrent asyncio output out of order."""
    state = session_states.get(stream_sid)
    if state is None:
        print(f"[??? sid={str(stream_sid)[-6:]}] {msg}")
        return
    state["seq"] += 1
    elapsed = asyncio.get_event_loop().time() - state["call_start_time"]
    q = state["current_q_index"]
    field = QUESTIONS[q]["field"] if q < len(QUESTIONS) else "readback"
    print(f"[SEQ {state['seq']:03d} +{elapsed:6.2f}s sid={str(stream_sid)[-6:]} q={q}:{field} fu={state['followup_count']}] {msg}")

async def stream_pcm_to_phone(websocket, stream_sid, raw_pcm_bytes, *, opening=False):
    if not raw_pcm_bytes or not stream_sid:
        return

    chunk_size = 320
    for i in range(0, len(raw_pcm_bytes), chunk_size):
        chunk = raw_pcm_bytes[i:i + chunk_size]
        if len(chunk) < chunk_size:
            chunk = chunk + b'\x00' * (chunk_size - len(chunk))

        base64_payload = base64.b64encode(chunk).decode('utf-8')
        media_packet = {
            "event": "media",
            "streamSid": stream_sid,
            "media": {"payload": base64_payload}
        }
        try:
            await websocket.send_text(json.dumps(media_packet))
            if opening and i == 0:
                log_call(stream_sid, "[OPENING] First greeting media frame sent")
            await asyncio.sleep(0.02)
        except Exception:
            break

async def speak_to_phone(websocket, stream_sid, text_prompt, scripted=False):
    t0 = asyncio.get_event_loop().time()
    if scripted:
        raw_pcm_bytes = await get_scripted_pcm(text_prompt)
    else:
        raw_pcm_bytes = await asyncio.to_thread(ai_engine.text_to_speech, text_prompt, SARVAM_LANG_CODE)
    synth_elapsed = asyncio.get_event_loop().time() - t0
    audio_seconds = len(raw_pcm_bytes) / PCM_BYTES_PER_SECOND if raw_pcm_bytes else 0
    log_call(stream_sid, f"[BOT TTS] Outbound Speech (synth {synth_elapsed:.2f}s, audio {audio_seconds:.1f}s)")
    await stream_pcm_to_phone(websocket, stream_sid, raw_pcm_bytes)

def open_listening_window(stream_sid, state):
    """Ends a bot speaking/thinking turn and starts listening fresh. The main
    receive loop discards frames in real time while the bot holds the floor
    (is_processing_api True), so by the time this runs, all talk-over/echo from
    the bot's turn is already gone -- this just reports it and resets state."""
    if state["discarded_bytes"]:
        floor_seconds = asyncio.get_event_loop().time() - state["floor_held_since"]
        log_call(stream_sid, f"[SYSTEM] Discarded {state['discarded_bytes'] / PCM_BYTES_PER_SECOND:.2f}s of caller audio captured during the bot's turn (floor held {floor_seconds:.2f}s).")
        state["discarded_bytes"] = 0
    state["audio_buffer"].clear()
    state["is_processing_api"] = False
    state["user_started_speaking"] = False
    state["last_activity_time"] = asyncio.get_event_loop().time()

async def ask(websocket, stream_sid, state, text, scripted=False):
    await speak_to_phone(websocket, stream_sid, text, scripted=scripted)
    open_listening_window(stream_sid, state)


def readback_values(state):
    return {field: state["answers"].get(field) for field in ai_engine.NUMBER_FIELDS}


async def ask_readback(websocket, stream_sid, state):
    values = {
        field: value if value is not None else _lang["unknown"]
        for field, value in readback_values(state).items()
    }
    numbers = _lang["readback"].format(**values)
    details = state["readback_details"]
    await ask(websocket, stream_sid, state, " ".join(filter(None, (f"{numbers}.", details, _lang["confirm"]))))


async def advance_to_next_topic(websocket, stream_sid, state):
    state["current_q_index"] += 1
    state["followup_count"] = 0
    state["topic_transcripts"].clear()
    if state["current_q_index"] < len(QUESTIONS):
        await ask(websocket, stream_sid, state, QUESTIONS[state["current_q_index"]]["text"], scripted=True)
    else:
        answers = state["answers"]
        taught = answers.get("taught")
        highlight = answers.get("highlight")
        no_highlight = state["highlight_answered"] and not highlight
        details = ""
        if taught or highlight:
            details = await wait_for_judge(
                websocket, stream_sid, ai_engine.summarize_details, taught, highlight, SARVAM_LANG_CODE,
            )
        if no_highlight:
            details = ", ".join(filter(None, (details, _lang["no_highlight"])))
        state["readback_details"] = f"{details}." if details else ""
        await ask_readback(websocket, stream_sid, state)


async def save_answers(stream_sid, state, extracted):
    if not extracted:
        return
    answers = state["answers"] | extracted
    db_fields = {"children_per_class": "students_count", "highlight": "impact_story"}
    payload = {db_fields.get(field, field): value for field, value in extracted.items()}
    if "classes" in answers and "minutes_per_class" in answers:
        payload["hours_taught"] = answers["classes"] * answers["minutes_per_class"] / 60
    await database.save_teacher_data(stream_sid, payload)
    state["answers"] = answers


async def wait_for_judge(websocket, stream_sid, judge, *args):
    task = asyncio.create_task(asyncio.to_thread(judge, *args))
    try:
        done, _ = await asyncio.wait({task}, timeout=PATIENCE_AFTER_SECONDS)
        if not done:
            await stream_pcm_to_phone(websocket, stream_sid, await get_scripted_pcm(PATIENCE_TEXT))
        return await task
    finally:
        if not task.done():
            task.cancel()


async def close_completed_call(websocket, stream_sid, state):
    await speak_to_phone(websocket, stream_sid, CLOSING_TEXT, scripted=True)
    state["call_status"] = "completed"
    await asyncio.sleep(2.0)
    await websocket.close()


async def process_readback(websocket, stream_sid, state, transcript):
    correction = state["correction_field"]
    result = await wait_for_judge(
        websocket, stream_sid, ai_engine.judge_readback, transcript, readback_values(state), correction,
    )
    if result["urgent"]:
        await record_urgent(websocket, stream_sid, result["staff_note"])
    elif result["confirmed"] and not state["correcting"]:
        await close_completed_call(websocket, stream_sid, state)
        return
    elif result["other_wrong"] and not result["field"]:
        # The caller disputes the spoken summary, not a number. Asking for a
        # number cannot fix that, so leave a note for staff and end politely.
        await database.add_staff_note(stream_sid, "Caller said the spoken summary was not right.", urgent=False)
        await close_completed_call(websocket, stream_sid, state)
        return
    elif result["field"] and result["value"] is not None:
        await save_answers(stream_sid, state, {result["field"]: result["value"]})
    elif result["field"] and not correction:
        state["correcting"] = True
        state["correction_field"] = result["field"]
        await ask(websocket, stream_sid, state, _lang["corrections"][result["field"]], scripted=True)
        return
    elif not state["correcting"]:
        state["correcting"] = True
        await ask(websocket, stream_sid, state, _lang["which_number"], scripted=True)
        return
    else:
        # Asked once already and still no number: do not loop on the read-back.
        await database.add_staff_note(stream_sid, "Caller did not confirm the read-back and named no number.", urgent=False)
        await close_completed_call(websocket, stream_sid, state)
        return

    state["correcting"] = False
    state["correction_field"] = None
    await ask_readback(websocket, stream_sid, state)


async def record_urgent(websocket, stream_sid, staff_note):
    await database.add_staff_note(stream_sid, staff_note or "Caller reported a safety concern.", urgent=True)
    await speak_to_phone(websocket, stream_sid, _lang["urgent"], scripted=True)


async def call_timeout_monitor(websocket, stream_sid):
    """Ensures lines hang up automatically if a caller drops or stays silent for too long"""
    ticks = 0
    while stream_sid in session_states:
        await asyncio.sleep(1.0)
        state = session_states.get(stream_sid)
        if not state:
            break

        current_time = asyncio.get_event_loop().time()
        # Heartbeat: the invocation dying from outside (observed on live calls)
        # discards in-flight logs, so a periodic flushed line brackets the exact
        # moment output stops.
        ticks += 1
        if ticks % 5 == 0:
            log_call(stream_sid, f"[HEARTBEAT] processing={state['is_processing_api']} speaking={state['user_started_speaking']} idle={current_time - state['last_activity_time']:.1f}s")
        # If active speech hasn't begun and the line sits dead past the threshold.
        # A caller who has never spoken gets the aggressive cutoff (abandoned
        # call); an engaged caller gets more room -- see the constants above.
        threshold = IDLE_TIMEOUT_ENGAGED if state["has_ever_spoken"] else IDLE_TIMEOUT_NEVER_SPOKE
        idle_seconds = current_time - state["last_activity_time"]
        if not state["user_started_speaking"] and idle_seconds >= threshold:
            log_call(stream_sid, f"[MONEY SAVER] Session went idle (idle {idle_seconds:.1f}s >= {threshold:.0f}s, has_ever_spoken={state['has_ever_spoken']}). Terminating connection leg.")
            state["call_status"] = "idle_timeout"
            try:
                await websocket.close()
            except Exception:
                pass
            break

async def speak_opening(websocket, stream_sid, state):
    """Speaks the greeting as a task so the main loop can start reading (and
    discarding) frames immediately."""
    try:
        await stream_pcm_to_phone(websocket, stream_sid, OPENING_PCM, opening=True)
        open_listening_window(stream_sid, state)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        log_call(stream_sid, f"[SYSTEM ERROR] Opening speech failed: {e!r} -- opening listening window anyway.")
        open_listening_window(stream_sid, state)

async def register_call(stream_sid):
    started = asyncio.get_running_loop().time()
    try:
        await database.create_call(stream_sid)
    except Exception as e:
        log_call(stream_sid, f"[DATABASE] Call registration failed: {type(e).__name__}")
        return False
    elapsed = asyncio.get_running_loop().time() - started
    log_call(stream_sid, f"[DATABASE] Call registered in {elapsed:.2f}s")
    return True


async def process_turn(websocket, stream_sid, state, audio_snapshot):
    """Handle a turn while the socket loop continues reading Exotel frames."""
    try:
        transcript = (await asyncio.to_thread(
            ai_engine.speech_to_text, audio_snapshot, SARVAM_LANG_CODE,
        )).strip()
        if not transcript or (len(transcript) == 1 and not transcript.isdecimal()):
            open_listening_window(stream_sid, state)
            return

        # Registration may still be running when the caller gives an answer.
        # Shield it so disconnect cleanup can finish the same database record.
        if not await asyncio.shield(state["registration_task"]):
            raise RuntimeError("Call registration failed")

        index = state["current_q_index"]
        if index == len(QUESTIONS):
            await process_readback(websocket, stream_sid, state, transcript)
            return

        await stream_pcm_to_phone(websocket, stream_sid, await get_filler_pcm())
        question = QUESTIONS[index]
        # Keep raw speech in the session only. Persist extracted values and
        # name-free staff summaries instead of copying caller text to storage.
        state["topic_transcripts"].append(transcript)
        judgment = await wait_for_judge(
            websocket, stream_sid, ai_engine.judge_answer, question["field"],
            " ".join(state["topic_transcripts"]), state["followup_count"], SARVAM_LANG_CODE,
        )
        if judgment:
            action = judgment["action"]
            if action == "accept" and question["field"] == "highlight":
                state["highlight_answered"] = True
            if action in ("accept", "clarify", "skip"):
                await save_answers(stream_sid, state, judgment["extracted"])
            if action == "urgent":
                await record_urgent(websocket, stream_sid, judgment["staff_note"])
            elif action == "off_topic":
                await database.add_staff_note(
                    stream_sid, judgment["staff_note"] or "Caller raised a topic outside the survey.", urgent=False,
                )
                await speak_to_phone(websocket, stream_sid, _lang["off_topic"], scripted=True)
                # Return to the current question without adding unrelated speech
                # to the transcript used to extract the weekly answer.
                state["topic_transcripts"].pop()
                await ask(websocket, stream_sid, state, state["topic_question"], scripted=state["followup_count"] == 0)
                return
            elif action == "clarify" and state["followup_count"] < MAX_FOLLOWUPS and judgment["say"]:
                state["followup_count"] += 1
                state["topic_question"] = judgment["say"]
                await ask(websocket, stream_sid, state, judgment["say"])
                return

        if index + 1 < len(QUESTIONS):
            state["topic_question"] = QUESTIONS[index + 1]["text"]
        await advance_to_next_topic(websocket, stream_sid, state)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        log_call(stream_sid, f"[SYSTEM ERROR] Turn processing failed: {type(e).__name__}")
        open_listening_window(stream_sid, state)


@app.websocket("/ws")
async def exotel_voice_handler(websocket: fastapi.WebSocket):
    await websocket.accept()
    accepted_at = asyncio.get_running_loop().time()
    print(f"[OPENING] WebSocket accepted; worker age {monotonic() - WORKER_STARTED:.3f}s")
    stream_sid = None
    call_status = "disconnected"  # default if the loop exits without an explicit outcome
    registration_task = None

    try:
        while True:
            message = await websocket.receive_text()
            packet = json.loads(message)
            event_type = packet.get("event")

            if event_type == "start" and stream_sid is None:
                start_received = asyncio.get_running_loop().time()
                stream_sid = packet.get("stream_sid") or packet.get("start", {}).get("streamSid")
                print(f"[OPENING] Start received {start_received - accepted_at:.3f}s after acceptance")

                # Initialize state metrics for this specific tracking window.
                # is_processing_api starts True: the bot holds the floor until
                # the opening question has been spoken.
                session_states[stream_sid] = {
                    "current_q_index": 0,
                    "audio_buffer": bytearray(),
                    "user_started_speaking": False,
                    "has_ever_spoken": False,
                    "is_processing_api": True,
                    "last_activity_time": asyncio.get_event_loop().time(),
                    "monitor_task": asyncio.create_task(call_timeout_monitor(websocket, stream_sid)),
                    "followup_count": 0,
                    "topic_transcripts": [],
                    "topic_question": QUESTIONS[0]["text"],
                    "answers": {},
                    "highlight_answered": False,
                    "readback_details": "",
                    "correcting": False,
                    "correction_field": None,
                    "seq": 0,
                    "call_start_time": start_received,
                    # When the bot last took the floor -- start of call, or the
                    # phrase break that began a processing turn.
                    "floor_held_since": asyncio.get_event_loop().time(),
                    # Bytes of caller audio dropped while the bot held the floor.
                    "discarded_bytes": 0,
                    "turn_task": None,
                }
                state = session_states[stream_sid]

                # Schedule audio first. The receive loop must remain free to
                # discard talk-over while registration runs independently.
                state["turn_task"] = asyncio.create_task(speak_opening(websocket, stream_sid, state))
                registration_task = asyncio.create_task(register_call(stream_sid))
                state["registration_task"] = registration_task

            elif event_type == "media" and stream_sid in session_states:
                state = session_states[stream_sid]
                frame = base64.b64decode(packet["media"]["payload"])

                if state["is_processing_api"]:
                    # Bot holds the floor (thinking or speaking): discard the
                    # frame in real time. It's talk-over or echo, and reading it
                    # promptly keeps Exotel's leg alive.
                    state["discarded_bytes"] += len(frame)
                    continue

                state["audio_buffer"].extend(frame)

                # Run VAD checking steps logic parameters
                was_speaking = state["user_started_speaking"]
                state["user_started_speaking"], finished = audio_utils.analyze_vad(
                    state["audio_buffer"], state["user_started_speaking"]
                )
                if state["user_started_speaking"] and not was_speaking:
                    state["has_ever_spoken"] = True
                    listen_seconds = asyncio.get_event_loop().time() - state["last_activity_time"]
                    log_call(stream_sid, f"[VAD] Caller speech detected (buffer {len(state['audio_buffer']) / PCM_BYTES_PER_SECOND:.2f}s, {listen_seconds:.2f}s after listening began)")

                if finished:
                    state["is_processing_api"] = True
                    state["floor_held_since"] = asyncio.get_event_loop().time()
                    # buffered vs listened is the stale-audio canary: with frames
                    # now discarded in real time while the bot holds the floor,
                    # these two should always roughly match.
                    buffered_seconds = len(state["audio_buffer"]) / PCM_BYTES_PER_SECOND
                    listened_seconds = asyncio.get_event_loop().time() - state["last_activity_time"]
                    log_call(stream_sid, f"[SYSTEM] Phrase break boundary reached. Processing Question index: {state['current_q_index']} (buffered {buffered_seconds:.2f}s of audio, listening for {listened_seconds:.2f}s{', STALE AUDIO SUSPECTED' if buffered_seconds > listened_seconds + 1.0 else ''})")

                    audio_snapshot = bytes(state["audio_buffer"])
                    state["audio_buffer"].clear()
                    # Process the turn concurrently; this loop keeps reading.
                    state["turn_task"] = asyncio.create_task(
                        process_turn(websocket, stream_sid, state, audio_snapshot)
                    )

            elif event_type == "stop":
                log_call(stream_sid, "[SYSTEM] Call hung up by user.")
                call_status = "ended_by_caller"
                break

    except (fastapi.WebSocketDisconnect, RuntimeError):
        print("\n[SYSTEM] Connection closed by remote host.")
    except Exception as e:
        print(f"[SYSTEM ERROR] Server pipeline encountered exception: {e}")
    finally:
        # Clear out thread allocations memory tracking loops cleanly
        if stream_sid in session_states:
            state = session_states[stream_sid]
            call_status = state.get("call_status", call_status)
            if not state["monitor_task"].done():
                state["monitor_task"].cancel()
            turn_task = state.get("turn_task")
            if turn_task and not turn_task.done():
                turn_task.cancel()
            try:
                if await registration_task:
                    await database.finish_call(stream_sid, call_status)
            finally:
                del session_states[stream_sid]

if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=5001)
