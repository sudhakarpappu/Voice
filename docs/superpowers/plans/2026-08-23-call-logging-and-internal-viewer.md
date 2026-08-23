# Call Logging Schema + Internal Log Viewer Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every Exotel call — answered, abandoned, or dropped — gets a durable record of when it happened and what was said, viewable by internal users in a password-gated web UI.

**Architecture:** The existing Python/FastAPI backend (`app.py`) gains two new Postgres tables (`calls`, `call_turns`) and writes to them at each stage of a call's lifecycle (start, each answered question, end). A new, separately-deployed Next.js app (`web/`) reads directly from the same Neon Postgres database (no new backend API) to render an internal-only log viewer behind a shared-password gate.

**Tech Stack:** Python 3.12 / FastAPI / asyncpg (existing backend, extended). Next.js 15 (App Router) + TypeScript + Tailwind CSS + shadcn/ui + `@neondatabase/serverless` (new `web/` project, own Vercel deployment).

## Global Constraints

- The existing `feedback` table (name/hours/students/story) is NOT touched by this plan — it stays the clean "content" table for future funder-facing work (a separate, later plan).
- `calls`/`call_turns` are purely additive tables; no existing table is renamed or dropped.
- The `web/` app is a fully separate Vercel project from the Python backend (its own deploy, own domain) — it must never need the Python backend's Exotel/Sarvam/OpenRouter credentials, only `DATABASE_URL` (read-only usage) and its own `INTERNAL_PASSWORD`.
- No automated test framework exists in this repo today (verification has been manual/scripted throughout this project) — this plan follows that established pattern: each backend task is verified with a small throwaway Python script against a real (local or Neon) Postgres, and each frontend task is verified by loading the page and checking rendered output, rather than introducing pytest/jest from scratch.
- This plan does not include: the funder-facing `/impact/*` pages or aggregate dashboard, the Teacher/Center directory, or outbound calling. Those are separate follow-up plans that depend on this one.

---

## File Structure

**Backend (modified, existing repo root):**
- `database.py` — add `create_call`, `add_call_turn`, `finish_call` functions; extend `init_db()` to create `calls` and `call_turns` tables.
- `app.py` — call the new functions at the right points in `exotel_voice_handler`; track a `call_status` value through the handler's lifecycle.

**Frontend (new `web/` directory, its own Vercel project):**
- `web/package.json`, `web/tsconfig.json`, `web/next.config.ts`, `web/tailwind.config.ts` — standard Next.js + Tailwind scaffold.
- `web/lib/db.ts` — Neon serverless Postgres client, read-only query helpers.
- `web/middleware.ts` — password gate for everything under `/internal`.
- `web/app/internal/login/page.tsx` — password entry form, sets a signed cookie.
- `web/app/internal/calls/page.tsx` — list of calls (server component, queries `calls` + `feedback`).
- `web/app/internal/calls/[streamSid]/page.tsx` — one call's detail: its `call_turns` transcript + its `feedback` row if present.
- `web/app/globals.css`, `web/app/layout.tsx` — shell/theme.

---

### Task 1: Add `calls` and `call_turns` tables and write-path functions to `database.py`

**Files:**
- Modify: `database.py`

**Interfaces:**
- Produces: `async def create_call(stream_sid: str) -> None`, `async def add_call_turn(stream_sid: str, turn_index: int, field: str, question_text: str, raw_transcript: str) -> None`, `async def finish_call(stream_sid: str, status: str) -> None` — all consumed by `app.py` in Task 2.

- [ ] **Step 1: Read the current file to confirm exact contents before editing**

Run: `cat database.py`

The file currently ends with `get_pool()`, `init_db()` (creates only `feedback`), and `save_teacher_data()`. Confirm nothing else has changed since this plan was written.

- [ ] **Step 2: Extend `init_db()` to also create `calls` and `call_turns`**

Replace the existing `init_db()` function body with:

```python
async def init_db():
    """Creates the feedback, calls, and call_turns tables if they don't exist yet"""
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute('''
            CREATE TABLE IF NOT EXISTS feedback (
                id SERIAL PRIMARY KEY,
                stream_sid TEXT UNIQUE,
                name_tamil TEXT,
                name_english TEXT,
                hours_taught INTEGER,
                students_count INTEGER,
                impact_story TEXT,
                timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        await conn.execute('''
            CREATE TABLE IF NOT EXISTS calls (
                id SERIAL PRIMARY KEY,
                stream_sid TEXT UNIQUE NOT NULL,
                status TEXT NOT NULL DEFAULT 'in_progress',
                started_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                ended_at TIMESTAMP
            )
        ''')
        await conn.execute('''
            CREATE TABLE IF NOT EXISTS call_turns (
                id SERIAL PRIMARY KEY,
                stream_sid TEXT NOT NULL REFERENCES calls(stream_sid),
                turn_index INTEGER NOT NULL,
                field TEXT NOT NULL,
                question_text TEXT NOT NULL,
                raw_transcript TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
    print("[DATABASE] Postgres tables initialized successfully.")
```

- [ ] **Step 3: Add the three new write functions**

Add these functions after `init_db()` and before `save_teacher_data()`:

```python
async def create_call(stream_sid):
    """Registers a call the moment it starts, so abandoned calls are still logged"""
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO calls (stream_sid, status) VALUES ($1, 'in_progress') ON CONFLICT (stream_sid) DO NOTHING",
            stream_sid,
        )

async def add_call_turn(stream_sid, turn_index, field, question_text, raw_transcript):
    """Records one asked-question/answered-transcript pair for the internal log"""
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO call_turns (stream_sid, turn_index, field, question_text, raw_transcript) "
            "VALUES ($1, $2, $3, $4, $5)",
            stream_sid, turn_index, field, question_text, raw_transcript,
        )

async def finish_call(stream_sid, status):
    """Marks a call's final outcome when the connection ends"""
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE calls SET status = $1, ended_at = CURRENT_TIMESTAMP WHERE stream_sid = $2",
            status, stream_sid,
        )
```

- [ ] **Step 4: Verify against a throwaway local Postgres**

This repo has no local Postgres running by default. Spin up a temporary instance the same way used earlier in this project:

```bash
mkdir -p /tmp/pgsock_planverify
initdb -D /tmp/pg_plan_verify_data -U "$(whoami)" --auth=trust
pg_ctl -D /tmp/pg_plan_verify_data -o "-p 55433 -k /tmp/pgsock_planverify" -l /tmp/pg_plan_verify.log start
createdb -h localhost -p 55433 -U "$(whoami)" plantest
```

Then run:

```bash
DATABASE_URL="postgresql://$(whoami)@localhost:55433/plantest" python -c "
import asyncio
import database

async def test():
    await database.init_db()
    await database.create_call('TEST_SID_1')
    await database.add_call_turn('TEST_SID_1', 0, 'name', 'Whats your name?', 'Shiva')
    await database.finish_call('TEST_SID_1', 'completed')

    pool = await database.get_pool()
    async with pool.acquire() as conn:
        call = await conn.fetchrow('SELECT * FROM calls WHERE stream_sid = \$1', 'TEST_SID_1')
        turn = await conn.fetchrow('SELECT * FROM call_turns WHERE stream_sid = \$1', 'TEST_SID_1')
        print(dict(call))
        print(dict(turn))

asyncio.run(test())
"
```

Expected: prints a `calls` row with `status='completed'` and a non-null `ended_at`, and one `call_turns` row with the inserted fields. If it errors, fix `database.py` before continuing.

- [ ] **Step 5: Tear down the throwaway Postgres**

```bash
pg_ctl -D /tmp/pg_plan_verify_data stop -m fast
```

- [ ] **Step 6: Commit**

```bash
git add database.py
git commit -m "Add calls and call_turns tables for internal call logging"
```

---

### Task 2: Wire `app.py` to write call lifecycle events

**Files:**
- Modify: `app.py`

**Interfaces:**
- Consumes: `database.create_call(stream_sid)`, `database.add_call_turn(stream_sid, turn_index, field, question_text, raw_transcript)`, `database.finish_call(stream_sid, status)` from Task 1.

- [ ] **Step 1: Call `create_call` when a call starts**

In `exotel_voice_handler`, inside the `if event_type == "start":` block, immediately after the `session_states[stream_sid] = {...}` dict is created (currently ends with `"monitor_task": asyncio.create_task(...)` at line 118), add:

```python
                await database.create_call(stream_sid)
```

Place it right after the `session_states[stream_sid] = {...}` assignment closes, before the "Fire the opening questionnaire item" comment.

- [ ] **Step 2: Record each turn's question + transcript**

In the block that currently reads (around line 141-149):

```python
                    if len(transcribed_text.strip()) > 1:
                        print(f"[RAW TRANSCRIPTION]: {transcribed_text}")
                        current_field = QUESTIONS[state["current_q_index"]]["field"]

                        # Kick off extraction + DB save in the background so it doesn't
                        # delay the next spoken question (LLM call isn't needed to continue the flow)
                        extract_task = asyncio.create_task(
                            extract_and_save(stream_sid, current_field, transcribed_text)
                        )
```

Insert a call-turn log line between the `current_field = ...` line and the `extract_task = ...` line:

```python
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
```

This call is `await`ed directly (not backgrounded) because the transcript itself — unlike the LLM extraction — is cheap to write and small; there's no user-facing latency reason to defer it.

- [ ] **Step 3: Track the call's final status through each exit path**

Add a local variable at the top of `exotel_voice_handler`, right after `stream_sid = None`:

```python
    call_status = "disconnected"  # default if the loop exits without an explicit outcome
```

Then set `call_status` at each of the three places the handler currently ends the call:

In the "full question flow finished successfully" branch (currently around line 160-168):

```python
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
```

In the `stop` event branch (currently):

```python
            elif event_type == "stop":
                print(f"\n[SYSTEM] Call hung up by user for session {stream_sid}")
                call_status = "ended_by_caller"
                break
```

- [ ] **Step 4: Let the idle-timeout monitor report its own outcome**

`call_timeout_monitor` runs as a separate task and closes the websocket itself — it can't set the `call_status` local variable in `exotel_voice_handler` directly. Instead, have it write the status onto the shared `state` dict, which `exotel_voice_handler` already has access to via `session_states`.

In `call_timeout_monitor`, change:

```python
        if not state["user_started_speaking"] and (current_time - state["last_activity_time"]) >= 14.0:
            print(f"\n[MONEY SAVER] Session {stream_sid} went idle. Terminating connection leg.")
            try:
                await websocket.close()
            except Exception:
                pass
            break
```

to:

```python
        if not state["user_started_speaking"] and (current_time - state["last_activity_time"]) >= 14.0:
            print(f"\n[MONEY SAVER] Session {stream_sid} went idle. Terminating connection leg.")
            state["call_status"] = "idle_timeout"
            try:
                await websocket.close()
            except Exception:
                pass
            break
```

Then, in `exotel_voice_handler`'s `finally` block, prefer `state["call_status"]` if the monitor set it. Change the `finally` block from:

```python
    finally:
        # Clear out thread allocations memory tracking loops cleanly
        if stream_sid in session_states:
            state = session_states[stream_sid]
            if not state["monitor_task"].done():
                state["monitor_task"].cancel()
            del session_states[stream_sid]
```

to:

```python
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
```

This means: if the idle monitor fired, `state["call_status"]` overrides the local variable; otherwise the local variable (set to `"completed"`, `"ended_by_caller"`, or the `"disconnected"` default) is used.

- [ ] **Step 5: Verify locally against the same throwaway Postgres**

Repeat the throwaway-Postgres setup from Task 1 Step 4 (`initdb` / `pg_ctl start` / `createdb`), then run the app against it and drive it with the existing test client:

```bash
DATABASE_URL="postgresql://$(whoami)@localhost:55433/plantest" \
SARVAM_KEY="<your key>" OPENROUTER_API_KEY="<your key>" \
python -u app.py &
```

Use the same start-event WebSocket test script already used earlier in this project (connects to `ws://localhost:5001/ws`, sends a `start` event, reads 5 media chunks back, then closes the connection abruptly).

After it runs, verify with:

```bash
DATABASE_URL="postgresql://$(whoami)@localhost:55433/plantest" python -c "
import asyncio, database
async def check():
    pool = await database.get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch('SELECT stream_sid, status, started_at, ended_at FROM calls')
        for r in rows:
            print(dict(r))
asyncio.run(check())
"
```

Expected: one row with the test's `streamSid`, and since the test script disconnects abruptly without answering, `status` should be `disconnected` (the default) since neither the completed nor idle-timeout path fired. Stop the app process and the throwaway Postgres afterward.

- [ ] **Step 6: Commit**

```bash
git add app.py
git commit -m "Log call lifecycle and per-turn transcripts to calls/call_turns tables"
```

---

### Task 3: Scaffold the `web/` Next.js project

**Files:**
- Create: `web/` (full Next.js + TypeScript + Tailwind + shadcn/ui scaffold)

**Interfaces:**
- Produces: a running Next.js app at `web/` with shadcn's `table` and `card` components installed, ready for Tasks 4-6 to build pages into.

- [ ] **Step 1: Scaffold the project**

```bash
cd /Users/siva/Vismaye_sudhakar
npx create-next-app@latest web --typescript --tailwind --app --no-src-dir --import-alias "@/*" --eslint
```

- [ ] **Step 2: Install the Neon serverless driver**

```bash
cd web
npm install @neondatabase/serverless
```

- [ ] **Step 3: Initialize shadcn/ui and add the components this feature needs**

```bash
npx shadcn@latest init -d
npx shadcn@latest add table card badge
```

- [ ] **Step 4: Add local env file for development**

Create `web/.env.local` (gitignored by `create-next-app`'s default `.gitignore` — verify with `cat web/.gitignore | grep env`):

```
DATABASE_URL=<paste the same Neon DATABASE_URL from the backend's Vercel project>
INTERNAL_PASSWORD=<pick a password for local testing>
```

- [ ] **Step 5: Verify the scaffold runs**

```bash
npm run dev
```

Visit `http://localhost:3000` in a browser (or `curl -sI http://localhost:3000`) and confirm the default Next.js starter page loads with a 200 status. Stop the dev server.

- [ ] **Step 6: Commit**

```bash
cd /Users/siva/Vismaye_sudhakar
git add web/
git commit -m "Scaffold web/ Next.js app for internal call log viewer"
```

---

### Task 4: Password gate for `/internal/*`

**Files:**
- Create: `web/middleware.ts`
- Create: `web/app/internal/login/page.tsx`
- Create: `web/app/api/internal-login/route.ts`

**Interfaces:**
- Consumes: `INTERNAL_PASSWORD` env var.
- Produces: any request under `/internal/*` without a valid session cookie is redirected to `/internal/login`.

- [ ] **Step 1: Write the login form**

Create `web/app/internal/login/page.tsx`:

```tsx
"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";

export default function LoginPage() {
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const router = useRouter();

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setError("");
    const res = await fetch("/api/internal-login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password }),
    });
    if (res.ok) {
      router.push("/internal/calls");
      router.refresh();
    } else {
      setError("Incorrect password.");
    }
  }

  return (
    <div className="flex min-h-screen items-center justify-center">
      <form onSubmit={handleSubmit} className="w-full max-w-sm space-y-4 rounded-lg border p-6">
        <h1 className="text-lg font-semibold">Internal access</h1>
        <input
          type="password"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          placeholder="Password"
          className="w-full rounded border px-3 py-2"
          autoFocus
        />
        {error && <p className="text-sm text-red-600">{error}</p>}
        <button type="submit" className="w-full rounded bg-black px-3 py-2 text-white">
          Sign in
        </button>
      </form>
    </div>
  );
}
```

- [ ] **Step 2: Write the login API route that sets the cookie**

Create `web/app/api/internal-login/route.ts`:

```ts
import { NextRequest, NextResponse } from "next/server";

export async function POST(req: NextRequest) {
  const { password } = await req.json();

  if (password !== process.env.INTERNAL_PASSWORD) {
    return NextResponse.json({ ok: false }, { status: 401 });
  }

  const res = NextResponse.json({ ok: true });
  res.cookies.set("internal_session", process.env.INTERNAL_PASSWORD!, {
    httpOnly: true,
    secure: true,
    sameSite: "lax",
    path: "/",
    maxAge: 60 * 60 * 24 * 30, // 30 days
  });
  return res;
}
```

Note: this compares the cookie value directly to the password env var on each request (see Step 3) rather than issuing a separate signed token — acceptable for a single-shared-password internal gate, and keeps the implementation to two small files.

- [ ] **Step 3: Write the middleware that checks the cookie**

Create `web/middleware.ts`:

```ts
import { NextRequest, NextResponse } from "next/server";

export function middleware(req: NextRequest) {
  if (req.nextUrl.pathname === "/internal/login") {
    return NextResponse.next();
  }

  const session = req.cookies.get("internal_session")?.value;
  if (session !== process.env.INTERNAL_PASSWORD) {
    return NextResponse.redirect(new URL("/internal/login", req.url));
  }

  return NextResponse.next();
}

export const config = {
  matcher: "/internal/:path*",
};
```

- [ ] **Step 4: Verify the gate works**

```bash
cd web
npm run dev
```

- `curl -s -o /dev/null -w "%{http_code}" http://localhost:3000/internal/calls` → expect a redirect status (307) since there's no `calls` page yet, but confirm in a browser that visiting `/internal/calls` redirects to `/internal/login`.
- Submit the login form with the wrong password → expect the "Incorrect password" message.
- Submit with the correct password (matching `web/.env.local`'s `INTERNAL_PASSWORD`) → expect redirect to `/internal/calls` (will 404 until Task 5, that's expected at this step).

- [ ] **Step 5: Commit**

```bash
git add web/middleware.ts web/app/internal/login web/app/api/internal-login
git commit -m "Add password gate for /internal routes"
```

---

### Task 5: Neon read client + calls list page

**Files:**
- Create: `web/lib/db.ts`
- Create: `web/app/internal/calls/page.tsx`

**Interfaces:**
- Produces: `export async function getCalls(): Promise<CallSummary[]>` in `web/lib/db.ts`, consumed by Task 5's page and Task 6's detail page.

- [ ] **Step 1: Write the Neon client + query helper**

Create `web/lib/db.ts`:

```ts
import { neon } from "@neondatabase/serverless";

const sql = neon(process.env.DATABASE_URL!);

export type CallSummary = {
  stream_sid: string;
  status: string;
  started_at: string;
  ended_at: string | null;
  name_english: string | null;
};

export async function getCalls(): Promise<CallSummary[]> {
  const rows = await sql`
    SELECT
      calls.stream_sid,
      calls.status,
      calls.started_at,
      calls.ended_at,
      feedback.name_english
    FROM calls
    LEFT JOIN feedback ON feedback.stream_sid = calls.stream_sid
    ORDER BY calls.started_at DESC
  `;
  return rows as CallSummary[];
}

export type CallTurn = {
  turn_index: number;
  field: string;
  question_text: string;
  raw_transcript: string;
  created_at: string;
};

export async function getCallDetail(streamSid: string) {
  const [call] = await sql`
    SELECT stream_sid, status, started_at, ended_at FROM calls WHERE stream_sid = ${streamSid}
  `;
  const turns = await sql`
    SELECT turn_index, field, question_text, raw_transcript, created_at
    FROM call_turns
    WHERE stream_sid = ${streamSid}
    ORDER BY turn_index ASC
  `;
  const [feedback] = await sql`
    SELECT name_tamil, name_english, hours_taught, students_count, impact_story
    FROM feedback WHERE stream_sid = ${streamSid}
  `;
  return { call, turns: turns as CallTurn[], feedback };
}
```

- [ ] **Step 2: Write the calls list page**

Create `web/app/internal/calls/page.tsx`:

```tsx
import Link from "next/link";
import { getCalls } from "@/lib/db";
import { Badge } from "@/components/ui/badge";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";

const STATUS_VARIANT: Record<string, "default" | "secondary" | "destructive"> = {
  completed: "default",
  in_progress: "secondary",
  ended_by_caller: "secondary",
  idle_timeout: "destructive",
  disconnected: "destructive",
};

export default async function CallsPage() {
  const calls = await getCalls();

  return (
    <div className="mx-auto max-w-4xl p-8">
      <h1 className="mb-6 text-2xl font-semibold">Call log</h1>
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Started</TableHead>
            <TableHead>Caller</TableHead>
            <TableHead>Status</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {calls.map((call) => (
            <TableRow key={call.stream_sid}>
              <TableCell>{new Date(call.started_at).toLocaleString()}</TableCell>
              <TableCell>
                <Link href={`/internal/calls/${call.stream_sid}`} className="underline">
                  {call.name_english ?? "Unknown"}
                </Link>
              </TableCell>
              <TableCell>
                <Badge variant={STATUS_VARIANT[call.status] ?? "secondary"}>{call.status}</Badge>
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  );
}
```

- [ ] **Step 3: Verify against real data**

```bash
cd web
npm run dev
```

Log in at `http://localhost:3000/internal/login` with the password from `.env.local`, then load `/internal/calls`. Since `web/.env.local`'s `DATABASE_URL` points at the real Neon database (per Task 3 Step 4), this should show the real call from earlier in this project (Shiva's test call). Confirm the row renders with a clickable name and a status badge.

- [ ] **Step 4: Commit**

```bash
git add web/lib/db.ts web/app/internal/calls/page.tsx
git commit -m "Add calls list page reading from Neon"
```

---

### Task 6: Call detail page (transcript view)

**Files:**
- Create: `web/app/internal/calls/[streamSid]/page.tsx`

**Interfaces:**
- Consumes: `getCallDetail(streamSid)` from Task 5's `web/lib/db.ts`.

- [ ] **Step 1: Write the detail page**

Create `web/app/internal/calls/[streamSid]/page.tsx`:

```tsx
import { notFound } from "next/navigation";
import { getCallDetail } from "@/lib/db";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";

export default async function CallDetailPage({
  params,
}: {
  params: Promise<{ streamSid: string }>;
}) {
  const { streamSid } = await params;
  const { call, turns, feedback } = await getCallDetail(streamSid);

  if (!call) {
    notFound();
  }

  return (
    <div className="mx-auto max-w-3xl space-y-6 p-8">
      <div>
        <h1 className="text-2xl font-semibold">Call {streamSid}</h1>
        <p className="text-sm text-muted-foreground">
          {new Date(call.started_at).toLocaleString()} — {call.status}
        </p>
      </div>

      {feedback && (
        <Card>
          <CardHeader>
            <CardTitle>Extracted summary</CardTitle>
          </CardHeader>
          <CardContent className="space-y-1 text-sm">
            <p>Name: {feedback.name_english} ({feedback.name_tamil})</p>
            <p>Hours taught: {feedback.hours_taught}</p>
            <p>Students: {feedback.students_count}</p>
            <p>Story: {feedback.impact_story ?? "—"}</p>
          </CardContent>
        </Card>
      )}

      <div className="space-y-4">
        <h2 className="text-lg font-semibold">Transcript</h2>
        {turns.length === 0 && (
          <p className="text-sm text-muted-foreground">No questions were answered on this call.</p>
        )}
        {turns.map((turn) => (
          <Card key={turn.turn_index}>
            <CardContent className="space-y-1 pt-6 text-sm">
              <p className="font-medium">Q: {turn.question_text}</p>
              <p>A: {turn.raw_transcript}</p>
            </CardContent>
          </Card>
        ))}
      </div>
    </div>
  );
}
```

- [ ] **Step 2: Verify end-to-end**

With `npm run dev` still running and logged in, click into the one real call from the list page. Confirm the transcript section renders (it will be empty — "No questions were answered on this call" — for the real test call from earlier in this project, since that call was disconnected before any question completed; this is correct behavior, not a bug). Confirm the extracted-summary card does NOT render for that call (no `feedback` row exists for it).

To see a populated transcript, insert one manually against the real Neon DB and reload:

```bash
python -c "
import asyncio, database
async def seed():
    await database.create_call('MANUAL_VERIFY_1')
    await database.add_call_turn('MANUAL_VERIFY_1', 0, 'name', 'ನಮಸ್ಕಾರ! ನಿಮ್ಮ ಹೆಸರು ಏನು?', 'Shiva')
    await database.finish_call('MANUAL_VERIFY_1', 'idle_timeout')
asyncio.run(seed())
"
```

(Run this with the real `DATABASE_URL` in the environment — the one from `web/.env.local` / the backend's Vercel project.) Reload `/internal/calls`, click into `MANUAL_VERIFY_1`, confirm the Q/A pair renders and the status badge shows `idle_timeout` in the destructive (red) variant.

- [ ] **Step 3: Commit**

```bash
git add web/app/internal/calls/\[streamSid\]
git commit -m "Add call detail page with transcript view"
```

---

### Task 7: Deploy `web/` as its own Vercel project

**Files:** none (deployment only)

- [ ] **Step 1: Link `web/` as a new Vercel project**

```bash
cd web
vercel link --yes --project ivr-voice-assistant-web
```

- [ ] **Step 2: Set environment variables**

```bash
printf '%s' "<same Neon DATABASE_URL used in the backend project>" | vercel env add DATABASE_URL production
printf '%s' "<same Neon DATABASE_URL used in the backend project>" | vercel env add DATABASE_URL preview
printf '%s' "<same Neon DATABASE_URL used in the backend project>" | vercel env add DATABASE_URL development
printf '%s' "<a real password, not the local dev one>" | vercel env add INTERNAL_PASSWORD production
printf '%s' "<a real password, not the local dev one>" | vercel env add INTERNAL_PASSWORD preview
printf '%s' "<a real password, not the local dev one>" | vercel env add INTERNAL_PASSWORD development
```

- [ ] **Step 3: Deploy**

```bash
vercel --prod
```

- [ ] **Step 4: Verify against the production deployment**

Visit the deployed `/internal/login` URL, log in, confirm `/internal/calls` shows the same real data seen locally in Task 6.

- [ ] **Step 5: Commit**

Nothing to commit (deployment only) — confirm `git status` is clean before moving on.

---

## Self-Review

**Spec coverage:**
- "Log of the call, when it was made, what was the content" → Tasks 1, 2 (schema + writes), 5, 6 (viewer + transcript). ✓
- "Mostly for internal users" → Task 4 (password gate). ✓
- "Keep it monorepo but keep UI functionality separate" → `web/` lives in the same repo, deploys as its own Vercel project (Task 7). ✓
- Funder-content conversion, Teacher/Center directory, outbound calling → explicitly out of scope for this plan (see Global Constraints); each becomes its own follow-up plan once this one ships.

**Placeholder scan:** No TBD/TODO markers; every step has runnable code or an exact command.

**Type consistency:** `CallSummary` and `CallTurn` types defined once in `web/lib/db.ts` (Task 5) and used as-is by both pages (Tasks 5, 6) — no renamed fields between definition and usage.
