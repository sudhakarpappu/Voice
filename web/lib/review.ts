import { neon } from "@neondatabase/serverless";

// Read-only queries for the call review prototype. Nothing here writes, and
// rows are read as JSON so a column the voice app has not created yet (such as
// needs_review) is simply absent instead of failing the query.
const sql = neon(process.env.DATABASE_URL!);

// A call still "in_progress" after this long lost its connection.
const STALE_IN_PROGRESS_MS = 5 * 60 * 1000;

export type ReviewCall = {
  stream_sid: string;
  started_at: string;
  ended_at: string | null;
  durationSeconds: number | null;
  state: "completed" | "dropped" | "in progress";
  rawStatus: string;
  needsReview: boolean;
  urgent: boolean;
  summary: string | null;
  notes: string[];
  // Only the last 4 digits of the caller's number leave the server.
  callerLast4: string | null;
};

type CallRow = {
  stream_sid: string;
  status: string;
  started_at: string;
  ended_at: string | null;
  staff_note?: string | null;
  urgent?: boolean | null;
  needs_review?: boolean | null;
  // Stored only by the live-test calls, in the test database.
  caller_number?: string | null;
};

const SUMMARY_PREFIX = "Call summary: ";

function toReviewCall(row: CallRow): ReviewCall {
  const started = new Date(`${row.started_at}Z`);
  const ended = row.ended_at ? new Date(`${row.ended_at}Z`) : null;
  let state: ReviewCall["state"] = "dropped";
  if (row.status === "completed") state = "completed";
  else if (row.status === "in_progress" && Date.now() - started.getTime() < STALE_IN_PROGRESS_MS) state = "in progress";
  const lines = (row.staff_note ?? "").split("\n").filter(Boolean);
  const summaryLine = lines.find((line) => line.startsWith(SUMMARY_PREFIX));
  return {
    stream_sid: row.stream_sid,
    started_at: started.toISOString(),
    ended_at: ended ? ended.toISOString() : null,
    durationSeconds: ended ? Math.max(0, Math.round((ended.getTime() - started.getTime()) / 1000)) : null,
    state,
    rawStatus: row.status,
    needsReview: row.needs_review === true,
    urgent: row.urgent === true,
    summary: summaryLine ? summaryLine.slice(SUMMARY_PREFIX.length) : null,
    notes: lines.filter((line) => line !== summaryLine),
    callerLast4: row.caller_number ? row.caller_number.replace(/\D/g, "").slice(-4) || null : null,
  };
}

export async function listReviewCalls(): Promise<ReviewCall[]> {
  const rows = await sql`SELECT to_jsonb(c) AS row FROM calls c
    WHERE NOT starts_with(c.stream_sid, 'impact-demo-')
    ORDER BY c.started_at DESC LIMIT 200`;
  return rows.map((r) => toReviewCall(r.row as CallRow));
}

export type ReviewTurn = {
  turn_index: number;
  field: string;
  question_text: string;
  raw_transcript: string;
};

export type ReviewDetail = {
  call: ReviewCall;
  turns: ReviewTurn[];
  feedback: Record<string, string | number | null> | null;
};

export async function getReviewDetail(streamSid: string): Promise<ReviewDetail | null> {
  const [callRow] = await sql`SELECT to_jsonb(c) AS row FROM calls c WHERE c.stream_sid = ${streamSid}`;
  if (!callRow) return null;
  const turns = await sql`
    SELECT turn_index, field, question_text, raw_transcript
    FROM call_turns WHERE stream_sid = ${streamSid} ORDER BY turn_index ASC
  `;
  const [feedbackRow] = await sql`SELECT to_jsonb(f) AS row FROM feedback f WHERE f.stream_sid = ${streamSid}`;
  return {
    call: toReviewCall(callRow.row as CallRow),
    turns: turns as ReviewTurn[],
    feedback: (feedbackRow?.row as ReviewDetail["feedback"]) ?? null,
  };
}

export function formatDuration(seconds: number | null) {
  if (seconds === null) return "-";
  return `${Math.floor(seconds / 60)}m ${String(seconds % 60).padStart(2, "0")}s`;
}

export function formatTime(iso: string) {
  return new Date(iso).toLocaleString("en-IN", { timeZone: "Asia/Kolkata", dateStyle: "medium", timeStyle: "short" });
}
