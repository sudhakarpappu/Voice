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

# Track metrics cleanly per workspace connection thread
session_states = {}

_filler_pcm_cache = None

async def get_filler_pcm():
    """Lazily synthesizes and caches the filler clip -- same fixed phrase every call."""
    global _filler_pcm_cache
    if _filler_pcm_cache is None:
        _filler_pcm_cache = await asyncio.to_thread(ai_engine.text_to_speech, FILLER_TEXT, SARVAM_LANG_CODE)
    return _filler_pcm_cache

async def transcribe_and_save(stream_sid, turn_index, field, question_text, audio_bytes):
    """Runs STT, turn logging, and extraction fully off the critical path -- nothing
    about the next spoken question depends on the caller's answer text."""
    transcribed_text = await asyncio.to_thread(ai_engine.speech_to_text, audio_bytes, SARVAM_LANG_CODE)
    if len(transcribed_text.strip()) <= 1:
        print(f"[SYSTEM] Turn '{field}' produced no usable transcript -- leaving it unsaved.")
        return

    print(f"[RAW TRANSCRIPTION]: {transcribed_text}")
    await database.add_call_turn(stream_sid, turn_index, field, question_text, transcribed_text)
    await extract_and_save(stream_sid, field, transcribed_text)

async def extract_and_save(stream_sid, field, transcribed_text):
    """Runs LLM extraction + DB write off the conversation's critical path"""
    extracted_data = await asyncio.to_thread(ai_engine.normalize_and_extract_data, field, transcribed_text)

    db_payload = {}
    if field == "name" and isinstance(extracted_data, dict):
        db_payload = {"name_tamil": extracted_data.get("tamil"), "name_english": extracted_data.get("english")}
        print(f" -> Mapped Name: {extracted_data.get('english')} ({extracted_data.get('tamil')})")
    elif field == "hours" and isinstance(extracted_data, dict):
        db_payload = {"hours_taught": extracted_data.get("hours")}
        print(f" -> Mapped Weekly Hours: {extracted_data.get('hours')}")
    elif field == "students" and isinstance(extracted_data, dict):
        db_payload = {"students_count": extracted_data.get("students")}
        print(f" -> Mapped Students Count: {extracted_data.get('students')}")
    elif field == "story":
        db_payload = {"impact_story": extracted_data}
        print(f" -> Mapped English Impact Narrative Translation.")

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

async def speak_to_phone(websocket, stream_sid, text_prompt):
    raw_pcm_bytes = await asyncio.to_thread(ai_engine.text_to_speech, text_prompt, SARVAM_LANG_CODE)
    print(f"[BOT TTS] Outbound Speech: {text_prompt}")
    await stream_pcm_to_phone(websocket, stream_sid, raw_pcm_bytes)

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

async def call_timeout_monitor(websocket, stream_sid):
    """Ensures lines hang up automatically if a caller drops or stays silent for too long"""
    while stream_sid in session_states:
        await asyncio.sleep(1.0)
        state = session_states.get(stream_sid)
        if not state:
            break

        current_time = asyncio.get_event_loop().time()
        # If active speech hasn't begun and it sits dead for 14 seconds
        if not state["user_started_speaking"] and (current_time - state["last_activity_time"]) >= 14.0:
            print(f"\n[MONEY SAVER] Session {stream_sid} went idle. Terminating connection leg.")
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
                    "is_processing_api": False,
                    "last_activity_time": asyncio.get_event_loop().time(),
                    "monitor_task": asyncio.create_task(call_timeout_monitor(websocket, stream_sid)),
                    "pending_bg_tasks": [],
                    "followup_count": 0,
                    "topic_transcripts": [],
                    "last_spoken_text": QUESTIONS[0]["text"],
                }

                await database.create_call(stream_sid)

                # Warm the filler-clip cache in the background so it's ready before the
                # first turn ends -- doesn't block the opening question.
                asyncio.create_task(get_filler_pcm())

                # Fire the opening questionnaire item
                await speak_to_phone(websocket, stream_sid, QUESTIONS[0]["text"])
                session_states[stream_sid]["last_activity_time"] = asyncio.get_event_loop().time()

            elif event_type == "media" and stream_sid in session_states:
                state = session_states[stream_sid]
                payload = packet["media"]["payload"]
                state["audio_buffer"].extend(base64.b64decode(payload))

                # Run VAD checking steps logic parameters
                state["user_started_speaking"], finished = audio_utils.analyze_vad(
                    state["audio_buffer"], state["user_started_speaking"]
                )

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

            elif event_type == "stop":
                print(f"\n[SYSTEM] Call hung up by user for session {stream_sid}")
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
