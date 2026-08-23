import asyncio
import json
import base64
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

# Map your dynamic workflow questions in natural spoken Kannada (not formal/literary)
QUESTIONS = [
    {"field": "name", "text": "ನಮಸ್ಕಾರ! ನಿಮ್ಮ ಹೆಸರು ಏನು?"},
    {"field": "hours", "text": "ಸೂಪರ್! ಈ ವಾರ ನೀವು ಎಷ್ಟು ಗಂಟೆ ಕ್ಲಾಸ್ ತಗೊಂಡ್ರಿ?"},
    {"field": "students", "text": "ಚೆನ್ನಾಗಿದೆ! ನಿಮ್ಮ ಹತ್ರ ಒಟ್ಟು ಎಷ್ಟು ವಿದ್ಯಾರ್ಥಿಗಳು ಓದ್ತಿದಾರೆ?"},
    {"field": "story", "text": "ಧನ್ಯವಾದ. ನಿಮ್ಮ ವಿದ್ಯಾರ್ಥಿಗಳ ಜೀವನದಲ್ಲಿ ನಡೆದ ಒಂದು ಒಳ್ಳೆ ಘಟನೆನ ಸಂಕ್ಷಿಪ್ತವಾಗಿ ಹೇಳ್ತೀರಾ?"}
]

# Track metrics cleanly per workspace connection thread
session_states = {}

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

async def speak_to_phone(websocket, stream_sid, text_prompt):
    raw_pcm_bytes = await asyncio.to_thread(ai_engine.text_to_speech, text_prompt)
    if not raw_pcm_bytes or not stream_sid:
        return

    print(f"[BOT TTS] Outbound Speech: {text_prompt}")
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
                    "monitor_task": asyncio.create_task(call_timeout_monitor(websocket, stream_sid))
                }

                await database.create_call(stream_sid)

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

                    transcribed_text = await asyncio.to_thread(ai_engine.speech_to_text, bytes(state["audio_buffer"]))
                    state["audio_buffer"].clear()

                    if len(transcribed_text.strip()) > 1:
                        print(f"[RAW TRANSCRIPTION]: {transcribed_text}")
                        current_field = QUESTIONS[state["current_q_index"]]["field"]
                        current_question_text = QUESTIONS[state["current_q_index"]]["text"]

                        await database.add_call_turn(
                            stream_sid, state["current_q_index"], current_field,
                            current_question_text, transcribed_text,
                        )

                        # Kick off extraction + DB save in the background so it doesn't
                        # delay the next spoken question (LLM call isn't needed to continue the flow)
                        extract_task = asyncio.create_task(
                            extract_and_save(stream_sid, current_field, transcribed_text)
                        )

                        # Advance internal index tracking to look towards next question step
                        state["current_q_index"] += 1

                        if state["current_q_index"] < len(QUESTIONS):
                            # Prompt the subsequent block entry down the WebSocket channel
                            await speak_to_phone(websocket, stream_sid, QUESTIONS[state["current_q_index"]]["text"])
                            state["is_processing_api"] = False
                            state["user_started_speaking"] = False
                            state["last_activity_time"] = asyncio.get_event_loop().time()
                        else:
                            # Make sure the final answer is actually saved before hanging up
                            await extract_task
                            call_status = "completed"
                            # Full question flow finished successfully
                            await speak_to_phone(websocket, stream_sid, "ನಿಮ್ಮ ಎಲ್ಲಾ ಉತ್ತರಗಳು ಸೇವ್ ಆಗಿವೆ. ತುಂಬಾ ಧನ್ಯವಾದಗಳು, ನಮಸ್ಕಾರ!")
                            await asyncio.sleep(2.0)
                            print(f"[SYSTEM] Session {stream_sid} completed successfully. Hanging up.")
                            await websocket.close()
                            break
                    else:
                        # Clear false breathing/static locks out
                        state["is_processing_api"] = False
                        state["user_started_speaking"] = False
                        state["last_activity_time"] = asyncio.get_event_loop().time()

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
