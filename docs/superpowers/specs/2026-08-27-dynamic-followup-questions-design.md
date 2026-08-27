# Dynamic follow-up questions

## Context

The call flow currently asks four fixed questions (`name`, `hours`, `students`, `story` in `app.py`'s `QUESTIONS` list) and reads them verbatim regardless of what the caller says. This was originally planned to become fully dynamic; two prior sessions removed the STT-gated pause from the fixed flow and added Tamil/Kannada language switching, both explicitly designed to not assume the question set stays static.

The gap this closes: answers to `hours`, `students`, and `story` are often too short or vague to be useful ("not sure, a few", "it was good") and today the bot just moves on. The goal is a natural, LLM-generated follow-up when an answer warrants probing, without regressing the latency work already done for the fixed questions.

## Scope

- Adaptive follow-ups on existing topics, not a fully open-ended conversation and not dynamic reordering of the four topics.
- Eligible topics: `hours`, `students`, `story`. `name` is excluded — a name answer has nothing to meaningfully probe.
- Max 2 follow-ups per topic, enforced in code (not just requested via prompt).
- A judgment call decides per-answer whether a follow-up is warranted; it isn't unconditional and it isn't rule-based.
- Follow-up turns are allowed to have a short pause (a few seconds — one STT call + one LLM judgment call, nothing like the original 10-15s issue). The full streaming STT/TTS pipeline discussed in an earlier session is explicitly deferred; this design should not block on it or assume it exists.
- `name`'s turn-handling is completely unaffected — it keeps today's fully backgrounded, non-blocking path.

## Architecture

### New function: `ai_engine.judge_answer(field, transcript, followup_count, language_code)`

Same shape and calling convention as the existing `normalize_and_extract_data`: a per-field prompt (built only for `hours`/`students`/`story`), sent to OpenRouter via the existing `openrouter_client`, parsed as JSON. It is a single structured-output call, not an agent — no tool use, no multi-step loop.

Returns `{"needs_followup": bool, "followup_text": str | None}`. `followup_text`, when present, must be phrased naturally in the survey's active spoken language (`SARVAM_LANG_CODE`, from the existing `LANGUAGES` config) — the LLM produces it directly since a fixed follow-up phrase can't be pre-written for arbitrary caller answers.

On any failure (network error, malformed JSON), it follows the existing `normalize_and_extract_data` pattern: catch, print `[AI ERROR]`, return `None`.

### Session state additions (`app.py`, per-call `session_states[stream_sid]`)

Two new fields, alongside the existing `current_q_index`:

- `followup_count` (int, starts at 0) — resets to 0 whenever the topic advances.
- `topic_transcripts` (list[str], starts empty) — accumulates every transcript belonging to the *current* topic (the initial answer plus any follow-up answers); cleared whenever the topic advances.

### Turn-handling branch on eligibility

`name` keeps today's path exactly as-is: STT/DB-write/extraction backgrounded via `transcribe_and_save`, next question spoken immediately, no waiting.

`hours` / `students` / `story` take a new, intentionally-blocking path:

1. VAD fires "finished." Audio buffer is snapshotted and cleared, same as today.
2. `speech_to_text()` is *awaited* (not backgrounded).
3. If the transcript is empty/near-empty (`len(text.strip()) <= 1`, same threshold used elsewhere): skip `judge_answer` entirely, don't touch `followup_count` or `topic_transcripts`, clear the buffer, and re-listen for the same question. This is the one place a "re-prompt on empty transcript" behavior returns — it's safe here specifically because this path already pays the STT-wait cost by choice.
4. Otherwise: append the transcript to `topic_transcripts`, log it to `call_turns` via `database.add_call_turn` (awaited inline — a Postgres write here is a few ms, not worth a separate background task). The `question_text` passed is whichever text was actually spoken immediately before this answer — the fixed question text for the first answer in a topic, or the most recent `followup_text` for a follow-up answer — so state needs to track "last spoken text," not just reuse `QUESTIONS[current_q_index]["text"]` unconditionally. `turn_index` stays `current_q_index` for every turn in the topic, including follow-ups; multiple rows intentionally sharing one `turn_index` is fine since `call_turns` has no uniqueness constraint on it, and `question_text` is what distinguishes them.
5. Await `judge_answer(field, " ".join(topic_transcripts), followup_count, SARVAM_LANG_CODE)` — the same space-joined form used for the final extraction in step 8, so `judge_answer` is always judging the same combined text that will eventually be extracted from.
6. If the call failed (`None`) or returned `needs_followup: false` or missing/empty `followup_text`: treat as "topic resolved" — fail open in every one of these cases, never fail stuck.
7. If `needs_followup: true`, `followup_text` is non-empty, AND `followup_count < 2`: speak `followup_text` (existing `speak_to_phone`), increment `followup_count`, clear the audio buffer, reset `is_processing_api`/`user_started_speaking`, do **not** advance `current_q_index`, loop back to listening.
8. Otherwise (topic resolved, by any of the paths in step 6 or hitting the cap in step 7): join `topic_transcripts` the same way as step 5 (`" ".join(...)`), advance `current_q_index` (existing logic, including the existing "is this the last question" check for the closing message), speak the next question via the existing fast/unblocked path, kick off the *existing* `extract_and_save` as a background task using the joined transcript, then reset `followup_count = 0` and `topic_transcripts = []`.

### No database schema changes

`call_turns` already logs one row per turn keyed by `field`, not by question identity, so multiple follow-up turns under the same field need no schema change. `feedback` is still written once per topic by the unmodified `extract_and_save`, just now from richer combined text instead of a single line.

## Error handling

- **Empty/near-empty STT transcript** on an eligible turn: re-listen for the same question without counting it as a follow-up (see step 3 above) — the one deliberately-reintroduced piece of "wait for a real answer" behavior, scoped to a path that already accepts a short pause.
- **`judge_answer` fails or returns malformed output** (including `needs_followup: true` with no usable `followup_text`): fail open, treated as "topic resolved," never blocks the call.
- **Follow-up cap is enforced in `app.py` code** (`followup_count < 2`), not left to the LLM's own judgment — even a misbehaving prompt that always says "follow up" cannot produce a runaway loop.
- **TTS failure on a follow-up** inherits the existing, pre-existing gap: `text_to_speech` returns `None`, nothing is sent, the caller waits on a question they never heard. Not new to this feature and out of scope to fix here.
- **No explicit request timeouts** on `speech_to_text` or `judge_answer` today (SDK defaults apply, ~60s). Pre-existing characteristic of the extraction call too, just newly on a blocking path. Flagged as a known limitation, not solved in this design — a separable hardening task if it proves to matter in practice.

## Testing

1. **Direct prompt sanity check** (no phone, no websocket): call `ai_engine.judge_answer()` against a handful of hand-picked sample transcripts per eligible field (clear / vague / borderline answers), to validate judgment quality and that `followup_text` comes back naturally phrased in the active language. This is the only layer that can actually assess LLM judgment quality; the layers below only check that the state machine reacts correctly to whatever `judge_answer` returns.
2. **Mocked integration test**, extending the existing mocked-websocket harness pattern (fakes `ai_engine`/`database`, drives the real `exotel_voice_handler`):
   - Eligible field, `judge_answer` mocked to return `needs_followup: true` then `false` — assert the topic doesn't advance after the first answer, does after the second, the extraction call receives both transcripts joined, and the second `add_call_turn` call logs the follow-up text as `question_text`, not the original fixed question.
   - `judge_answer` mocked to always return `true` — assert it still advances after exactly 2 follow-ups.
   - STT mocked to return `""` once — assert re-listen without incrementing `followup_count`.
   - `name` field — assert `judge_answer` is never called and the fast path is untouched.
   - `judge_answer` mocked to raise or return `None` — assert fail-open behavior.
3. **Real preview call**: deploy a preview, place a real Exotel call, verify via Vercel logs. Last step, after the cheaper layers above have caught the obvious bugs.
