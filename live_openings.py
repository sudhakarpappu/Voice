"""Generate the live-call opening and closing lines in each engine's own voice.

The bridge plays assets/live-opening-<engine>-<lang>.pcm (16 kHz PCM16 mono)
when a call starts, so the first sound is instant and in the same voice as the
rest of the call, and assets/live-closing-<engine>-<lang>.pcm at the hard stop
when the bot has not said goodbye. Each clip is spoken by the engine itself, with the voice and
language settings the calls use, and is checked against its transcript.

Run again after a change to live_prompts.OPENING_TEXT, CLOSING_TEXT or an
engine voice:
    python live_openings.py [opening/gpt/kn closing/gemini/ta ...]
    (default: all eight; needs OPENAI_API_KEY and GEMINI_API_KEY)
"""
import asyncio
import audioop  # Removed in Python 3.13; .python-version pins 3.12, and pydub needs it too.
import base64
import difflib
import json
import math
import os
import sys
import time
import unicodedata
from pathlib import Path

import websockets

import live_engines
import live_extract
from live_prompts import CLOSING_TEXT, OPENING_TEXT

TEXTS = {"opening": OPENING_TEXT, "closing": CLOSING_TEXT}

RATE = live_engines.RATE
ASSETS = Path(__file__).parent / "assets"
SAY = "Read the following exactly, in a warm and friendly voice, without an introduction or explanation, then stop: <say>{text}</say>"
MIN_MATCH = 0.85
ATTEMPTS = 3


def path(kind, engine, lang):
    return ASSETS / f"live-{kind}-{engine}-{lang}.pcm"


def voiced(pcm):
    rms = audioop.rms(pcm, 2) if pcm else 0
    return bool(rms) and 20 * math.log10(rms / 32768) > -50


def trim(pcm, window=640):
    """Cut silence: keep 100 ms before the first and 200 ms after the last voiced 20 ms."""
    frames = [i for i in range(0, len(pcm) - window + 1, window) if voiced(pcm[i:i + window])]
    if not frames:
        return b""
    start = max(0, frames[0] - RATE // 5)
    end = min(len(pcm), frames[-1] + window + 2 * RATE // 5)
    return pcm[start:end]


def match(text, transcript):
    def letters(s):
        return "".join(ch for ch in s if not unicodedata.category(ch).startswith(("P", "Z")))
    return difflib.SequenceMatcher(None, letters(text), letters(transcript)).ratio()


async def gpt_clip(text, lang):
    engine = live_engines.GptLive
    async with websockets.connect(engine.URL, max_size=None,
                                  additional_headers={"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}"}) as ws:
        await ws.send(json.dumps({"type": "session.start", "session": {
            "model": engine.MODEL,
            "instructions": SAY.format(text=text),
            "audio": {"format": {"type": "audio/pcm", "rate": RATE}, "output": {"voice": engine.VOICE}},
            "input": [{"type": "message", "role": "developer",
                       "content": [{"type": "input_text", "text": "Say it now."}]}],
        }}, ensure_ascii=False))

        async def silence():
            # GPT-Live expects a live input stream while it speaks.
            while True:
                await ws.send(json.dumps({"type": "session.input_audio.append",
                                          "audio": base64.b64encode(b"\x00" * 3200).decode()}))
                await asyncio.sleep(0.1)

        feeder = asyncio.create_task(silence())
        audio, transcript, last_voice = bytearray(), "", None
        deadline = time.monotonic() + 30
        try:
            while time.monotonic() < deadline:
                if last_voice and time.monotonic() - last_voice > 2.0:
                    break
                try:
                    event = json.loads(await asyncio.wait_for(ws.recv(), 1.0))
                except asyncio.TimeoutError:
                    continue
                if event["type"] == "session.output_audio.delta":
                    pcm = base64.b64decode(event["delta"])
                    audio.extend(pcm)
                    if voiced(pcm):
                        last_voice = time.monotonic()
                elif event["type"] == "session.output_transcript.delta":
                    transcript += event["delta"]
                elif event["type"] == "error":
                    raise RuntimeError(event["error"])
        finally:
            feeder.cancel()
            await ws.send(json.dumps({"type": "session.close"}))
    return bytes(audio), transcript


async def gemini_clip(text, lang):
    engine = live_engines.GeminiLive(lang)
    async with websockets.connect(engine.URL, max_size=None,
                                  additional_headers={"x-goog-api-key": os.environ["GEMINI_API_KEY"]}) as ws:
        await ws.send(json.dumps({"setup": {
            "model": f"models/{engine.MODEL}",
            "generationConfig": {"responseModalities": ["AUDIO"], "speechConfig": engine.speech_config()},
            "systemInstruction": {"parts": [{"text": SAY.format(text=text)}]},
            "outputAudioTranscription": {},
        }}, ensure_ascii=False))
        await asyncio.wait_for(ws.recv(), 15)  # setupComplete
        await ws.send(json.dumps({"clientContent": {
            "turns": [{"role": "user", "parts": [{"text": "Say it now."}]}], "turnComplete": True}}))
        audio, transcript = bytearray(), ""
        while True:
            content = json.loads(await asyncio.wait_for(ws.recv(), 30)).get("serverContent", {})
            for event in engine.parse({"serverContent": content}):
                if event["kind"] == "audio":
                    audio.extend(event["pcm"])
                elif event["kind"] == "output_text":
                    transcript += event["text"]
            if content.get("turnComplete"):
                return bytes(audio), transcript


async def main(only):
    for kind, texts in TEXTS.items():
        for engine, make in (("gpt", gpt_clip), ("gemini", gemini_clip)):
            for lang in texts:
                name = f"{kind}/{engine}/{lang}"
                if only and name not in only:
                    continue
                for attempt in range(1, ATTEMPTS + 1):
                    audio, transcript = await make(texts[lang], lang)
                    clip, score = trim(audio), match(texts[lang], transcript)
                    # Every word must be in the call language's script: one Hindi
                    # word still scores above MIN_MATCH.
                    share = live_extract.script_share(transcript, lang)
                    print(f"{name} attempt {attempt}: {len(clip) / (2 * RATE):.1f}s, match {score:.2f}, script {share}: {transcript.strip()}")
                    if clip and score >= MIN_MATCH and share == 1.0:
                        path(kind, engine, lang).write_bytes(clip)
                        break
                else:
                    raise SystemExit(f"{name}: no clip matched the text")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
