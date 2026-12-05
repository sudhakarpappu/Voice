export type TranscriptTurn = { question: string; answer: string };

type SavedContent = {
  note: string | null;
  highlight: string | null;
  story: string | null;
  quote: string | null;
  issue: string | null;
  followUp: string | null;
  transcript: TranscriptTurn[] | null;
  conversation: TranscriptTurn[] | null;
  facilitatorNames: (string | null)[];
  hidden: boolean;
};

export function numberOrNull(value: number | null): number | null {
  return value !== null && Number.isFinite(value) && value >= 0 ? value : null;
}

export function teachingHours(reported: number | null, sessions: number | null, minutesPerClass: number | null) {
  const hours = numberOrNull(reported);
  if (hours !== null) return hours;
  if (sessions === null || minutesPerClass === null) return null;
  return numberOrNull(sessions * minutesPerClass / 60);
}

function removeIdentifiers(text: string, names: (string | null)[]) {
  let safe = text.normalize("NFC")
    .replace(/\+?\p{Nd}(?:[ .()-]*\p{Nd}){7,}/gu, "[phone number]")
    .replace(/[\w.+-]+@[\w.-]+\.[a-z]{2,}/gi, "[email address]");
  const knownNames = [...new Set(names.map((name) => name?.normalize("NFC").trim() ?? ""))]
    .filter((name) => name.length >= 2)
    .sort((a, b) => b.length - a.length);
  for (const name of knownNames) {
    const escaped = name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    safe = safe.replace(new RegExp("(?<![\\p{L}\\p{M}])" + escaped, "giu"), "[facilitator]");
  }
  return safe;
}

export function impactContent(row: SavedContent) {
  const lines = row.note?.split("\n") ?? [];
  const saved = (prefix: string) => lines.find((line) => line.startsWith(prefix))?.slice(prefix.length).trim() || null;
  const summary = saved("Call summary: ");
  const clean = (text: string | null) => text ? removeIdentifiers(text, row.facilitatorNames) : null;
  const issue = row.issue ?? saved("Issue raised: ");
  const issueRecorded = Boolean(issue || saved("Urgent: ") || saved("Urgent (in call): "));
  const followUp = row.followUp ?? saved("Follow-up recorded: ");
  const story = row.story ?? summary ?? row.highlight;
  const quote = row.quote ?? saved("Quotes: ")?.split(" | ")[0] ?? null;
  // A saved extraction summary identifies the live conversation that went
  // through child-name redaction. Older or failed extractions stay in staff review.
  const turns = row.transcript ?? (summary ? row.conversation : null);

  return {
    story: row.hidden ? null : clean(story),
    quote: row.hidden ? null : clean(quote),
    issue: issueRecorded ? (!row.hidden && clean(issue)) || "A support issue was raised during this check-in." : null,
    followUp: !row.hidden ? clean(followUp) : followUp ? "A follow-up was recorded." : null,
    transcript: row.hidden ? null : turns?.map(({ question, answer }) => ({
      question: clean(question) ?? "",
      answer: clean(answer) ?? "",
    })) ?? null,
  };
}
