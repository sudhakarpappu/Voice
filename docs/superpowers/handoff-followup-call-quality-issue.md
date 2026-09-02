# Handoff: dynamic follow-up questions are live but the call experience is rough

## Where this stands

Repo: `/Users/siva/Vismaye_sudhakar` (Exotel + Sarvam AI STT/TTS + OpenRouter LLM phone-survey IVR, currently Tamil-language, branch `vercel-migration`, HEAD `3e9307e`).

A feature was just built end-to-end (spec → plan → subagent-driven implementation, all reviewed) to let the bot ask one natural LLM-generated follow-up question (max 2 per topic) when a caller's answer to `hours`/`students`/`story` is too vague, instead of a fixed script for those three fields. `name` stays untouched — fully backgrounded, instant, no follow-ups.

Read these first, in order, for full context:
1. `docs/superpowers/specs/2026-08-27-dynamic-followup-questions-design.md` — the design and why
2. `docs/superpowers/plans/2026-08-27-dynamic-followup-questions.md` — the implementation plan (contains the exact intended code and rationale for every piece)
3. `git log --oneline bb4a8cf..HEAD` — the commits that built it, each with a real commit message explaining what and why

The feature works in isolation — a mocked test suite (`tests/test_app_followups.py`, `tests/test_judge_answer.py`) passes, and real test calls confirm follow-up questions do get generated and spoken. **But real phone calls are not going well.** This handoff is about diagnosing and fixing that, not about redesigning the feature from scratch — the mechanism is sound, something in its real-world behavior isn't.

## Symptoms, from the person who placed the calls

> "The journey is not very smooth. The opening itself takes a good 5-10 seconds which feels awkward. Between questions also there is a lot of pause. Then the call cut after the first follow-up question. The overall experience is not all that great."

> (On a later call, after answering a second follow-up) "The whole money saver doesn't make sense — I answered the second follow-up as 3, then it cut off."

> (Opening a second/third call) "opening was slightly better but still takes 3-5 [seconds]"

So: slow opening, slow pacing between turns, and at least one call that ended abruptly despite the caller answering.

## Raw logs from the most recent test calls

Pulled via `vercel logs <deployment-url> --json` (structured JSON, not the CLI's `--expand` text view — that view visually groups logs in a way that is NOT reliable chronological order; the JSON `logs` array per request is closer to real order but **still not fully trustworthy** — see the Known Unknowns section below). Three consecutive requests, oldest first:

```
=== request c69l8  ts=1787966251274 ===
[SYSTEM] Call line handshaked from Exotel!
[SYSTEM] Channel Active. Verified ID: 63e087b734f8cdc88e8dfdc9db891a8t
HTTP Request: POST https://api.sarvam.ai/text-to-speech "HTTP/1.1 200 OK"
HTTP Request: POST https://api.sarvam.ai/text-to-speech "HTTP/1.1 200 OK"
[BOT TTS] Outbound Speech: வணக்கம்! உங்க பேரு என்ன?
[SYSTEM] Call hung up by user for session 63e087b734f8cdc88e8dfdc9db891a8t

=== request wr6qv  ts=1787966266947 (~16s after c69l8) ===
[SYSTEM] Call line handshaked from Exotel!
[SYSTEM] Channel Active. Verified ID: 7adc5d84eb0de5095fa6e1c049641a8t
HTTP Request: POST https://api.sarvam.ai/text-to-speech "HTTP/1.1 200 OK"
[BOT TTS] Outbound Speech: வணக்கம்! உங்க பேரு என்ன?
[MONEY SAVER] Session 7adc5d84eb0de5095fa6e1c049641a8t went idle. Terminating connection leg.
[SYSTEM] Connection closed by remote host.

=== request tj9nm  ts=1787966539027 (~4.5min after wr6qv) -- the interesting one ===
[SYSTEM] Call line handshaked from Exotel!
[SYSTEM] Channel Active. Verified ID: f5474e47274dc377ab6bcf1eff961a8t
HTTP Request: POST https://api.sarvam.ai/text-to-speech "HTTP/1.1 200 OK"
[BOT TTS] Outbound Speech: வணக்கம்! உங்க பேரு என்ன?
[SYSTEM] Phrase break boundary reached. Processing Question index: 0
HTTP Request: POST https://api.sarvam.ai/speech-to-text "HTTP/1.1 200 OK"
[RAW TRANSCRIPTION]: சிவா.
HTTP Request: POST https://openrouter.ai/api/v1/chat/completions "HTTP/1.1 200 OK"
HTTP Request: POST https://api.sarvam.ai/text-to-speech "HTTP/1.1 200 OK"
[BOT TTS] Outbound Speech: சூப்பர்! இந்த வாரம் நீங்க எத்தனை மணி நேரம் கிளாஸ் எடுத்தீங்க?
[AI ERROR] OpenRouter extraction execution failed: Expecting value: line 1 column 1 (char 0)
HTTP Request: POST https://api.sarvam.ai/speech-to-text "HTTP/1.1 200 OK"
[RAW TRANSCRIPTION]: ஐ டோன்ட் ரிமெம்பர் ஐ நியாம்பர்
[SYSTEM] Phrase break boundary reached. Processing Question index: 1
HTTP Request: POST https://api.sarvam.ai/text-to-speech "HTTP/1.1 200 OK"
[BOT TTS] Outbound Speech: நீங்கள் எத்தனை மாணவர்களுக்கு போதிக்கிறீர்கள்?
[SYSTEM] Phrase break boundary reached. Processing Question index: 2
HTTP Request: POST https://api.sarvam.ai/speech-to-text "HTTP/1.1 200 OK"
[RAW TRANSCRIPTION]: சரி சரி ஆமாம்
-> Mapped Weekly Hours: 0
[DATABASE] Saved transaction data for session f5474e47274dc377ab6bcf1eff961a8t
HTTP Request: POST https://openrouter.ai/api/v1/chat/completions "HTTP/1.1 200 OK"
HTTP Request: POST https://openrouter.ai/api/v1/chat/completions "HTTP/1.1 200 OK"
HTTP Request: POST https://api.sarvam.ai/text-to-speech "HTTP/1.1 200 OK"
[BOT TTS] Outbound Speech: நன்றி. உங்க மாணவங்களோட வாழ்க்கையில நடந்த ஒரு நல்ல சம்பவத்த சுருக்கமா சொல்றீங்களா?
HTTP Request: POST https://openrouter.ai/api/v1/chat/completions "HTTP/1.1 200 OK"
[AI ERROR] judge_answer failed for field 'hours': Expecting value: line 1 column 1 (char 0)
HTTP Request: POST https://openrouter.ai/api/v1/chat/completions "HTTP/1.1 200 OK"
HTTP Request: POST https://api.sarvam.ai/text-to-speech "HTTP/1.1 200 OK"
[BOT TTS] Outbound Speech: நல்லது! உங்க கிட்ட மொத்தம் எத்தனை மாணவங்க படிக்குறாங்க?
[SYSTEM] Phrase break boundary reached. Processing Question index: 2
HTTP Request: POST https://api.sarvam.ai/speech-to-text "HTTP/1.1 200 OK"
[RAW TRANSCRIPTION]: வா, நீங்க சொல்லுங்க.
HTTP Request: POST https://api.sarvam.ai/text-to-speech "HTTP/1.1 200 OK"
[BOT TTS] Outbound Speech: சரி, மொத்தம் எத்தனை மாணவர்கள் படிக்கிறாங்க?
HTTP Request: POST https://openrouter.ai/api/v1/chat/completions "HTTP/1.1 200 OK"
[SYSTEM] Phrase break boundary reached. Processing Question index: 2
HTTP Request: POST https://api.sarvam.ai/speech-to-text "HTTP/1.1 200 OK"
[RAW TRANSCRIPTION]: பண்டு பேர்.
HTTP Request: POST https://openrouter.ai/api/v1/chat/completions "HTTP/1.1 200 OK"
-> Mapped Students Count: 0
[DATABASE] Saved transaction data for session f5474e47274dc377ab6bcf1eff961a8t
[SYSTEM] Phrase break boundary reached. Processing Question index: 3
HTTP Request: POST https://api.sarvam.ai/speech-to-text "HTTP/1.1 200 OK"
[RAW TRANSCRIPTION]: 12 பந்தண்டு
HTTP Request: POST https://openrouter.ai/api/v1/chat/completions "HTTP/1.1 200 OK"
(log capture ends here -- call may have continued or ended after this)
```

An earlier call (session `e6b38501...`, deployment same as above, roughly 12 minutes before `c69l8`) is the clean example of the money-saver cutting a call that was otherwise working correctly:

```
[BOT TTS] Outbound Speech: வணக்கம்! உங்க பேரு என்ன?
[SYSTEM] Phrase break boundary reached. Processing Question index: 0
[RAW TRANSCRIPTION]: சிவா.
[BOT TTS] Outbound Speech: சூப்பர்! இந்த வாரம் நீங்க எத்தனை மணி நேரம் கிளாஸ் எடுத்தீங்க?   <- fixed hours question, correct
-> Mapped Name: Siva (சிவா)
[SYSTEM] Phrase break boundary reached. Processing Question index: 1
[RAW TRANSCRIPTION]: ஞாபகம் இல்லை, நாட் ஷுயர்.                                          <- caller: "I don't remember, not sure"
[BOT TTS] Outbound Speech: சரி, ஏறத்தாழ எத்தனை மணி நேரம் நடத்தினீர்கள்?                    <- follow-up, correctly on-topic and natural
[MONEY SAVER] Session e6b38501780d0ba9a93c7de5db5c1a8t went idle. Terminating connection leg.
[SYSTEM] Connection closed by remote host.
```

## What I'm fairly confident about

1. **`call_timeout_monitor`'s 14-second idle threshold is too tight for this feature.** (`app.py`, function `call_timeout_monitor`, condition `if not state["user_started_speaking"] and (current_time - state["last_activity_time"]) >= 14.0`.) It was tuned when every question was instant and scripted. Eligible-field turns now involve real, sequential network round trips (Sarvam STT → OpenRouter judge_answer → Sarvam TTS for the follow-up), and the caller is hearing an unscripted question for the first time, which plausibly needs an extra beat to process before responding. The clean `e6b38501` trace above shows this killing an otherwise-correct call right after a follow-up was spoken, with no further caller turn logged at all. This is a real, reproducible cause of at least one dropped call. Fixing it (raise the threshold, and/or don't apply the same countdown right after a follow-up specifically) is close to a known-good fix, just needs doing + verifying it doesn't regress the original "hang up on truly abandoned calls" cost-saving purpose (it's literally named for that — a real trade-off, was flagged to the human partner and they're aware).

2. **OpenRouter's `openrouter/free` tier intermittently returns HTTP 200 with an empty body**, which our code's JSON parsing then fails on (`Expecting value: line 1 column 1 (char 0)`). This happens in `ai_engine.normalize_and_extract_data` (silently drops that field's extracted data — `extract_and_save` in `app.py` just no-ops when `extracted_data` is `None`, so e.g. the caller's name failed to save in the `tj9nm` call above) and in `ai_engine.judge_answer` (fails open by design — `Task 1`'s contract — so this one is at least handled gracefully, just costs a wasted round trip). This tier's reliability was already flagged as a known risk earlier in the project's history (see the design spec's Error Handling section), but it's now visibly affecting real calls, not just theoretical. Whether to invest in retries, a paid tier, or just accept the data-loss risk is a call worth surfacing to the human partner (cost implications), but at minimum: check whether `normalize_and_extract_data`'s failure mode should be handled more gracefully than silently not saving that field.

3. **Sarvam STT is called with a hardcoded `language_code="ta-IN"` for every turn** (`SARVAM_LANG_CODE`, threaded through from `app.py`'s `LANGUAGES` config, set via `ACTIVE_LANGUAGE`/`SURVAY_LANGUAGE` env var). When the caller code-switches into English mid-call (very common in India, and visible in the transcripts above — `"ஐ டோன்ட் ரிமெம்பர் ஐ நியாம்பர்"` is a phonetic Tamil-script mangling of "I don't remember..."), forcing the Tamil language code produces garbage transcriptions. This predates the follow-up feature (introduced in commit `bb4a8cf`) but now matters more: `judge_answer` reads these transcripts to decide whether/how to follow up, so garbage in very plausibly produces confused or off-topic follow-up behavior. Worth investigating whether Sarvam's `saaras:v3` model handles code-switched/mixed-language audio better with `language_code=None` (auto-detect) instead of a pinned code, or some other approach — this is a real, unexplored trade-off, not yet a settled decision either way.

4. **Opening-question latency (several seconds before the greeting plays) is most likely a Vercel Fluid Compute cold-start artifact** — `[DATABASE] Postgres tables initialized successfully.` only runs once per fresh function instance (FastAPI lifespan startup), and the deployment being tested against was freshly created this session, so early calls are disproportionately likely to hit a cold instance (new Python process, first asyncpg pool connection to Neon). This is **not yet confirmed** — it needs testing multiple calls in quick succession against the same already-warm deployment to see if the delay drops to near-zero on the 2nd/3rd call. If it doesn't drop, this theory is wrong and something else is going on (e.g. the two TTS calls in the `start` handler — filler-cache warm-up is backgrounded so shouldn't block, but worth double-checking it's genuinely not on the critical path — or Sarvam TTS latency itself being highly variable).

## Known unknowns — please investigate, don't assume my read is right

5. **The `tj9nm` call above looks genuinely confused, and I could not fully reconstruct why from these logs.** Specific oddities:
   - `[SYSTEM] Phrase break boundary reached. Processing Question index: 1` appears to follow the STT/transcription line in the log, but in the code, that print statement fires at the *start* of turn processing, before STT runs — so either (a) Vercel's log delivery reorders concurrent async output and this line's true position is earlier than shown, or (b) something about the actual execution order differs from my mental model of the code. I could not distinguish between these from the log alone.
   - A follow-up-shaped question — `"நீங்கள் எத்தனை மாணவர்களுக்கு போதிக்கிறீர்கள்?"` ("how many students do you teach?") — appears to be spoken where an *hours* follow-up was expected (right after the garbled hours answer). This could be: a genuine LLM mistake (`judge_answer` given a garbled/nonsense transcript hallucinating the wrong topic — plausible "garbage in, garbage out" given point 3 above), a code-level bug in how `current_field`/`FOLLOWUP_TOPICS` gets threaded through, or another log-ordering artifact. **Needs a definitive answer**, not a guess.
   - `Processing Question index: 2` appears three separate times in this one call. Could be legitimate (multiple follow-up rounds on `students`, since `current_q_index` intentionally does not advance during follow-ups — see the plan's Task 3 section on this), or could indicate the index/state machine isn't behaving as designed. Cross-check against `app.py`'s actual turn-handling logic (search for `FOLLOWUP_ELIGIBLE_FIELDS`, `current_q_index`, `followup_count`, `topic_transcripts` — all in the single `elif event_type == "media"` branch of `exotel_voice_handler`) rather than trusting my trace.

   **Recommendation:** before spending more time reading Vercel's log output (which has demonstrated unreliable ordering for concurrent asyncio prints), consider adding a monotonic per-call sequence number and/or the current `field`/`current_q_index`/`followup_count` to every relevant print statement, so a call's true event order can be reconstructed unambiguously regardless of log delivery quirks. That instrumentation would make the rest of this debugging much faster and more certain.

## Relevant code map

- `app.py` — the whole call handler. `exotel_voice_handler` (the `@app.websocket("/ws")` function) is the main loop; the turn-processing logic (including the follow-up state machine) lives in its `elif event_type == "media"` branch. `call_timeout_monitor` is the money-saver. `advance_to_next_topic` moves between questions. `LANGUAGES`/`ACTIVE_LANGUAGE`/`SARVAM_LANG_CODE` control language selection (currently Tamil).
- `ai_engine.py` — all Sarvam/OpenRouter calls: `speech_to_text`, `text_to_speech`, `normalize_and_extract_data` (structured extraction into DB fields, backgrounded), `judge_answer` (the new follow-up-decision function, Task 1 of the plan).
- `audio_utils.py` — VAD (voice activity detection) and audio format conversion. Untouched by the follow-up feature; not a suspect unless ruled back in.
- `database.py` — Postgres (Neon) via asyncpg. `add_call_turn` (per-turn raw transcript log), `save_teacher_data` (structured per-topic save).
- `docs/superpowers/plans/2026-08-27-dynamic-followup-questions.md` — has the *intended* exact code for everything Task 3 touched, useful for comparing against what's actually in `app.py` now if something looks off.
- Deployment: Vercel project `ivr-voice-assistant` (linked via `.vercel/project.json`), currently deployed as a **Preview** (Deployment Protection/Vercel Authentication is turned OFF on this project so Exotel — an unauthenticated external caller — can reach it; this needs to stay off for testing, or a "Protection Bypass for Automation" secret needs wiring through Exotel's URL config with `?x-vercel-protection-bypass=...` if it gets re-enabled — the bypass mechanism was found NOT to work for the actual WebSocket upgrade handshake, only plain HTTP, so don't rely on it for this connection specifically). `vercel logs <deployment-url> --json` gives structured logs; `vercel deploy --yes` creates a new preview.

## What's being asked of you

1. Get a real, evidence-based (not guessed) explanation for the `tj9nm` call's apparent topic/index confusion — instrument if needed, don't just theorize from these logs.
2. Fix the `call_timeout_monitor` timeout so it doesn't kill calls that are actually progressing normally, without defeating its cost-saving purpose for genuinely abandoned calls.
3. Decide what to do about `openrouter/free`'s intermittent empty-response failures — at minimum make `normalize_and_extract_data`'s failure less silent/lossy if that's cheap; a model/tier change is a cost decision, flag it rather than deciding unilaterally.
4. Confirm or rule out the cold-start theory for opening latency, and fix or de-prioritize accordingly.
5. Investigate whether pinning STT to `ta-IN` is actively hurting transcript quality on code-switched (Tamil+English) speech, and whether that's fixable without breaking pure-Tamil recognition.

Test by deploying a preview and placing real calls (the human partner will do this — ask them to test and report back, they've been doing this throughout). Don't consider this done until a real call goes through the full flow (name → hours with a follow-up → students → story) without an unexpected drop, and the pacing feels acceptable to the person testing it.
