import { neon } from "@neondatabase/serverless";

const connection = process.env.TEST_DATABASE_URL;
if (!connection || new URL(connection).pathname !== "/vismaye_live_test") {
  throw new Error("Set TEST_DATABASE_URL to the vismaye_live_test database.");
}

const centres = ["Paper Kite", "River Lantern", "Seed Library", "Moon Garden", "Mango Workshop"];
const facilitators = ["Mira", "Ila", "Tara", "Avi", "Rumi", "Neel", "Ovi", "Ina", "Kavi", "Sumi", "Anu", "Ria", "Nila", "Isha", "Ravi", "Jaya", "Zia", "Adi"];
const themes = [
  ["Reading & storytelling", "Retelling a story in their own words", "A child who usually listens quietly volunteered to tell the ending, and the group asked for another reading circle.", "They took the book home to tell the story again."],
  ["Numeracy", "Counting and grouping with seeds", "Children sorted seeds in small groups, then explained to one another why different arrangements still gave the same total.", "Once we used seeds, everyone had a way to show how they counted."],
  ["Science & discovery", "Testing which objects float in water", "The group predicted which objects would float, recorded what happened, and changed their explanations when the results surprised them.", "They asked if we could test their ideas again next week."],
  ["Art & making", "Drawing and describing a place in the neighbourhood", "Children shared materials and worked in pairs to make a map of the places they know. Several added drawings after hearing a partner’s ideas.", "The drawings gave quieter children a way into the conversation."],
  ["Play & movement", "Making up rules for a group game", "The group tried different rules so that everyone could join the game. Each round ended with children suggesting what to change next.", "The group changed the rules so everyone could take a turn."],
];
const issues = [
  ["Shared readers were wearing out.", "Replacement copies were sent to the centre."],
  ["The centre needed supplies for a hands-on science session.", "The facilitator received a materials kit."],
  ["Evening activities needed better lighting.", "The centre arranged to use the brighter room."],
  ["A second set of art materials was requested.", null],
];
const weekCounts = [10, 13, 14, 18, 17, 22];
const reports = weekCounts.flatMap((count, week) => Array.from({ length: count }, (_, index) => {
  const seq = weekCounts.slice(0, week).reduce((total, previous) => total + previous, index);
  const facilitatorIndex = (index + week * 3) % facilitators.length;
  const centre = centres[Math.floor(facilitatorIndex / 4)];
  const facilitator = facilitators[facilitatorIndex];
  const [topic, activity, story, quote] = themes[[0, 1, 0, 2, 1, 3, 0, 2, 4, 1, 3, 0, 4][(index + week * 4) % 13]];
  const sessions = 2 + (index * 3 + week) % 5;
  const children = 8 + (index * 7 + week * 3) % 21;
  const minutes = [40, 45, 50, 60][(index + week) % 4];
  const [issue, followUp] = seq % 7 === 0 ? issues[Math.floor(seq / 7) % issues.length] : [null, null];
  const date = new Date(Date.UTC(2026, 9, 26 + week * 7 + index % 5, 12, index * 2));
  return {
    stream_sid: `impact-demo-${String(seq + 1).padStart(3, "0")}`,
    started_at: date.toISOString(),
    ended_at: new Date(date.valueOf() + 245_000).toISOString(),
    facilitator, centre, topic, activity, sessions, children, minutes, story, quote,
    issue, follow_up: followUp,
    transcript: [
      { question: "How did learning go this week?", answer: `We held ${sessions} sessions with ${children} children. We explored ${activity.charAt(0).toLowerCase()}${activity.slice(1)}.` },
      { question: "What stood out to you?", answer: quote },
      ...(issue ? [{ question: "Did you need any support?", answer: issue }] : []),
    ],
  };
}));

const sql = neon(connection);
try {
  await sql.transaction([
    sql`DO $$
      BEGIN
        IF current_database() <> 'vismaye_live_test' THEN RAISE EXCEPTION 'Test database required'; END IF;
      END $$`,
    sql`SELECT pg_advisory_xact_lock(hashtext('impact-demo-seed'))`,
    sql`CREATE TABLE IF NOT EXISTS impact_call_reports (
      stream_sid text PRIMARY KEY REFERENCES calls(stream_sid) ON DELETE CASCADE,
      facilitator text,
      centre text,
      topic text,
      story text,
      quote text,
      issue text,
      follow_up text,
      transcript jsonb CHECK (transcript IS NULL OR jsonb_typeof(transcript) = 'array')
    )`,
    sql`ALTER TABLE impact_call_reports ADD COLUMN IF NOT EXISTS hidden_from_funders boolean NOT NULL DEFAULT false`,
    sql`INSERT INTO calls (stream_sid, status, started_at, ended_at)
      SELECT stream_sid, 'completed', started_at, ended_at
      FROM jsonb_to_recordset(${JSON.stringify(reports)}::jsonb)
        AS demo(stream_sid text, started_at timestamp, ended_at timestamp)
      ON CONFLICT (stream_sid) DO UPDATE SET started_at = EXCLUDED.started_at, ended_at = EXCLUDED.ended_at`,
    sql`INSERT INTO feedback (stream_sid, name_english, classes, students_count, minutes_per_class, taught, impact_story)
      SELECT stream_sid, facilitator, sessions, children, minutes, activity, story
      FROM jsonb_to_recordset(${JSON.stringify(reports)}::jsonb)
        AS demo(stream_sid text, facilitator text, sessions integer, children integer, minutes integer, activity text, story text)
      ON CONFLICT (stream_sid) DO UPDATE SET name_english = EXCLUDED.name_english, classes = EXCLUDED.classes,
        students_count = EXCLUDED.students_count, minutes_per_class = EXCLUDED.minutes_per_class,
        taught = EXCLUDED.taught, impact_story = EXCLUDED.impact_story`,
    sql`INSERT INTO impact_call_reports (stream_sid, facilitator, centre, topic, story, quote, issue, follow_up, transcript)
      SELECT stream_sid, facilitator, centre, topic, story, quote, issue, follow_up, transcript
      FROM jsonb_to_recordset(${JSON.stringify(reports)}::jsonb)
        AS demo(stream_sid text, facilitator text, centre text, topic text, story text, quote text, issue text, follow_up text, transcript jsonb)
      ON CONFLICT (stream_sid) DO UPDATE SET facilitator = EXCLUDED.facilitator, centre = EXCLUDED.centre,
        topic = EXCLUDED.topic, story = EXCLUDED.story, quote = EXCLUDED.quote, issue = EXCLUDED.issue,
        follow_up = EXCLUDED.follow_up, transcript = EXCLUDED.transcript`,
  ]);
  console.log(`Seeded ${reports.length} fictional check-ins in vismaye_live_test.`);
} catch {
  console.error("Demo seed failed. Check the connection and live-test schema.");
  process.exitCode = 1;
}
