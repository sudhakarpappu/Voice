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
