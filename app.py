"""import asyncio
import os
import json
import base64
import io
import struct
from dotenv import load_dotenv
from sarvamai import SarvamAI
from pydub import AudioSegment
import websockets

load_dotenv()
SARVAM_KEY = os.getenv("SARVAM_KEY")

if not SARVAM_KEY:
    raise ValueError("Missing SARVAM_KEY! Please check your .env file.")

sarvam_client = SarvamAI(api_subscription_key=SARVAM_KEY)

# --- GLOBAL CONTROL VARIABLES ---
audio_buffer = bytearray()
has_asked_question = False
is_processing_api = False  
last_activity_time = 0.0   

# --- VAD SPEECH TRACKERS ---
user_started_speaking = False  # Track if voice energy has crossed the threshold
silence_retry_count = 0  
MAX_SILENCE_RETRIES = 2  

def add_wav_header(raw_pcm_data, sample_rate=8000, bits_per_sample=16, channels=1):
    data_size = len(raw_pcm_data)
    file_size = data_size + 36
    byte_rate = int(sample_rate * channels * bits_per_sample / 8)
    block_align = int(channels * bits_per_sample / 8)

    header = struct.pack('<4sI4s4sIHHIIHH4sI',
        b'RIFF', file_size, b'WAVE', b'fmt ', 16, 1, channels,
        sample_rate, byte_rate, block_align, bits_per_sample, b'data', data_size
    )
    return header + raw_pcm_data

def process_speech_to_text(audio_data):
    try:
        wav_file_bytes = add_wav_header(audio_data, sample_rate=8000, bits_per_sample=16, channels=1)
        audio_io = io.BytesIO(wav_file_bytes)
        audio_io.name = "input.wav"
        
        response = sarvam_client.speech_to_text.transcribe(
            file=audio_io,
            model="saaras:v3",
            mode="transcribe"
        )
        return response.transcript
    except Exception as e:
        print(f"\n[ERROR] STT parsing failed: {e}")
        return ""

def process_text_to_speech(text_response):
    
    try:
        response = sarvam_client.text_to_speech.convert(
            model="bulbul:v3",
            text=text_response,
            target_language_code="ta-IN",
            speaker="shubh"
        )
        high_res_bytes = base64.b64decode(response.audios[0])
        sound = AudioSegment.from_file(io.BytesIO(high_res_bytes), format="wav")
        sound = sound.set_frame_rate(8000).set_channels(1).set_sample_width(2)
        return sound.raw_data
    except Exception as e:
        print(f"\n[ERROR] TTS conversion/transcoding failed: {e}")
        return None

async def speak_to_phone(websocket, stream_sid, text_prompt):
    if not stream_sid:
        return
    raw_pcm_bytes = process_text_to_speech(text_prompt)
    if not raw_pcm_bytes:
        return

    print(f"[BOT TTS] Outbound Speech: {text_prompt} (Streaming clean audio...)")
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
            await websocket.send(json.dumps(media_packet))
            await asyncio.sleep(0.02) 
        except Exception:
            break

async def call_timeout_monitor(websocket, stream_sid):
    global last_activity_time, silence_retry_count, audio_buffer, user_started_speaking
    while True:
        await asyncio.sleep(1.0)
        current_time = asyncio.get_event_loop().time()
        
        # Trigger retry loops ONLY if the user has not started speaking yet
        if not user_started_speaking and last_activity_time > 0 and (current_time - last_activity_time) >= 12.0:
            audio_buffer.clear() 
            
            if silence_retry_count < MAX_SILENCE_RETRIES:
                silence_retry_count += 1
                print(f"\n[RETRY LOOPS] Silence detected. Prompting again ({silence_retry_count}/{MAX_SILENCE_RETRIES})")
                reminder = "மன்னிக்கவும், உங்கள் குரல் கேட்கவில்லை. உங்களது பெயர் என்ன என்று கூற முடியுமா?"
                await speak_to_phone(websocket, stream_sid, reminder)
                last_activity_time = asyncio.get_event_loop().time()
            else:
                print("\n[MONEY SAVER] Absolute 30s timeout reached without speech. Hanging up.")
                try:
                    await websocket.close()
                except Exception:
                    pass
                break

async def exotel_voice_handler(websocket):
    global audio_buffer, has_asked_question, is_processing_api, last_activity_time, silence_retry_count, user_started_speaking
    print("\n[SYSTEM] Call line handshaked from Exotel!")
    
    stream_sid = None
    has_asked_question = False
    is_processing_api = False
    user_started_speaking = False
    silence_retry_count = 0
    audio_buffer.clear()
    last_activity_time = asyncio.get_event_loop().time()
    
    monitor_task = None

    try:
        async for message in websocket:
            packet = json.loads(message)
            event_type = packet.get("event")
            
            if event_type == "start":
                stream_sid = packet.get("stream_sid") or packet.get("start", {}).get("streamSid")
                print(f"[SYSTEM] Channel Active. Verified ID: {stream_sid}")
                
                monitor_task = asyncio.create_task(call_timeout_monitor(websocket, stream_sid))
                
                question = "வணக்கம், உங்களது பெயர் என்ன?"
                await speak_to_phone(websocket, stream_sid, question)
                has_asked_question = True
                last_activity_time = asyncio.get_event_loop().time()
                
            elif event_type == "media":
                payload = packet["media"]["payload"]
                raw_chunk = base64.b64decode(payload)
                
                if has_asked_question:
                    audio_buffer.extend(raw_chunk)
                    
                    # Analyze the incoming slice using pydub
                    # We check small 400ms chunks (~6400 bytes) to dynamically catch voice activity
                    if len(audio_buffer) >= 6400 and not is_processing_api:
                        recent_chunk = audio_buffer[-6400:]
                        sound_slice = AudioSegment(data=bytes(recent_chunk), sample_width=2, frame_rate=8000, channels=1)
                        
                        # State 1: Detect if the user started speaking (Volume crosses above -38 dBFS)
                        if not user_started_speaking and sound_slice.dBFS > -38.0:
                            user_started_speaking = True
                            print("[VAD] User started speaking...")
                        
                        # State 2: Once speaking has begun, wait for them to pause/stop (Volume drops below -45 dBFS for 1.5s)
                        if user_started_speaking and len(audio_buffer) >= 32000:
                            tail_slice = audio_buffer[-24000:] # Last 1.5 seconds
                            tail_sound = AudioSegment(data=bytes(tail_slice), sample_width=2, frame_rate=8000, channels=1)
                            
                            if tail_sound.dBFS < -45.0:
                                is_processing_api = True
                                if monitor_task:
                                    monitor_task.cancel()
                                
                                print("\n[SYSTEM] User finished speaking. Transcribing response...")
                                transcribed_text = process_speech_to_text(bytes(audio_buffer))
                                audio_buffer.clear()
                                
                                cleaned_text = transcribed_text.strip().lower().replace(".", "").replace(",", "")
                                
                                # Filter out brief glitches or random short hallucinated words
                                if len(cleaned_text) > 3 and not any(w in cleaned_text for w in ["okay", "so", "hello"]):
                                    print(f"\n====================================")
                                    print(f"[TEACHER NAME RECEIVED]: {transcribed_text}")
                                    print(f"====================================\n")
                                    
                                    await speak_to_phone(websocket, stream_sid, "நன்றி, உங்கள் பெயர் பதிவு செய்யப்பட்டது.")
                                    await asyncio.sleep(1.5)
                                    
                                    print("[SYSTEM] Successfully collected data. Automatically cutting the call leg.")
                                    await websocket.close()
                                    break
                                else:
                                    print(f"[SYSTEM] Unclear audio input ('{transcribed_text}'). Listening again...")
                                    is_processing_api = False
                                    user_started_speaking = False
                                    monitor_task = asyncio.create_task(call_timeout_monitor(websocket, stream_sid))
                                    last_activity_time = asyncio.get_event_loop().time()
                                    
            elif event_type == "stop":
                print("\n[SYSTEM] Call terminated by user.")
                break
                
    except websockets.exceptions.ConnectionClosed:
        print("\n[SYSTEM] Connection closed by remote host wrapper gracefully.")
    finally:
        if monitor_task and not monitor_task.done():
            monitor_task.cancel()

async def main():
    print("AI Voice Server credit-optimized testing engine active on port 5001...")
    async with websockets.serve(exotel_voice_handler, "0.0.0.0", 5001):
        await asyncio.Future()

if __name__ == "__main__":
    asyncio.run(main())"""


import asyncio
import json
import base64
import os
import websockets
import ai_engine
import audio_utils
import database

# Map your dynamic workflow questions in native Tamil
QUESTIONS = [
    {"field": "name", "text": "வணக்கம், உங்களது பெயர் என்ன?"},
    {"field": "hours", "text": "மிக்க மகிழ்ச்சி. இந்த வாரம் நீங்கள் எத்தனை மணி நேரம் பாடம் கற்பித்தீர்கள்?"},
    {"field": "students", "text": "அருமை! உங்களிடம் மொத்தம் எத்தனை மாணவர்கள் படிக்கிறார்கள்?"},
    {"field": "story", "text": "நன்றி. உங்கள் மாணவர்களின் வாழ்க்கையில் நடந்த ஏதாவது ஒரு சாதனை கதையை சுருக்கமாக கூற முடியுமா?"}
]

# Track metrics cleanly per workspace connection thread
session_states = {}

async def speak_to_phone(websocket, stream_sid, text_prompt):
    raw_pcm_bytes = ai_engine.text_to_speech(text_prompt)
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
            await websocket.send(json.dumps(media_packet))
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
            try:
                await websocket.close()
            except Exception:
                pass
            break

async def exotel_voice_handler(websocket):
    print("\n[SYSTEM] Call line handshaked from Exotel!")
    stream_sid = None
    
    try:
        async for message in websocket:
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
                    
                    transcribed_text = ai_engine.speech_to_text(bytes(state["audio_buffer"]))
                    state["audio_buffer"].clear()
                    
                    if len(transcribed_text.strip()) > 1:
                        print(f"[RAW TRANSCRIPTION]: {transcribed_text}")
                        current_field = QUESTIONS[state["current_q_index"]]["field"]
                        
                        # Process and map field properties using the Gemini Engine layer
                        extracted_data = ai_engine.normalize_and_extract_data(current_field, transcribed_text)
                        
                        # Map extracted object schemas straight out into database metrics structure
                        db_payload = {}
                        if current_field == "name" and isinstance(extracted_data, dict):
                            db_payload = {"name_tamil": extracted_data.get("tamil"), "name_english": extracted_data.get("english")}
                            print(f" -> Mapped Name: {extracted_data.get('english')} ({extracted_data.get('tamil')})")
                        elif current_field == "hours" and isinstance(extracted_data, dict):
                            db_payload = {"hours_taught": extracted_data.get("hours")}
                            print(f" -> Mapped Weekly Hours: {extracted_data.get('hours')}")
                        elif current_field == "students" and isinstance(extracted_data, dict):
                            db_payload = {"students_count": extracted_data.get("students")}
                            print(f" -> Mapped Students Count: {extracted_data.get('students')}")
                        elif current_field == "story":
                            db_payload = {"impact_story": extracted_data}
                            print(f" -> Mapped English Impact Narrative Translation.")
                            
                        database.save_teacher_data(stream_sid, db_payload)
                        
                        # Advance internal index tracking to look towards next question step
                        state["current_q_index"] += 1
                        
                        if state["current_q_index"] < len(QUESTIONS):
                            # Prompt the subsequent block entry down the WebSocket channel
                            await speak_to_phone(websocket, stream_sid, QUESTIONS[state["current_q_index"]]["text"])
                            state["is_processing_api"] = False
                            state["user_started_speaking"] = False
                            state["last_activity_time"] = asyncio.get_event_loop().time()
                        else:
                            # Full question flow finished successfully
                            await speak_to_phone(websocket, stream_sid, "உங்கள் அனைத்து பதில்களும் பாதுகாப்பாக சேமிக்கப்பட்டன. மிக்க நன்றி, வணக்கம்!")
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
                break
                
    except Exception as e:
        print(f"[SYSTEM ERROR] Server pipeline encountered exception: {e}")
    finally:
        # Clear out thread allocations memory tracking loops cleanly
        if stream_sid in session_states:
            state = session_states[stream_sid]
            if not state["monitor_task"].done():
                state["monitor_task"].cancel()
            del session_states[stream_sid]

async def main():
    database.init_db()  # Make sure our database file is created cleanly at boot
    print("AI Multi-Question Modular Voice Server active on port 5001...")
    async with websockets.serve(exotel_voice_handler, "0.0.0.0", 5001):
        await asyncio.Future()

if __name__ == "__main__":
    asyncio.run(main())