import { neon } from "@neondatabase/serverless";
import { impactContent, numberOrNull, teachingHours, type TranscriptTurn } from "./impact-content";
import type { Dataset, ImpactCall } from "./impact-metrics";

export function impactEnabled() {
  const url = process.env.DATABASE_URL;
  if (!url || process.env.VERCEL_ENV === "production") return false;
  try {
    const database = new URL(url);
    return ["postgres:", "postgresql:"].includes(database.protocol) && database.pathname === "/vismaye_live_test";
  } catch {
    return false;
  }
}

type ImpactRow = ImpactCall & { callerLast4: string | null; transcript: TranscriptTurn[] | null };
type DbRow = Omit<ImpactRow, "hours"> & {
  hoursTaught: number | null;
  minutesPerClass: number | null;
  note: string | null;
  highlight: string | null;
  facilitatorNames: (string | null)[];
  conversation: TranscriptTurn[] | null;
  hidden: boolean;
};

export async function readImpactCalls(data: Dataset, id?: string): Promise<ImpactRow[]> {
  if (!impactEnabled()) return [];

  const sql = neon(process.env.DATABASE_URL!);
  const rows = await sql`
    WITH reports AS (
      SELECT c.stream_sid, c.started_at, f.classes, f.students_count, f.hours_taught, f.minutes_per_class,
        to_jsonb(c)->>'caller_number' AS caller_number, r.facilitator, r.centre, r.story, r.quote,
        r.issue, r.follow_up, r.transcript, c.staff_note, f.impact_story, f.name_english, f.name_tamil,
        COALESCE(r.hidden_from_funders, false) AS hidden,
        COALESCE(r.topic, CASE
          WHEN f.taught ~* '(read|story|letter|literacy|alphabet|ಓದು|ಕಥೆ|ಅಕ್ಷರ|கதை|எழுத்து)' THEN 'Reading & storytelling'
          WHEN f.taught ~* '(math|number|count|addition|ಗಣಿತ|எண்|கணக்கு)' THEN 'Numeracy'
          WHEN f.taught ~* '(water|science|nature|experiment|ವಿಜ್ಞಾನ|அறிவியல்)' THEN 'Science & discovery'
          WHEN f.taught ~* '(draw|paint|art|craft|ಚಿತ್ರ|ஓவிய)' THEN 'Art & making'
          WHEN f.taught ~* '(game|play|sport|ಆಟ|விளையாட்டு)' THEN 'Play & movement'
          WHEN NULLIF(btrim(f.taught), '') IS NOT NULL THEN 'Other activities'
        END) AS topic
      FROM calls c
      LEFT JOIN feedback f ON f.stream_sid = c.stream_sid
      LEFT JOIN impact_call_reports r ON r.stream_sid = c.stream_sid
      WHERE current_database() = 'vismaye_live_test'
        AND starts_with(c.stream_sid, 'impact-demo-') = ${data === "demo"}
        AND c.started_at IS NOT NULL
        AND (c.status = 'completed' OR (c.ended_at IS NOT NULL AND f.stream_sid IS NOT NULL))
        AND (${id ?? null}::text IS NULL OR md5(c.stream_sid) = ${id ?? null})
    )
    SELECT md5(stream_sid) AS id,
      to_char(started_at, 'YYYY-MM-DD"T"HH24:MI:SS"Z"') AS date,
      date_trunc('week', (started_at AT TIME ZONE 'UTC') AT TIME ZONE 'Asia/Kolkata')::date::text AS week,
      COALESCE(md5(NULLIF(right(regexp_replace(caller_number, '[^0-9]', '', 'g'), 10), '')),
        md5(NULLIF(facilitator, ''))) AS "facilitatorKey",
      facilitator, centre, topic, classes AS sessions, students_count AS children,
      hours_taught AS "hoursTaught", minutes_per_class AS "minutesPerClass",
      staff_note AS note, impact_story AS highlight, hidden,
      ARRAY[name_english, name_tamil] AS "facilitatorNames",
      story, quote, issue, follow_up AS "followUp",
      CASE WHEN ${Boolean(id)} THEN NULLIF(right(regexp_replace(caller_number, '[^0-9]', '', 'g'), 4), '') END AS "callerLast4",
      CASE WHEN ${Boolean(id)} AND NOT hidden THEN transcript END AS transcript,
      CASE WHEN ${Boolean(id)} AND NOT hidden AND transcript IS NULL THEN (
        SELECT jsonb_agg(jsonb_build_object('question', t.question_text, 'answer', t.raw_transcript) ORDER BY t.turn_index, t.id)
        FROM call_turns t
        WHERE t.stream_sid = reports.stream_sid AND t.field = 'conversation'
      ) END AS conversation
    FROM reports
    ORDER BY started_at DESC, stream_sid DESC
  `;

  return (rows as DbRow[]).map((row) => {
    const { id, date, week, facilitatorKey, facilitator, centre, topic, callerLast4 } = row;
    const sessions = numberOrNull(row.sessions);
    return {
      id, date, week, facilitatorKey, facilitator, centre, topic, callerLast4, sessions,
      children: numberOrNull(row.children),
      hours: teachingHours(row.hoursTaught, sessions, numberOrNull(row.minutesPerClass)),
      ...impactContent(row),
    };
  });
}

export async function setFunderContentHidden(streamSid: string, hidden: boolean) {
  if (!impactEnabled()) return;
  const sql = neon(process.env.DATABASE_URL!);
  await sql`
    INSERT INTO impact_call_reports (stream_sid, hidden_from_funders)
    SELECT stream_sid, ${hidden} FROM calls
    WHERE stream_sid = ${streamSid}
      AND current_database() = 'vismaye_live_test'
      AND NOT starts_with(stream_sid, 'impact-demo-')
    ON CONFLICT (stream_sid) DO UPDATE SET hidden_from_funders = EXCLUDED.hidden_from_funders
  `;
}

export async function isFunderContentHidden(streamSid: string) {
  if (!impactEnabled() || streamSid.startsWith("impact-demo-")) return null;
  const sql = neon(process.env.DATABASE_URL!);
  const [row] = await sql`
    SELECT hidden_from_funders FROM impact_call_reports
    WHERE stream_sid = ${streamSid} AND current_database() = 'vismaye_live_test'
  `;
  return row?.hidden_from_funders === true;
}
