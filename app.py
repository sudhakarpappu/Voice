import asyncio
import json
import base64
import os
from contextlib import asynccontextmanager

import fastapi
import uvicorn

import ai_engine
import audio_utils
import database


@asynccontextmanager
async def lifespan(app: fastapi.FastAPI):
    await database.init_db()
    # Warm scripted TTS in the background at instance boot (not per call): the
    # opening question is spoken before any per-call warm task could finish, so
    # this is what makes a cold instance's first opening instant.
    asyncio.create_task(warm_scripted_cache())
    yield

app = fastapi.FastAPI(lifespan=lifespan)

# Each entry holds everything that's language-specific: the survey questions
# (natural spoken register, not formal/literary), the filler acknowledgement,
# the closing line, and the Sarvam BCP-47 code used for both STT and TTS.
LANGUAGES = {
    "kn": {
        "sarvam_code": "kn-IN",
        "filler_text": "ಸರಿ...",
        "patience_text": "ಒಂದು ನಿಮಿಷ ಇರಿ...",
        "closing_text": "ನಿಮ್ಮ ಎಲ್ಲಾ ಉತ್ತರಗಳು ಸೇವ್ ಆಗಿವೆ. ತುಂಬಾ ಧನ್ಯವಾದಗಳು, ನಮಸ್ಕಾರ!",
        "questions": [
            {"field": "name", "text": "ನಮಸ್ಕಾರ! ನಿಮ್ಮ ಹೆಸರು ಏನು?"},
            {"field": "hours", "text": "ಸೂಪರ್! ಈ ವಾರ ನೀವು ಎಷ್ಟು ಗಂಟೆ ಕ್ಲಾಸ್ ತಗೊಂಡ್ರಿ?"},
            {"field": "students", "text": "ಚೆನ್ನಾಗಿದೆ! ನಿಮ್ಮ ಹತ್ರ ಒಟ್ಟು ಎಷ್ಟು ವಿದ್ಯಾರ್ಥಿಗಳು ಓದ್ತಿದಾರೆ?"},
            {"field": "story", "text": "ಧನ್ಯವಾದ. ನಿಮ್ಮ ವಿದ್ಯಾರ್ಥಿಗಳ ಜೀವನದಲ್ಲಿ ನಡೆದ ಒಂದು ಒಳ್ಳೆ ಘಟನೆನ ಸಂಕ್ಷಿಪ್ತವಾಗಿ ಹೇಳ್ತೀರಾ?"},
        ],
    },
    "ta": {
        "sarvam_code": "ta-IN",
        "filler_text": "சரி...",
        "patience_text": "ஒரு நிமிஷம் இருங்க...",
        "closing_text": "உங்க எல்லா பதில்களும் சேவ் ஆகிடுச்சு. ரொம்ப நன்றி, வணக்கம்!",
        "questions": [
            {"field": "name", "text": "வணக்கம்! உங்க பேரு என்ன?"},
            {"field": "hours", "text": "சூப்பர்! இந்த வாரம் நீங்க எத்தனை மணி நேரம் கிளாஸ் எடுத்தீங்க?"},
            {"field": "students", "text": "நல்லது! உங்க கிட்ட மொத்தம் எத்தனை மாணவங்க படிக்குறாங்க?"},
            {"field": "story", "text": "நன்றி. உங்க மாணவங்களோட வாழ்க்கையில நடந்த ஒரு நல்ல சம்பவத்த சுருக்கமா சொல்றீங்களா?"},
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

# If the follow-up judge hasn't answered after this long, speak a short "hold
# on" line: honest UX for the caller, and it keeps outbound audio flowing --
# Exotel fails voicebot sessions that go ~10s with no server response, which
# matches where live calls kept dying.
PATIENCE_AFTER_SECONDS = 4.0

FOLLOWUP_ELIGIBLE_FIELDS = {"hours", "students", "story"}
MAX_FOLLOWUPS = 2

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
    """Pre-synthesizes every fixed line so turns don't pay a TTS round trip."""
    for text in [FILLER_TEXT, PATIENCE_TEXT, *(q["text"] for q in QUESTIONS), CLOSING_TEXT]:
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
    field = QUESTIONS[q]["field"] if q < len(QUESTIONS) else "done"
    print(f"[SEQ {state['seq']:03d} +{elapsed:6.2f}s sid={str(stream_sid)[-6:]} q={q}:{field} fu={state['followup_count']}] {msg}")

async def transcribe_and_save(stream_sid, turn_index, field, question_text, audio_bytes):
    """Runs STT, turn logging, and extraction fully off the critical path -- nothing
    about the next spoken question depends on the caller's answer text."""
    t0 = asyncio.get_event_loop().time()
    transcribed_text = await asyncio.to_thread(ai_engine.speech_to_text, audio_bytes, SARVAM_LANG_CODE)
    stt_elapsed = asyncio.get_event_loop().time() - t0
    if len(transcribed_text.strip()) <= 1:
        log_call(stream_sid, f"[SYSTEM] Turn '{field}' produced no usable transcript (stt {stt_elapsed:.2f}s) -- leaving it unsaved.")
        return

    log_call(stream_sid, f"[RAW TRANSCRIPTION] (bg field={field}, stt {stt_elapsed:.2f}s): {transcribed_text}")
    await database.add_call_turn(stream_sid, turn_index, field, question_text, transcribed_text)
    await extract_and_save(stream_sid, field, transcribed_text)

async def extract_and_save(stream_sid, field, transcribed_text):
    """Runs LLM extraction + DB write off the conversation's critical path"""
    extracted_data = await asyncio.to_thread(ai_engine.normalize_and_extract_data, field, transcribed_text)

    db_payload = {}
    if field == "name" and isinstance(extracted_data, dict):
        db_payload = {"name_tamil": extracted_data.get("tamil"), "name_english": extracted_data.get("english")}
        log_call(stream_sid, f" -> Mapped Name: {extracted_data.get('english')} ({extracted_data.get('tamil')})")
    elif field == "hours" and isinstance(extracted_data, dict):
        db_payload = {"hours_taught": extracted_data.get("hours")}
        log_call(stream_sid, f" -> Mapped Weekly Hours: {extracted_data.get('hours')}")
    elif field == "students" and isinstance(extracted_data, dict):
        db_payload = {"students_count": extracted_data.get("students")}
        log_call(stream_sid, f" -> Mapped Students Count: {extracted_data.get('students')}")
    elif field == "story" and extracted_data is not None:
        db_payload = {"impact_story": extracted_data}
        log_call(stream_sid, f" -> Mapped English Impact Narrative Translation.")

    if not db_payload:
        # Extraction failed even after ai_engine's retry; the raw transcript is
        # still preserved in call_turns, but the structured field is lost.
        log_call(stream_sid, f"[DATA LOSS] Structured extraction for field '{field}' failed -- transcript kept in call_turns only: {transcribed_text}")

    await database.save_teacher_data(stream_sid, db_payload)

async def stream_pcm_to_phone(websocket, stream_sid, raw_pcm_bytes):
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
    log_call(stream_sid, f"[BOT TTS] Outbound Speech (synth {synth_elapsed:.2f}s, audio {audio_seconds:.1f}s): {text_prompt}")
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

async def advance_to_next_topic(websocket, stream_sid, state, play_filler=True):
    """Moves past the current topic: resets per-topic follow-up state, then speaks
    the next question or, if this was the last topic, the closing message and waits
    for pending background tasks. Returns True when the call is complete, False when
    it should keep listening. Assumes the caller already queued any DB/extraction
    work for the topic just finished."""
    state["current_q_index"] += 1
    state["followup_count"] = 0
    state["topic_transcripts"] = []
    log_call(stream_sid, "[SYSTEM] Topic resolved -- advancing.")

    if play_filler:
        await stream_pcm_to_phone(websocket, stream_sid, await get_filler_pcm())

    if state["current_q_index"] < len(QUESTIONS):
        next_text = QUESTIONS[state["current_q_index"]]["text"]
        state["last_spoken_text"] = next_text
        await speak_to_phone(websocket, stream_sid, next_text, scripted=True)
        open_listening_window(stream_sid, state)
        return False

    await speak_to_phone(websocket, stream_sid, CLOSING_TEXT, scripted=True)
    await asyncio.sleep(2.0)
    await asyncio.gather(*state["pending_bg_tasks"], return_exceptions=True)
    return True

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
        await speak_to_phone(websocket, stream_sid, QUESTIONS[0]["text"], scripted=True)
        open_listening_window(stream_sid, state)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        log_call(stream_sid, f"[SYSTEM ERROR] Opening speech failed: {e!r} -- opening listening window anyway.")
        open_listening_window(stream_sid, state)

async def process_turn(websocket, stream_sid, state, audio_snapshot):
    """One conversational turn, run as a task so the main receive loop keeps
    reading (and discarding) frames while the bot thinks and speaks. The socket
    must never go unread: Exotel fails voicebot sessions whose server stops
    responding for ~10s, and every observed mid-call death happened while the
    old inline design left the transport unread during a judge wait."""
    try:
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
            # what to say next.
            t0 = asyncio.get_event_loop().time()
            transcribed_text = await asyncio.to_thread(ai_engine.speech_to_text, audio_snapshot, SARVAM_LANG_CODE)
            stt_elapsed = asyncio.get_event_loop().time() - t0

            if len(transcribed_text.strip()) <= 1:
                # Noise, not even a vague answer -- re-listen without
                # counting it as a follow-up or losing topic progress.
                log_call(stream_sid, f"[SYSTEM] Unusable transcript for '{current_field}' (stt {stt_elapsed:.2f}s, got {transcribed_text!r}) -- re-listening silently.")
                open_listening_window(stream_sid, state)
                call_complete = False
            else:
                log_call(stream_sid, f"[RAW TRANSCRIPTION] (stt {stt_elapsed:.2f}s): {transcribed_text}")
                # Acknowledge NOW, before the judge round trip -- that
                # wait is the longest silence in the call, and a filler
                # played after it covers none of the dead air.
                await stream_pcm_to_phone(websocket, stream_sid, await get_filler_pcm())
                state["topic_transcripts"].append(transcribed_text)
                try:
                    await database.add_call_turn(
                        stream_sid, current_q_index, current_field, state["last_spoken_text"], transcribed_text
                    )
                except Exception as e:
                    # A transient DB failure here should cost this one turn's
                    # raw-transcript logging, not the whole call -- mirrors how
                    # ai_engine's own calls fail safe rather than propagating.
                    print(f"[SYSTEM ERROR] Failed to log call turn for field '{current_field}': {e}")

                combined_transcript = " ".join(state["topic_transcripts"])
                log_call(stream_sid, f"[JUDGE] starting for field={current_field} fu={state['followup_count']}")
                t0 = asyncio.get_event_loop().time()
                judge_task = asyncio.create_task(asyncio.to_thread(
                    ai_engine.judge_answer, current_field, combined_transcript,
                    state["followup_count"], SARVAM_LANG_CODE,
                ))
                try:
                    judgment = await asyncio.wait_for(asyncio.shield(judge_task), timeout=PATIENCE_AFTER_SECONDS)
                except asyncio.TimeoutError:
                    log_call(stream_sid, f"[SYSTEM] Judge slow (>{PATIENCE_AFTER_SECONDS:.0f}s) -- playing patience line to keep the line alive.")
                    await stream_pcm_to_phone(websocket, stream_sid, await get_scripted_pcm(PATIENCE_TEXT))
                    judgment = await judge_task
                log_call(stream_sid, f"[JUDGE] field={current_field} took {asyncio.get_event_loop().time() - t0:.2f}s, transcript={combined_transcript!r}, verdict={judgment!r}")

                if (
                    judgment
                    and judgment.get("needs_followup")
                    and judgment.get("followup_text")
                    and state["followup_count"] < MAX_FOLLOWUPS
                ):
                    followup_text = judgment["followup_text"]
                    state["followup_count"] += 1
                    state["last_spoken_text"] = followup_text
                    await speak_to_phone(websocket, stream_sid, followup_text)
                    open_listening_window(stream_sid, state)
                    call_complete = False
                else:
                    # Topic resolved -- either the answer was good enough,
                    # judge_answer failed open, or the follow-up cap was hit.
                    # The filler already played before STT/judge, so skip it.
                    state["pending_bg_tasks"].append(
                        asyncio.create_task(extract_and_save(stream_sid, current_field, combined_transcript))
                    )
                    call_complete = await advance_to_next_topic(websocket, stream_sid, state, play_filler=False)

        if call_complete:
            state["call_status"] = "completed"
            log_call(stream_sid, "[SYSTEM] Session completed successfully. Hanging up.")
            await websocket.close()
    except asyncio.CancelledError:
        raise
    except Exception as e:
        log_call(stream_sid, f"[SYSTEM ERROR] Turn processing failed: {e!r} -- re-opening listening window.")
        open_listening_window(stream_sid, state)

@app.websocket("/ws")
async def exotel_voice_handler(websocket: fastapi.WebSocket):
    await websocket.accept()
    print("\n[SYSTEM] Call line handshaked from Exotel!")
    stream_sid = None
    call_status = "disconnected"  # default if the loop exits without an explicit outcome

    try:
        while True:
            message = await websocket.receive_text()
            packet = json.loads(message)
            event_type = packet.get("event")

            if event_type == "start":
                stream_sid = packet.get("stream_sid") or packet.get("start", {}).get("streamSid")
                print(f"[SYSTEM] Channel Active. Verified ID: {stream_sid}")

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
                    "pending_bg_tasks": [],
                    "followup_count": 0,
                    "topic_transcripts": [],
                    "last_spoken_text": QUESTIONS[0]["text"],
                    "seq": 0,
                    "call_start_time": asyncio.get_event_loop().time(),
                    # When the bot last took the floor -- start of call, or the
                    # phrase break that began a processing turn.
                    "floor_held_since": asyncio.get_event_loop().time(),
                    # Bytes of caller audio dropped while the bot held the floor.
                    "discarded_bytes": 0,
                    "turn_task": None,
                }
                state = session_states[stream_sid]

                t0 = asyncio.get_event_loop().time()
                await database.create_call(stream_sid)
                log_call(stream_sid, f"[SYSTEM] create_call took {asyncio.get_event_loop().time() - t0:.2f}s")

                # Warm every scripted line's TTS cache in the background (no-op
                # when the lifespan warm already ran) -- doesn't block the opening.
                asyncio.create_task(warm_scripted_cache())

                # Speak the opening as a task so this loop starts reading frames
                # immediately -- the socket must never go unread.
                state["turn_task"] = asyncio.create_task(speak_opening(websocket, stream_sid, state))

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
            del session_states[stream_sid]
        if stream_sid:
            await database.finish_call(stream_sid, call_status)

if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=5001)
