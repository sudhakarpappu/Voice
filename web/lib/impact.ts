import { neon } from "@neondatabase/serverless";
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

type TranscriptTurn = { question: string; answer: string };
type ImpactRow = ImpactCall & { callerLast4: string | null; transcript: TranscriptTurn[] | null };

function numberOrNull(value: number | null): number | null {
  return value !== null && Number.isFinite(value) && value >= 0 ? value : null;
}

export async function readImpactCalls(data: Dataset, id?: string): Promise<ImpactRow[]> {
  if (!impactEnabled()) return [];

  const sql = neon(process.env.DATABASE_URL!);
  const rows = await sql`
    WITH reports AS (
      SELECT c.stream_sid, c.started_at, f.classes, f.students_count, f.hours_taught, f.minutes_per_class,
        to_jsonb(c)->>'caller_number' AS caller_number, r.facilitator, r.centre, r.story, r.quote,
        r.issue, r.follow_up, r.transcript,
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
      COALESCE(hours_taught, classes::double precision * minutes_per_class / 60) AS hours,
      story, quote, issue, follow_up AS "followUp",
      CASE WHEN ${Boolean(id)} THEN NULLIF(right(regexp_replace(caller_number, '[^0-9]', '', 'g'), 4), '') END AS "callerLast4",
      CASE WHEN ${Boolean(id)} THEN transcript END AS transcript
    FROM reports
    ORDER BY started_at DESC, stream_sid DESC
  `;

  return (rows as ImpactRow[]).map((row) => ({
    ...row,
    sessions: numberOrNull(row.sessions),
    children: numberOrNull(row.children),
    hours: numberOrNull(row.hours),
  }));
}
