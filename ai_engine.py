import os
import io
import base64
import json
from dotenv import load_dotenv
from sarvamai import SarvamAI
from openrouter import OpenRouter  # Using native OpenRouter SDK per documentation rules
import audio_utils

load_dotenv()

SARVAM_KEY = os.getenv("SARVAM_KEY")
OPENROUTER_KEY = os.getenv("OPENROUTER_API_KEY")

if not SARVAM_KEY or not OPENROUTER_KEY:
    raise ValueError("Missing API keys in your configuration .env file!")

# Initialize Sarvam Client
sarvam_client = SarvamAI(api_subscription_key=SARVAM_KEY)

# --- CRITICAL OPENROUTER FIXED LAYER ---
# We initialize the client explicitly as a persistent object instance.
# This ensures it stays alive in memory across the entire duration of the phone call!
openrouter_client = OpenRouter(api_key=OPENROUTER_KEY)

def speech_to_text(audio_data, language_code=None):
    """Transcribes telephony audio in memory using Sarvam Saaras"""
    try:
        wav_file_bytes = audio_utils.add_wav_header(audio_data, sample_rate=8000, bits_per_sample=16, channels=1)
        audio_io = io.BytesIO(wav_file_bytes)
        audio_io.name = "input.wav"

        response = sarvam_client.speech_to_text.transcribe(
            file=audio_io,
            model="saaras:v3",
            mode="transcribe",
            language_code=language_code,
        )
        return response.transcript
    except Exception as e:
        print(f"[AI ERROR] STT Request failed: {e}")
        return ""

def text_to_speech(text_prompt, target_language_code="kn-IN"):
    """Generates phone-optimized base64 PCM frames via Sarvam Bulbul"""
    try:
        response = sarvam_client.text_to_speech.convert(
            model="bulbul:v3",
            text=text_prompt,
            target_language_code=target_language_code,
            speaker="shubh"
        )
        high_res_bytes = base64.b64decode(response.audios[0])
        return audio_utils.transcode_to_exotel_pcm(high_res_bytes)
    except Exception as e:
        print(f"[AI ERROR] TTS Request failed: {e}")
        return None

def normalize_and_extract_data(field_type, raw_text):
    """Uses OpenRouter SDK to parse unstructured voice logs into database metrics"""
    try:
        # Using openrouter/free lets the platform auto-route to active free endpoints
        TARGET_MODEL = "openrouter/free"
        
        if field_type == "name":
            prompt = (
                f"Extract the person's name from this text: '{raw_text}'. "
                "Respond strictly with a single valid JSON object using keys 'tamil' and 'english'. "
                "Example response structure: {\"tamil\": \"சுதாகர்\", \"english\": \"Sudhakar\"}. "
                "Do not include markdown code fences or conversational text."
            )
        elif field_type == "hours":
            prompt = (
                f"Extract the number of hours taught as a pure integer from this text: '{raw_text}'. "
                "Respond strictly with a single valid JSON object using the key 'hours'. "
                "Example: {\"hours\": 30}. Default to {\"hours\": 0} if no number is present."
            )
        elif field_type == "students":
            prompt = (
                f"Extract the count of students supported as a pure integer from this text: '{raw_text}'. "
                "Respond strictly with a single valid JSON object using the key 'students'. "
                "Example: {\"students\": 50}. Default to {\"students\": 0} if no number is present."
            )
        else:
            prompt = f"Translate this regional text directly into clear English prose: '{raw_text}'. Provide ONLY the English translation string."

        # Calling the chat endpoint using the standard OpenRouter SDK method mapping syntax
        response = openrouter_client.chat.send(
            model=TARGET_MODEL,
            messages=[{"role": "user", "content": prompt}]
        )
            
        result_text = response.choices[0].message.content.strip()
        
        if field_type == "story":
            return result_text
            
        cleaned_json = result_text.replace("```json", "").replace("```", "").strip()
        return json.loads(cleaned_json)
        
    except Exception as e:
        print(f"[AI ERROR] OpenRouter extraction execution failed: {e}")
        return None


LANGUAGE_NAMES = {"ta-IN": "Tamil", "kn-IN": "Kannada"}

FOLLOWUP_TOPICS = {
    "hours": "how many hours they taught this week",
    "students": "how many total students they teach",
    "story": "a specific, concrete story about something good that happened with their students",
}

def judge_answer(field, transcript, followup_count, language_code):
    """Judges whether a caller's answer needs a natural follow-up question.
    Returns {'needs_followup': bool, 'followup_text': str|None}, or None on
    any failure -- callers must treat None as 'no follow-up' (fail open)."""
    if field not in FOLLOWUP_TOPICS:
        return None

    try:
        TARGET_MODEL = "openrouter/free"
        language_label = LANGUAGE_NAMES.get(language_code, "the caller's language")
        topic = FOLLOWUP_TOPICS[field]

        prompt = (
            f"You are reviewing a teacher's spoken phone-survey answer about {topic}. "
            f"Everything they've said on this question so far: '{transcript}'. "
            f"They have already been asked {followup_count} follow-up question(s) on this topic. "
            f"Decide if the answer is specific and usable, or too vague/incomplete and worth one natural follow-up. "
            f"Respond strictly with a single valid JSON object using keys 'needs_followup' (boolean) and "
            f"'followup_text' (or null when needs_followup is false). "
            f"When you do write followup_text: it must be a short, warm, casual spoken question, under 12 words, "
            f"grammatically simple, entirely in {language_label}. Write it ONLY in native {language_label} script "
            f"-- never mix in English words, other Indian languages, Arabic script, or any other script. "
            f'Example: {{"needs_followup": true, "followup_text": "..."}}. '
            f"Do not include markdown code fences or conversational text."
        )

        response = openrouter_client.chat.send(
            model=TARGET_MODEL,
            messages=[{"role": "user", "content": prompt}]
        )
        result_text = response.choices[0].message.content.strip()
        cleaned_json = result_text.replace("```json", "").replace("```", "").strip()
        parsed = json.loads(cleaned_json)

        if not isinstance(parsed, dict) or "needs_followup" not in parsed:
            return None

        return {
            "needs_followup": bool(parsed.get("needs_followup")),
            "followup_text": parsed.get("followup_text") or None,
        }
    except Exception as e:
        print(f"[AI ERROR] judge_answer failed for field '{field}': {e}")
        return None