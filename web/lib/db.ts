import { neon } from "@neondatabase/serverless";
import { randomBytes } from "crypto";

const sql = neon(process.env.DATABASE_URL!);

export type CallSummary = {
  stream_sid: string;
  status: string;
  started_at: string;
  ended_at: string | null;
  name_english: string | null;
};

// A call can get stuck at status='in_progress' forever if the caller's
// connection drops abruptly (no "stop" event, no idle-timeout close) --
// on Vercel this can terminate the function before our own cleanup code
// runs. Sweep these into "abandoned" so the log doesn't show phantom
// live calls indefinitely.
const STALE_IN_PROGRESS_MINUTES = 5;

async function sweepStaleCalls(): Promise<void> {
  await sql`
    UPDATE calls
    SET status = 'abandoned', ended_at = NOW()
    WHERE status = 'in_progress'
      AND started_at < NOW() - (${STALE_IN_PROGRESS_MINUTES} || ' minutes')::interval
  `;
}

export async function getCalls(): Promise<CallSummary[]> {
  await sweepStaleCalls();
  const rows = await sql`
    SELECT
      calls.stream_sid,
      calls.status,
      calls.started_at,
      calls.ended_at,
      feedback.name_english
    FROM calls
    LEFT JOIN feedback ON feedback.stream_sid = calls.stream_sid
    WHERE NOT starts_with(calls.stream_sid, 'impact-demo-')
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
    SELECT name_tamil, name_english, hours_taught, students_count, impact_story, published_slug, published_at
    FROM feedback WHERE stream_sid = ${streamSid}
  `;
  return { call, turns: turns as CallTurn[], feedback };
}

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
    WHERE NOT starts_with(COALESCE(stream_sid, ''), 'impact-demo-')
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
