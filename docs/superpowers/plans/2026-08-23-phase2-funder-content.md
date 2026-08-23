# Phase 2: Funder Content (Impact Dashboard + Published Stories) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give internal users a way to see aggregate impact stats and to curate individual teacher stories, then publish specific stories to a public, unguessable URL that can be shared directly with funders — no login required to view a published story.

**Architecture:** Extends the existing `feedback` table (already the dedicated "content" table, kept separate from `calls`/`call_turns` specifically so it could be reused this way) with two nullable columns marking publication state. The internal Next.js app (`web/`) gains a password-gated `/internal/dashboard` page (aggregate sums + a rail of published stories) and a publish/unpublish action on the existing call detail page, plus a new public route `/impact/[slug]` outside the `/internal/*` auth gate.

**Tech Stack:** Same as the existing `web/` app — Next.js App Router, TypeScript, `@neondatabase/serverless`, shadcn/ui. Publishing is a Next.js Server Action writing directly to Neon (no new backend involvement — this doesn't touch Exotel/Sarvam credentials, it's purely a content-management action native to the web app).

## Global Constraints

- `calls`/`call_turns` tables are NOT touched by this plan — this phase only adds to `feedback`.
- `/impact/[slug]` must NOT sit behind the `/internal/*` password gate (`web/middleware.ts`'s matcher is `/internal/:path*`, which already excludes it — verify this stays true, don't broaden the matcher).
- Published story pages show the teacher's real name (`name_english`) — this was an explicit decision, not an oversight; don't anonymize it.
- The publish slug must be unguessable (random, not sequential/derived from `stream_sid` or any predictable value) since it's the only access control on that page.
- No automated test framework in this repo — verify via `tsc --noEmit`, `next build`, and manual browser checks against a real (or the existing production) Neon database, consistent with how Phase 1 was verified.

---

## File Structure

**Backend (modified, repo root):**
- `database.py` — `init_db()` gains two `ALTER TABLE feedback ADD COLUMN IF NOT EXISTS` statements.

**Frontend (modified/new, `web/`):**
- `web/lib/db.ts` — add `publishStory`, `unpublishStory`, `getPublishedStoryBySlug`, `getAggregateStats`, `getFeaturedStories`; extend `getCallDetail`'s feedback query to include the two new columns.
- `web/lib/actions.ts` — new file, two Server Actions (`publishStoryAction`, `unpublishStoryAction`) wrapping the `db.ts` functions with `revalidatePath`.
- `web/app/internal/dashboard/page.tsx` — new page: three stat cards + featured-stories rail.
- `web/app/internal/calls/[streamSid]/page.tsx` — add a publish/unpublish control to the existing feedback card.
- `web/app/impact/[slug]/page.tsx` — new public page.
- `web/components/site-header.tsx` — add a "Dashboard" nav link alongside the existing "Call Log" link.

---

### Task 1: Add publish columns to `feedback`, apply to production

**Files:**
- Modify: `database.py`

**Interfaces:**
- Produces: `feedback.published_slug TEXT UNIQUE` (nullable), `feedback.published_at TIMESTAMP` (nullable) — consumed by Task 2's `web/lib/db.ts` functions.

- [ ] **Step 1: Add the ALTER TABLE statements to `init_db()`**

In `database.py`, inside `init_db()`, after the existing `feedback` table's `CREATE TABLE IF NOT EXISTS` block and before the `calls` table block, add:

```python
        await conn.execute('''
            ALTER TABLE feedback ADD COLUMN IF NOT EXISTS published_slug TEXT UNIQUE
        ''')
        await conn.execute('''
            ALTER TABLE feedback ADD COLUMN IF NOT EXISTS published_at TIMESTAMP
        ''')
```

- [ ] **Step 2: Verify against a throwaway local Postgres**

Use the same throwaway-Postgres pattern used throughout this project:

```bash
initdb -D /tmp/pg_phase2_verify_data -U "$(whoami)" --auth=trust
mkdir -p /tmp/pgsock_phase2
pg_ctl -D /tmp/pg_phase2_verify_data -o "-p 55440 -k /tmp/pgsock_phase2" -l /tmp/pg_phase2.log start
createdb -h localhost -p 55440 -U "$(whoami)" phase2test
```

```bash
DATABASE_URL="postgresql://$(whoami)@localhost:55440/phase2test" python -c "
import asyncio, database
async def test():
    await database.init_db()
    # run it a second time to confirm the ALTER is idempotent
    await database.init_db()
    pool = await database.get_pool()
    async with pool.acquire() as conn:
        cols = await conn.fetch(\"SELECT column_name FROM information_schema.columns WHERE table_name='feedback'\")
        print(sorted(r['column_name'] for r in cols))
asyncio.run(test())
"
```

Expected: `init_db()` runs twice without error, and the printed column list includes `published_slug` and `published_at` alongside the existing columns.

```bash
pg_ctl -D /tmp/pg_phase2_verify_data stop -m fast
```

- [ ] **Step 3: Apply directly to production Neon** (this repo's established pattern — see Phase 1's Task 7, where the same thing was done for the `calls`/`call_turns` tables, since the schema is the source of truth in `database.py` but doesn't require a full backend redeploy to take effect)

```bash
DATABASE_URL="<production DATABASE_URL — same one used throughout this project, read access already established, ask the controller/human if you don't have it>" python -c "
import asyncio, database
asyncio.run(database.init_db())
"
```

Confirm the same column-listing query as Step 2 against production shows the two new columns.

- [ ] **Step 4: Commit**

```bash
git add database.py
git commit -m "Add published_slug/published_at columns to feedback table"
```

---

### Task 2: Publish/unpublish + query functions

**Files:**
- Modify: `web/lib/db.ts`
- Create: `web/lib/actions.ts`

**Interfaces:**
- Produces (from `db.ts`): `publishStory(streamSid: string): Promise<string>`, `unpublishStory(streamSid: string): Promise<void>`, `getPublishedStoryBySlug(slug: string): Promise<PublishedStory | null>`, `getAggregateStats(): Promise<AggregateStats>`, `getFeaturedStories(limit?: number): Promise<FeaturedStory[]>` — consumed by Tasks 3, 4, 5.
- Produces (from `actions.ts`): `publishStoryAction(streamSid: string): Promise<void>`, `unpublishStoryAction(streamSid: string): Promise<void>` — consumed by Task 4.
- Consumes: Task 1's `feedback.published_slug`/`feedback.published_at` columns must already exist in whatever database this is tested against.

- [ ] **Step 1: Extend `getCallDetail`'s feedback query**

In `web/lib/db.ts`, change the `getCallDetail` function's feedback query from:

```ts
  const [feedback] = await sql`
    SELECT name_tamil, name_english, hours_taught, students_count, impact_story
    FROM feedback WHERE stream_sid = ${streamSid}
  `;
```

to:

```ts
  const [feedback] = await sql`
    SELECT name_tamil, name_english, hours_taught, students_count, impact_story, published_slug, published_at
    FROM feedback WHERE stream_sid = ${streamSid}
  `;
```

- [ ] **Step 2: Add the publish/unpublish/query functions**

Add these to `web/lib/db.ts` (uses Node's built-in `crypto` module for the random slug — import it at the top of the file: `import { randomBytes } from "crypto";`):

```ts
export async function publishStory(streamSid: string): Promise<string> {
  const slug = randomBytes(6).toString("base64url");
  await sql`
    UPDATE feedback
    SET published_slug = ${slug}, published_at = NOW()
    WHERE stream_sid = ${streamSid}
  `;
  return slug;
}

export async function unpublishStory(streamSid: string): Promise<void> {
  await sql`
    UPDATE feedback
    SET published_slug = NULL, published_at = NULL
    WHERE stream_sid = ${streamSid}
  `;
}

export type PublishedStory = {
  slug: string;
  name_english: string;
  hours_taught: number | null;
  students_count: number | null;
  impact_story: string | null;
  published_at: string;
};

export async function getPublishedStoryBySlug(slug: string): Promise<PublishedStory | null> {
  const [row] = await sql`
    SELECT published_slug as slug, name_english, hours_taught, students_count, impact_story, published_at
    FROM feedback
    WHERE published_slug = ${slug}
  `;
  return (row as PublishedStory) ?? null;
}

export type AggregateStats = {
  total_responses: number;
  total_hours: number;
  total_students: number;
};

export async function getAggregateStats(): Promise<AggregateStats> {
  const [row] = await sql`
    SELECT
      COUNT(*) FILTER (WHERE name_english IS NOT NULL) as total_responses,
      COALESCE(SUM(hours_taught), 0) as total_hours,
      COALESCE(SUM(students_count), 0) as total_students
    FROM feedback
  `;
  return {
    total_responses: Number(row.total_responses),
    total_hours: Number(row.total_hours),
    total_students: Number(row.total_students),
  };
}

export type FeaturedStory = {
  stream_sid: string;
  slug: string;
  name_english: string;
  impact_story: string | null;
  published_at: string;
};

export async function getFeaturedStories(limit = 5): Promise<FeaturedStory[]> {
  const rows = await sql`
    SELECT stream_sid, published_slug as slug, name_english, impact_story, published_at
    FROM feedback
    WHERE published_slug IS NOT NULL
    ORDER BY published_at DESC
    LIMIT ${limit}
  `;
  return rows as FeaturedStory[];
}
```

- [ ] **Step 3: Create the Server Actions file**

Create `web/lib/actions.ts`:

```ts
"use server";

import { revalidatePath } from "next/cache";
import { publishStory, unpublishStory } from "@/lib/db";

export async function publishStoryAction(streamSid: string): Promise<void> {
  await publishStory(streamSid);
  revalidatePath(`/internal/calls/${streamSid}`);
  revalidatePath("/internal/dashboard");
}

export async function unpublishStoryAction(streamSid: string): Promise<void> {
  await unpublishStory(streamSid);
  revalidatePath(`/internal/calls/${streamSid}`);
  revalidatePath("/internal/dashboard");
}
```

- [ ] **Step 4: Verify with `tsc` and a throwaway Postgres**

```bash
cd web
npx tsc --noEmit
```

Expected: no errors.

Then, using the same throwaway-Postgres pattern as Task 1 (spin up fresh, run `database.init_db()` against it to get the schema including the new columns, seed one row with `name_english`/`hours_taught`/`students_count`/`impact_story` set), write a small one-off Node/ts-node or a temporary test route to call `publishStory`, confirm it returns a slug and `getPublishedStoryBySlug` returns the row; call `unpublishStory` and confirm `getPublishedStoryBySlug` now returns null. Remove any temporary test file afterward — don't commit scratch verification code.

- [ ] **Step 5: Commit**

```bash
git add web/lib/db.ts web/lib/actions.ts
git commit -m "Add publish/unpublish and aggregate-stats query functions"
```

---

### Task 3: Impact dashboard page

**Files:**
- Create: `web/app/internal/dashboard/page.tsx`

**Interfaces:**
- Consumes: `getAggregateStats()`, `getFeaturedStories()` from Task 2's `web/lib/db.ts`.

- [ ] **Step 1: Write the dashboard page**

Create `web/app/internal/dashboard/page.tsx`:

```tsx
import Link from "next/link";
import { getAggregateStats, getFeaturedStories } from "@/lib/db";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { SiteHeader } from "@/components/site-header";

export const dynamic = "force-dynamic";

export default async function DashboardPage() {
  const stats = await getAggregateStats();
  const stories = await getFeaturedStories();

  return (
    <>
      <SiteHeader />
      <div className="mx-auto max-w-4xl space-y-8 p-8">
        <h1 className="text-2xl font-semibold">Impact dashboard</h1>

        <div className="grid grid-cols-3 gap-4">
          <Card>
            <CardHeader>
              <CardTitle className="text-sm font-normal text-muted-foreground">Responses collected</CardTitle>
            </CardHeader>
            <CardContent>
              <p className="text-3xl font-semibold">{stats.total_responses}</p>
            </CardContent>
          </Card>
          <Card>
            <CardHeader>
              <CardTitle className="text-sm font-normal text-muted-foreground">Hours taught</CardTitle>
            </CardHeader>
            <CardContent>
              <p className="text-3xl font-semibold">{stats.total_hours}</p>
            </CardContent>
          </Card>
          <Card>
            <CardHeader>
              <CardTitle className="text-sm font-normal text-muted-foreground">Students reached</CardTitle>
            </CardHeader>
            <CardContent>
              <p className="text-3xl font-semibold">{stats.total_students}</p>
            </CardContent>
          </Card>
        </div>

        <div className="space-y-4">
          <h2 className="text-lg font-semibold">Featured stories</h2>
          {stories.length === 0 && (
            <p className="text-sm text-muted-foreground">
              No stories published yet. Publish one from a call&apos;s detail page.
            </p>
          )}
          {stories.map((story) => (
            <Card key={story.slug}>
              <CardContent className="space-y-1 pt-6 text-sm">
                <p className="font-medium">{story.name_english}</p>
                <p className="text-muted-foreground">{story.impact_story}</p>
                <Link href={`/impact/${story.slug}`} className="underline" target="_blank">
                  View public page →
                </Link>
              </CardContent>
            </Card>
          ))}
        </div>
      </div>
    </>
  );
}
```

- [ ] **Step 2: Verify**

```bash
cd web
npx tsc --noEmit
npx next build
```

Expected: both clean, and the build's route table shows `/internal/dashboard` as dynamic (`ƒ`), same as `/internal/calls`.

Then run `npm run dev`, log in, visit `/internal/dashboard`. With no published stories yet, expect the three stat cards to render (likely all zeros against a fresh/test database) and the "No stories published yet" message.

- [ ] **Step 3: Commit**

```bash
git add web/app/internal/dashboard
git commit -m "Add impact dashboard page"
```

---

### Task 4: Publish/unpublish control on the call detail page

**Files:**
- Modify: `web/app/internal/calls/[streamSid]/page.tsx`

**Interfaces:**
- Consumes: `publishStoryAction`, `unpublishStoryAction` from Task 2's `web/lib/actions.ts`. Consumes the extended `feedback.published_slug`/`published_at` fields from Task 2's `getCallDetail`.

- [ ] **Step 1: Add the import**

At the top of `web/app/internal/calls/[streamSid]/page.tsx`, add:

```tsx
import { publishStoryAction, unpublishStoryAction } from "@/lib/actions";
import { Badge } from "@/components/ui/badge";
```

(Badge may already be imported elsewhere in this codebase's Card-based pages — check before adding a duplicate import.)

- [ ] **Step 2: Add the publish/unpublish UI inside the existing feedback Card**

Inside the `{feedback && (<Card>...)}` block, after the existing `<p>Story: ...</p>` line and before the closing `</CardContent>`, add:

```tsx
              <div className="flex items-center gap-3 pt-3">
                {feedback.published_slug ? (
                  <>
                    <Badge>Published</Badge>
                    <a
                      href={`/impact/${feedback.published_slug}`}
                      className="text-sm underline"
                      target="_blank"
                      rel="noreferrer"
                    >
                      View public page
                    </a>
                    <form action={unpublishStoryAction.bind(null, streamSid)}>
                      <button type="submit" className="text-sm text-destructive underline">
                        Unpublish
                      </button>
                    </form>
                  </>
                ) : (
                  feedback.impact_story && (
                    <form action={publishStoryAction.bind(null, streamSid)}>
                      <button
                        type="submit"
                        className="rounded bg-primary px-3 py-1.5 text-sm text-primary-foreground"
                      >
                        Publish to funders
                      </button>
                    </form>
                  )
                )}
              </div>
```

This only offers the "Publish" button when `feedback.impact_story` is present — there's nothing meaningful to show a funder without a story.

- [ ] **Step 3: Verify**

```bash
cd web
npx tsc --noEmit
npx next build
```

Then with `npm run dev` against a database seeded with one `feedback` row that has a non-null `impact_story` (use the same seeding approach as earlier phases — insert directly via `database.save_teacher_data` or raw SQL against a throwaway/test Postgres): visit that call's detail page, confirm the "Publish to funders" button appears, click it, confirm the page updates to show "Published" + "View public page" + "Unpublish" without a manual reload (Server Action + `revalidatePath` should handle this). Click "Unpublish", confirm it reverts to the "Publish to funders" button.

- [ ] **Step 4: Commit**

```bash
git add "web/app/internal/calls/[streamSid]/page.tsx"
git commit -m "Add publish/unpublish control to call detail page"
```

---

### Task 5: Public impact story page

**Files:**
- Create: `web/app/impact/[slug]/page.tsx`

**Interfaces:**
- Consumes: `getPublishedStoryBySlug(slug)` from Task 2's `web/lib/db.ts`.

- [ ] **Step 1: Write the public page**

Create `web/app/impact/[slug]/page.tsx`:

```tsx
import { notFound } from "next/navigation";
import Image from "next/image";
import { getPublishedStoryBySlug } from "@/lib/db";

export const dynamic = "force-dynamic";

export default async function ImpactStoryPage({
  params,
}: {
  params: Promise<{ slug: string }>;
}) {
  const { slug } = await params;
  const story = await getPublishedStoryBySlug(slug);

  if (!story) {
    notFound();
  }

  return (
    <div className="mx-auto max-w-2xl space-y-8 p-8 py-16">
      <Image src="/brand/vika-logo.png" alt="Vismaya Kalike" width={180} height={38} priority />
      <div className="space-y-4">
        <h1 className="text-3xl font-semibold">{story.name_english}&apos;s story</h1>
        <p className="text-lg leading-relaxed">{story.impact_story}</p>
      </div>
      <div className="flex gap-10 border-t pt-6">
        <div>
          <p className="text-2xl font-semibold">{story.hours_taught ?? "—"}</p>
          <p className="text-sm text-muted-foreground">hours taught this week</p>
        </div>
        <div>
          <p className="text-2xl font-semibold">{story.students_count ?? "—"}</p>
          <p className="text-sm text-muted-foreground">students reached</p>
        </div>
      </div>
    </div>
  );
}
```

- [ ] **Step 2: Confirm this route is NOT behind the password gate**

Read `web/middleware.ts` and confirm its `matcher` is still exactly `"/internal/:path*"` (unchanged by this task). `/impact/[slug]` living outside `app/internal/` means the middleware's matcher never applies to it — this step is a confirmation read, not a code change.

- [ ] **Step 3: Verify**

```bash
cd web
npx tsc --noEmit
npx next build
```

Then with `npm run dev`: without logging in (fresh browser context / incognito, or just don't visit `/internal/login` first), visit `/impact/<a-real-published-slug-from-task-4s-testing>` directly and confirm it renders without any redirect to `/internal/login`. Visit `/impact/does-not-exist` and confirm a 404.

- [ ] **Step 4: Commit**

```bash
git add web/app/impact
git commit -m "Add public impact story page"
```

---

### Task 6: Dashboard nav link, then deploy

**Files:**
- Modify: `web/components/site-header.tsx`

**Interfaces:** none new — this task only touches navigation and deployment.

- [ ] **Step 1: Add the Dashboard link**

Replace `web/components/site-header.tsx`'s current content with:

```tsx
import Image from "next/image";
import Link from "next/link";

export function SiteHeader() {
  return (
    <header className="border-b bg-background">
      <div className="mx-auto flex max-w-4xl items-center gap-6 px-8 py-4">
        <Link href="/internal/calls" className="flex items-center gap-3">
          <Image src="/brand/vika-logo.png" alt="Vismaya Kalike" width={140} height={30} priority />
        </Link>
        <nav className="flex items-center gap-4 text-sm font-medium text-muted-foreground">
          <Link href="/internal/calls" className="hover:text-foreground">
            Call Log
          </Link>
          <Link href="/internal/dashboard" className="hover:text-foreground">
            Dashboard
          </Link>
        </nav>
      </div>
    </header>
  );
}
```

- [ ] **Step 2: Verify**

```bash
cd web
npx tsc --noEmit
npx next build
```

Then `npm run dev`, confirm both "Call Log" and "Dashboard" links appear in the header and navigate correctly on both `/internal/calls` and `/internal/dashboard`.

- [ ] **Step 3: Commit**

```bash
git add web/components/site-header.tsx
git commit -m "Add dashboard nav link to site header"
```

- [ ] **Step 4: Deploy**

```bash
cd web
vercel --prod
```

- [ ] **Step 5: Verify against production**

- Visit the deployed `/internal/dashboard`, confirm it loads and shows real aggregate numbers from production `feedback` data.
- Visit a call detail page for a call that has a story, publish it, confirm the public `/impact/<slug>` URL works when visited without authentication.
- Confirm `/internal/calls` still works (regression check — this phase touches the detail page and header shared across routes).

---

## Self-Review

**Spec coverage:**
- "Aggregate dashboard (internal, password-gated)" → Task 3. ✓
- "Individual curated funder pages (public, unguessable URL, no login)" → Tasks 2 (slug generation), 5 (public page). ✓
- "Real name shown on published pages" (explicit decision) → Task 5 renders `story.name_english` directly. ✓
- "feedback table stays the single content source, calls/call_turns untouched" → Global Constraints; only `database.py`'s `feedback`-related DDL changes in Task 1. ✓
- Webpage format only (no PDF), per the original brainstorm → satisfied by construction (no PDF generation anywhere in this plan). ✓

**Placeholder scan:** No TBD/TODO markers; every step has runnable code or an exact command.

**Type consistency:** `PublishedStory`, `AggregateStats`, `FeaturedStory` types are defined once in Task 2's `web/lib/db.ts` and consumed as-is by Tasks 3 and 5 — no renamed fields between definition and usage. `streamSid` (camelCase, matching the existing `getCallDetail` convention) vs `stream_sid` (snake_case, matching Postgres column names) is used consistently with the existing codebase's established pattern (route params/JS variables are camelCase, DB columns and SQL-returned row fields are snake_case) — not a new inconsistency introduced by this plan.
