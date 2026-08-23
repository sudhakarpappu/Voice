# Migrate IVR Voice Assistant from local ngrok tunnel to Vercel hosting

## Context

The app (`app.py`) currently runs as a local Python process (`websockets.serve()` binding to port 5001) tunneled through ngrok so Exotel can reach it. That works for testing but requires keeping a laptop process + ngrok tunnel alive, and the public URL changes every restart. The goal is a permanent, hosted `wss://` URL on Vercel so someone else can test the app without anything running locally.

Confirmed via Vercel's current docs (fetched live, dated 2026-07-22/24) that this is genuinely supported:
- Vercel's Python runtime auto-detects a FastAPI `app` object in `app.py` and deploys it as a Vercel Function.
- FastAPI's native `@app.websocket(...)` works on Vercel with no Vercel-specific upgrade API — just add a WebSocket-capable ASGI server dependency (`uvicorn[standard]`).
- A WebSocket connection is pinned to one Function instance for its lifetime (Fluid Compute), so per-call in-memory state (like the existing `session_states` dict) is safe to keep as-is — no Redis needed for this use case.
- **Constraint**: the local SQLite file (`teachers_feedback.db`) will NOT reliably work — each call may land on a different, ephemeral Function instance, so writes to a local file won't persist or accumulate across calls. This must move to a real hosted database.

This is why the migration touches four things: the WebSocket server framework, the database layer, deployment config, and the Exotel-facing URL — not just "deploy the existing script."

## Approach

### 1. Rewrite `app.py` as a FastAPI ASGI app
Replace `websockets.serve()` + `asyncio.run(main())` with:
```python
import fastapi
app = fastapi.FastAPI()

@app.websocket("/ws")
async def exotel_voice_handler(websocket: fastapi.WebSocket):
    await websocket.accept()
    ...
```
- Keep all existing business logic as-is: `QUESTIONS`, `session_states`, `speak_to_phone`, `call_timeout_monitor`, `extract_and_save`, and the start/media/stop event handling loop — only the transport calls change:
  - `async for message in websocket` → `while True: message = await websocket.receive_text()`
  - `await websocket.send(json.dumps(...))` → `await websocket.send_text(json.dumps(...))`
  - `except websockets.exceptions.ConnectionClosed` → `except fastapi.WebSocketDisconnect`
- Keep a `if __name__ == "__main__": uvicorn.run(app, host="0.0.0.0", port=5001)` block so local testing still works exactly like today.
- The Exotel-facing WebSocket path will be `/ws`, so the final Exotel URL becomes `wss://<project>.vercel.app/ws`.

### 2. Rewrite `database.py` to use Postgres instead of SQLite
- Provision Postgres via **Vercel Marketplace → Neon** (native integration; auto-injects `DATABASE_URL` into the project's env vars — no manual connection-string wrangling).
- Swap `sqlite3` for `asyncpg` (async, non-blocking — consistent with the earlier fix where blocking calls were moved off the event loop). Table schema is the same shape as today's `feedback` table, translated to Postgres syntax (`SERIAL PRIMARY KEY`, `INSERT ... ON CONFLICT (stream_sid) DO NOTHING` in place of `INSERT OR IGNORE`).
- `init_db()` and `save_teacher_data()` become `async def`; call sites in `app.py` get `await`ed. `init_db()` runs once at FastAPI startup via an `@app.on_event("startup")` hook (replaces the old `main()` call).

### 3. Add deployment config
- `.python-version` file containing `3.12` — pins the Python version so the standard-library `audioop` module (which `pydub` depends on) is still present. (`audioop` was removed from Python 3.13+; Vercel's default is 3.12, but pinning explicitly avoids drift.)
- Add `fastapi`, `uvicorn[standard]`, and `asyncpg` to `requirements.txt`; drop `websockets` (no longer used directly — FastAPI/uvicorn handle the WebSocket protocol).
- No `vercel.json` needed for a first pass — default 300s Function duration (Hobby plan) comfortably covers a ~1-2 minute call flow.

### 4. Environment variables
Set in the Vercel dashboard (or via `vercel env add`), not committed:
- `SARVAM_KEY`
- `OPENROUTER_API_KEY`
- `DATABASE_URL` (auto-added when Neon Postgres is provisioned via Marketplace)

### 5. Deploy and re-point Exotel
- Deploy a preview first (`vercel`), smoke-test the WebSocket endpoint against the preview URL using the same start-event simulation script used earlier, and confirm a row lands in Postgres.
- Promote to production (`vercel --prod`).
- Update the Exotel Voicebot Applet URL from the ngrok tunnel to `wss://<project>.vercel.app/ws`.
- Place a real test call end-to-end, confirm the row in Postgres.
- Stop the local `app.py` and `ngrok` background processes — no longer needed once Vercel is live.

## Known risk (called out, not pre-solved)
`pydub`'s `AudioSegment.from_file(..., format="wav")` (used in `text_to_speech`) can technically shell out to `ffmpeg` for some codecs. Since Sarvam returns standard PCM WAV and the VAD path already constructs `AudioSegment` from raw bytes directly (no ffmpeg involved there), this is expected to work without ffmpeg — but it's unverified on Vercel's build image specifically. This will be caught immediately by the preview smoke test in step 5; if it fails, the fallback is parsing the WAV with Python's stdlib `wave` module instead of `pydub.from_file` for that one call site (small, isolated fix, not a redesign).

## Files touched
- `app.py` — FastAPI rewrite (transport layer only; business logic unchanged)
- `database.py` — SQLite → Postgres (`asyncpg`)
- `requirements.txt` — add `fastapi`, `uvicorn[standard]`, `asyncpg`; remove `websockets`
- `.python-version` — new file, pins `3.12`
- `ai_engine.py`, `audio_utils.py` — no changes (already framework-agnostic)

## Verification
1. Local: `uvicorn app:app --host 0.0.0.0 --port 5001`, run the existing WS test-client script (start event → expect 5 media chunks back), confirm no ffmpeg/import errors.
2. Preview deploy: `vercel`, repeat the same test-client script against `wss://<preview>.vercel.app/ws`.
3. Confirm Postgres write via `psql "$DATABASE_URL" -c "select * from feedback"` (or a one-off Python script) after the simulated call.
4. Production deploy: `vercel --prod`.
5. Update Exotel Voicebot Applet to the production `wss://` URL, place a real phone call, confirm DB row and check for the same "long pause" / language behavior already validated.
6. Kill local `app.py` + `ngrok` processes once production is confirmed working.
