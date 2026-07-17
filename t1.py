import os
import base64  # Built-in library to decode the text into audio bytes
from dotenv import load_dotenv
from sarvamai import SarvamAI

# Load variables from your .env file
load_dotenv()

# Fetch the key from the .env file
sarvam_key = os.getenv("SARVAM_KEY") 

client = SarvamAI(
    api_subscription_key=sarvam_key,
)

print("Generating Tamil audio...")

response = client.text_to_speech.convert(
    model="bulbul:v3",
    text="வணக்கம், இன்று நான் உங்களுக்கு எவ்வாறு உதவ முடியும்?",
    target_language_code="ta-IN",
    speaker="anand",
)

# 1. Combine the text chunks and decode them back to raw audio bytes
combined_audio = "".join(response.audios)  # Sarvam returns a list of text chunks
audio_bytes = base64.b64decode(combined_audio)

# 2. Write the raw bytes into a real audio file
output_filename = "tamil_output.wav"
with open(output_filename, "wb") as f:
    f.write(audio_bytes)

print(f"Success! Audio saved completely as '{output_filename}' in your folder.")