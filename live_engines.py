"""Native speech engines for the live test calls: GPT-Live and Gemini Live.

Each adapter takes and gives 16 kHz PCM16 mono and turns provider messages into
the same small event dicts for the bridge:
  {"kind": "ready"}                         session accepted, send audio now
  {"kind": "audio", "pcm": bytes}           bot speech at 16 kHz
  {"kind": "interrupted"}                   the engine dropped its own speech
  {"kind": "input_text" | "output_text", "text": str}
  {"kind": "tool_call", "id", "name", "args"}
  {"kind": "usage", "usage": dict}
  {"kind": "closed", "reason": str}
  {"kind": "error", "message": str}
Keys come from the environment and are only ever sent in request headers.
"""
import audioop  # Removed in Python 3.13; .python-version pins 3.12, and pydub needs it too.
import base64
import json
import os

import websockets

import live_prompts

RATE = 16000


def b64(data):
    return base64.b64encode(data).decode("ascii")


class GptLive:
    """OpenAI GPT-Live over the primary WebSocket, with a Responses backend that
    owns the tools (client delegation has no function-call event)."""

    name = "gpt"
    URL = "wss://api.openai.com/v1/live/sessions"
    MODEL = os.getenv("LIVE_GPT_MODEL", "gpt-live-1.1")
    BACKEND_MODEL = os.getenv("LIVE_GPT_BACKEND_MODEL", "gpt-6-luna")
    # The only Indian voice in the GPT-Live voice table (Hindi); no Kannada or
    # Tamil voice is listed.
    VOICE = os.getenv("LIVE_GPT_VOICE", "nira")

    def __init__(self, lang):
        self.lang = lang
        self.ws = None

    def start_event(self):
        tools = [
            {"type": "function", "strict": True, **tool,
             "parameters": {**tool["parameters"], "additionalProperties": False}}
            for tool in live_prompts.TOOLS
        ]
        return {
            "type": "session.start",
            "session": {
                "model": self.MODEL,
                "instructions": live_prompts.instructions(self.lang, self.name),
                "audio": {"format": {"type": "audio/pcm", "rate": RATE}, "output": {"voice": self.VOICE}},
                "delegation": {
                    "type": "responses",
                    # Wait as long as allowed before a spoken acknowledgement;
                    # the bridge then cancels it, since note-taking is silent.
                    "acknowledgement_delay_ms": 800,
                    "responses": {
                        "model": self.BACKEND_MODEL,
                        "instructions": live_prompts.BACKEND_INSTRUCTIONS,
                        "tools": tools,
                        "tool_choice": "auto",
                        "parallel_tool_calls": False,
                        "reasoning": {"effort": "none"},
                    },
                },
            },
        }

    async def connect(self):
        self.ws = await websockets.connect(
            self.URL,
            additional_headers={"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}"},
            max_size=None,
        )
        await self._send(self.start_event())

    async def _send(self, event):
        await self.ws.send(json.dumps(event, ensure_ascii=False))

    async def send_audio(self, pcm):
        await self._send({"type": "session.input_audio.append", "audio": b64(pcm)})

    async def add_note(self, text):
        await self._send({"type": "session.instructions.append", "delegation_id": None, "content": text})

    async def tool_result(self, call, output):
        await self._send({"type": "response.item.create", "item": {
            "type": "function_call_output", "call_id": call["id"], "output": json.dumps(output),
        }})
        await self._send({"type": "response.create"})

    async def close(self):
        if self.ws is None:
            return
        try:
            await self._send({"type": "session.close"})
        except Exception:
            pass
        await self.ws.close()

    async def events(self):
        async for message in self.ws:
            raw = json.loads(message)
            if raw.get("type") == "session.delegation.created":
                # Empty thinking cancels the pending spoken acknowledgement.
                await self._send({"type": "session.thinking.append", "delegation_id": None, "content": ""})
            for event in self.parse(raw):
                yield event

    @staticmethod
    def parse(raw):
        kind = raw.get("type")
        if kind == "session.started":
            return [{"kind": "ready", "session_id": raw.get("session", {}).get("id")}]
        if kind == "session.output_audio.delta":
            return [{"kind": "audio", "pcm": base64.b64decode(raw["delta"])}]
        if kind == "session.input_transcript.delta":
            return [{"kind": "input_text", "text": raw.get("delta", "")}]
        if kind == "session.output_transcript.delta":
            return [{"kind": "output_text", "text": raw.get("delta", "")}]
        if kind == "session.usage.updated":
            return [{"kind": "usage", "usage": raw.get("usage", {})}]
        if kind == "session.closed":
            return [{"kind": "usage", "usage": raw.get("usage") or {}},
                    {"kind": "closed", "reason": raw.get("reason", "")}]
        if kind == "error":
            error = raw.get("error", {})
            return [{"kind": "error", "message": f"{error.get('code')}: {error.get('message')}"}]
        if kind == "response.event":
            # Backend events arrive in an envelope; a finished function item
            # is the only reliable carrier of call_id, name and arguments.
            inner = raw.get("event", {})
            item = inner.get("item") or {}
            if inner.get("type") == "response.output_item.done" and item.get("type") == "function_call":
                return [{"kind": "tool_call", "id": item["call_id"], "name": item["name"],
                         "args": json.loads(item.get("arguments") or "{}")}]
        return []


def gemini_schema(schema):
    """JSON Schema with Gemini's upper-case type names."""
    if isinstance(schema, dict):
        return {key: value.upper() if key == "type" else gemini_schema(value) for key, value in schema.items()}
    if isinstance(schema, list):
        return [gemini_schema(item) for item in schema]
    return schema


class GeminiLive:
    """Gemini Live over the BidiGenerateContent WebSocket. Input is 16 kHz,
    output is 24 kHz and is resampled to 16 kHz here."""

    name = "gemini"
    URL = "wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
    MODEL = os.getenv("LIVE_GEMINI_MODEL", "gemini-4-live")
    # Fixed, so the pre-generated opening (live_openings.py) matches the call.
    VOICE = os.getenv("LIVE_GEMINI_VOICE", "Zephyr")
    LANGUAGE_CODES = {"kn": "kn-IN", "ta": "ta-IN"}

    def __init__(self, lang):
        self.lang = lang
        self.ws = None
        self._resample_state = None

    def setup_event(self):
        return {"setup": {
            "model": f"models/{self.MODEL}",
            "generationConfig": {"responseModalities": ["AUDIO"], "speechConfig": self.speech_config()},
            "systemInstruction": {"parts": [{"text": live_prompts.instructions(self.lang, self.name)}]},
            "tools": [{"functionDeclarations": [
                # With NON_BLOCKING calls the model repeated its whole reply
                # after the tool response in the synthetic replay; a blocking
                # call waits only for our instant result.
                {**tool, "parameters": gemini_schema(tool["parameters"]), "behavior": "BLOCKING"}
                for tool in live_prompts.TOOLS
            ]}],
            "inputAudioTranscription": {},
            "outputAudioTranscription": {},
            # The docs recommend 500-800 ms of silence to end a turn.
            "realtimeInputConfig": {"automaticActivityDetection": {"silenceDurationMs": 700, "prefixPaddingMs": 200}},
        }}

    def speech_config(self):
        return {"languageCode": self.LANGUAGE_CODES[self.lang],
                "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": self.VOICE}}}

    async def connect(self):
        self.ws = await websockets.connect(
            self.URL, additional_headers={"x-goog-api-key": os.environ["GEMINI_API_KEY"]}, max_size=None,
        )
        await self._send(self.setup_event())

    async def _send(self, message):
        await self.ws.send(json.dumps(message, ensure_ascii=False))

    async def send_audio(self, pcm):
        await self._send({"realtimeInput": {"audio": {"data": b64(pcm), "mimeType": f"audio/pcm;rate={RATE}"}}})

    async def add_note(self, text):
        # turnComplete false adds context without starting a model turn.
        await self._send({"clientContent": {"turns": [{"role": "user", "parts": [{"text": text}]}], "turnComplete": False}})

    async def tool_result(self, call, output):
        await self._send({"toolResponse": {"functionResponses": [
            {"id": call["id"], "name": call["name"], "response": output},
        ]}})

    async def close(self):
        if self.ws is not None:
            await self.ws.close()

    async def events(self):
        async for message in self.ws:
            for event in self.parse(json.loads(message)):
                yield event
        yield {"kind": "closed", "reason": f"{self.ws.close_code} {self.ws.close_reason}"}

    def parse(self, raw):
        events = []
        if "setupComplete" in raw:
            events.append({"kind": "ready"})
        content = raw.get("serverContent", {})
        for part in content.get("modelTurn", {}).get("parts", []):
            inline = part.get("inlineData") or {}
            mime = inline.get("mimeType", "")
            if mime.startswith("audio/pcm"):
                rate = int(mime.split("rate=")[1]) if "rate=" in mime else 24000
                events.append({"kind": "audio", "pcm": self.resample(base64.b64decode(inline["data"]), rate)})
        if content.get("interrupted"):
            self._resample_state = None
            events.append({"kind": "interrupted"})
        if content.get("inputTranscription", {}).get("text"):
            events.append({"kind": "input_text", "text": content["inputTranscription"]["text"]})
        if content.get("outputTranscription", {}).get("text"):
            events.append({"kind": "output_text", "text": content["outputTranscription"]["text"]})
        for call in raw.get("toolCall", {}).get("functionCalls", []):
            events.append({"kind": "tool_call", "id": call.get("id"), "name": call.get("name"), "args": call.get("args") or {}})
        if "usageMetadata" in raw:
            events.append({"kind": "usage", "usage": raw["usageMetadata"]})
        if "goAway" in raw:
            events.append({"kind": "error", "message": f"goAway, time left {raw['goAway'].get('timeLeft')}"})
        return events

    def resample(self, pcm, rate):
        if rate == RATE:
            return pcm
        converted, self._resample_state = audioop.ratecv(pcm, 2, 1, rate, RATE, self._resample_state)
        return converted


ENGINES = {"gpt": GptLive, "gemini": GeminiLive}
