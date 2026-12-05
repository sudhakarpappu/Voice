import Link from "next/link";
import { notFound } from "next/navigation";
import { isFunderContentHidden } from "@/lib/impact";
import { formatDuration, formatTime, getReviewDetail } from "@/lib/review";
import { changeFunderVisibility } from "./actions";

export const dynamic = "force-dynamic";

const FIELD_LABELS: [string, string][] = [
  ["classes", "Classes"],
  ["minutes_per_class", "Minutes per class"],
  ["students_count", "Children per class"],
  ["hours_taught", "Hours taught"],
  ["taught", "Taught"],
  ["impact_story", "Highlight"],
];

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="mb-6">
      <h2 className="mb-2 text-base font-semibold">{title}</h2>
      {children}
    </section>
  );
}

function NotSaved({ what }: { what: string }) {
  return <p className="rounded bg-slate-50 p-3 text-sm text-slate-600">{what} is not saved for this call.</p>;
}

export default async function ReviewDetailPage({ params }: { params: Promise<{ streamSid: string }> }) {
  const { streamSid } = await params;
  const detail = await getReviewDetail(streamSid);
  if (!detail) notFound();
  const { call, turns, feedback } = detail;
  const funderContentHidden = await isFunderContentHidden(streamSid);

  return (
    <>
      <Link href="/internal/review" className="text-sm underline">
        All calls
      </Link>
      <h1 className="mb-1 mt-3 text-xl font-semibold">{formatTime(call.started_at)}</h1>
      <p className="mb-6 text-sm text-slate-600">
        {call.state} - duration {formatDuration(call.durationSeconds)} - status {call.rawStatus}
        {call.callerLast4 && ` - caller ends ${call.callerLast4}`}
        {call.needsReview && " - needs review"}
        {call.urgent && " - urgent"}
      </p>

      {funderContentHidden !== null && (
        <Section title="Funder visibility">
          <p className="mb-2 text-sm text-slate-600">
            {funderContentHidden
              ? "The story, quote and transcript are hidden from funders."
              : "Funders can see the saved story, quote and name-cleaned transcript when available."}
          </p>
          <form action={changeFunderVisibility.bind(null, streamSid, !funderContentHidden)}>
            <button type="submit" className="rounded border border-slate-300 px-3 py-2 text-sm font-medium hover:bg-slate-50">
              {funderContentHidden ? "Show content to funders" : "Hide content from funders"}
            </button>
          </form>
        </Section>
      )}

      <Section title="Staff summary">
        {call.summary ? <p className="text-sm">{call.summary}</p> : <NotSaved what="A staff summary" />}
      </Section>

      <Section title="Staff notes">
        {call.notes.length === 0 ? (
          <p className="text-sm text-slate-600">None.</p>
        ) : (
          <ul className="list-disc space-y-1 pl-5 text-sm">
            {call.notes.map((note, i) => (
              <li key={i}>{note}</li>
            ))}
          </ul>
        )}
      </Section>

      <Section title="Spoken recap">
        <NotSaved what="The spoken recap" />
      </Section>

      <Section title="Saved fields">
        {feedback ? (
          <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
            {FIELD_LABELS.map(([key, label]) => (
              <div key={key} className="contents">
                <dt className="text-slate-600">{label}</dt>
                <dd>{feedback[key] ?? "-"}</dd>
              </div>
            ))}
          </dl>
        ) : (
          <p className="text-sm text-slate-600">No answers were saved.</p>
        )}
      </Section>

      <Section title="Turn by turn">
        {turns.length === 0 ? (
          <NotSaved what="The transcript, with what was heard and the judge action," />
        ) : (
          <ol className="space-y-3">
            {turns.map((turn) => (
              <li key={turn.turn_index} className="rounded-lg border border-slate-200 p-3 text-sm">
                <p className="text-slate-600">Bot: {turn.question_text}</p>
                <p>Heard: {turn.raw_transcript}</p>
              </li>
            ))}
          </ol>
        )}
      </Section>
    </>
  );
}
