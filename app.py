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
CLOSING_TEXT = _lang["closing_text"]
SARVAM_LANG_CODE = _lang["sarvam_code"]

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

# How long finish_bot_turn waits for the next queued frame before deciding the
# stale backlog is exhausted. MUST be shorter than Exotel's real-time frame
# cadence (20ms): backlogged frames pop with near-zero gap, live frames arrive
# 20ms apart -- a 50ms window was observed (call 5c11a2b6) eating 18s of LIVE
# caller audio because every live frame arrived inside it. 0 disables draining
# (used by the mocked tests, which send bursts faster than real time).
STALE_DRAIN_WINDOW = 0.01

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
    for text in [FILLER_TEXT, *(q["text"] for q in QUESTIONS), CLOSING_TEXT]:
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

async def finish_bot_turn(websocket, stream_sid, state):
    """Ends a bot speaking/thinking turn: discards caller audio that queued up
    while the bot held the floor (talk-over, echo of the bot's own speech), then
    opens a fresh listening window. Without the discard, that stale audio gets
    processed as the answer to the question the bot only just asked, shifting
    every subsequent answer one turn late (confirmed on live call e64d6bd1).

    Two independent stop conditions guard against over-draining live audio:
    the timeout window (shorter than the 20ms live frame cadence), and a hard
    byte budget -- only as much audio as the bot's turn could have buffered
    (floor time + 1s margin) may be discarded, so even pathological frame
    batching cannot eat the caller's fresh answer."""
    discarded_bytes = 0
    floor_seconds = asyncio.get_event_loop().time() - state["floor_held_since"]
    budget_bytes = (floor_seconds + 1.0) * PCM_BYTES_PER_SECOND
    while STALE_DRAIN_WINDOW > 0 and discarded_bytes < budget_bytes:
        try:
            message = await asyncio.wait_for(websocket.receive_text(), timeout=STALE_DRAIN_WINDOW)
        except asyncio.TimeoutError:
            break
        packet = json.loads(message)
        if packet.get("event") == "stop":
            state["call_status"] = "ended_by_caller"
            log_call(stream_sid, "[SYSTEM] Call hung up by user (during stale-audio drain).")
            raise fastapi.WebSocketDisconnect(code=1000)
        if packet.get("event") == "media":
            discarded_bytes += len(base64.b64decode(packet["media"]["payload"]))
    if discarded_bytes:
        log_call(stream_sid, f"[SYSTEM] Discarded {discarded_bytes / PCM_BYTES_PER_SECOND:.2f}s of caller audio captured during the bot's turn (floor held {floor_seconds:.2f}s).")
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
        await finish_bot_turn(websocket, stream_sid, state)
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

                # Initialize state metrics for this specific tracking window
                session_states[stream_sid] = {
                    "current_q_index": 0,
                    "audio_buffer": bytearray(),
                    "user_started_speaking": False,
                    "has_ever_spoken": False,
                    "is_processing_api": False,
                    "last_activity_time": asyncio.get_event_loop().time(),
                    "monitor_task": asyncio.create_task(call_timeout_monitor(websocket, stream_sid)),
                    "pending_bg_tasks": [],
                    "followup_count": 0,
                    "topic_transcripts": [],
                    "last_spoken_text": QUESTIONS[0]["text"],
                    "seq": 0,
                    "call_start_time": asyncio.get_event_loop().time(),
                    # When the bot last took the floor (call start, or the phrase
                    # break that began a processing turn) -- bounds how much
                    # queued audio finish_bot_turn may discard.
                    "floor_held_since": asyncio.get_event_loop().time(),
                }

                t0 = asyncio.get_event_loop().time()
                await database.create_call(stream_sid)
                log_call(stream_sid, f"[SYSTEM] create_call took {asyncio.get_event_loop().time() - t0:.2f}s")

                # Warm every scripted line's TTS cache in the background so later
                # turns don't pay a Sarvam round trip -- doesn't block the opening.
                asyncio.create_task(warm_scripted_cache())

                # Fire the opening questionnaire item
                await speak_to_phone(websocket, stream_sid, QUESTIONS[0]["text"], scripted=True)
                await finish_bot_turn(websocket, stream_sid, session_states[stream_sid])

            elif event_type == "media" and stream_sid in session_states:
                state = session_states[stream_sid]
                payload = packet["media"]["payload"]
                state["audio_buffer"].extend(base64.b64decode(payload))

                # Run VAD checking steps logic parameters
                was_speaking = state["user_started_speaking"]
                state["user_started_speaking"], finished = audio_utils.analyze_vad(
                    state["audio_buffer"], state["user_started_speaking"]
                )
                if state["user_started_speaking"] and not was_speaking:
                    state["has_ever_spoken"] = True
                    listen_seconds = asyncio.get_event_loop().time() - state["last_activity_time"]
                    log_call(stream_sid, f"[VAD] Caller speech detected (buffer {len(state['audio_buffer']) / PCM_BYTES_PER_SECOND:.2f}s, {listen_seconds:.2f}s after listening began)")

                if finished and not state["is_processing_api"]:
                    state["is_processing_api"] = True
                    state["floor_held_since"] = asyncio.get_event_loop().time()
                    # buffered vs listened is the stale-audio tell: if the buffer
                    # holds much more audio than the time spent listening since the
                    # bot finished speaking, the excess arrived (queued) while the
                    # bot itself was talking.
                    buffered_seconds = len(state["audio_buffer"]) / PCM_BYTES_PER_SECOND
                    listened_seconds = asyncio.get_event_loop().time() - state["last_activity_time"]
                    log_call(stream_sid, f"[SYSTEM] Phrase break boundary reached. Processing Question index: {state['current_q_index']} (buffered {buffered_seconds:.2f}s of audio, listening for {listened_seconds:.2f}s{', STALE AUDIO SUSPECTED' if buffered_seconds > listened_seconds + 1.0 else ''})")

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
                        # what to say next.
                        t0 = asyncio.get_event_loop().time()
                        transcribed_text = await asyncio.to_thread(ai_engine.speech_to_text, audio_snapshot, SARVAM_LANG_CODE)
                        stt_elapsed = asyncio.get_event_loop().time() - t0

                        if len(transcribed_text.strip()) <= 1:
                            log_call(stream_sid, f"[SYSTEM] Unusable transcript for '{current_field}' (stt {stt_elapsed:.2f}s, got {transcribed_text!r}) -- re-listening silently.")
                            # Noise, not even a vague answer -- re-listen without
                            # counting it as a follow-up or losing topic progress.
                            state["audio_buffer"].clear()
                            state["is_processing_api"] = False
                            state["user_started_speaking"] = False
                            state["last_activity_time"] = asyncio.get_event_loop().time()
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
                            judgment = await asyncio.to_thread(
                                ai_engine.judge_answer, current_field, combined_transcript,
                                state["followup_count"], SARVAM_LANG_CODE,
                            )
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
                                await finish_bot_turn(websocket, stream_sid, state)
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
                        call_status = "completed"
                        log_call(stream_sid, "[SYSTEM] Session completed successfully. Hanging up.")
                        await websocket.close()
                        break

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
            del session_states[stream_sid]
        if stream_sid:
            await database.finish_call(stream_sid, call_status)

if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=5001)
