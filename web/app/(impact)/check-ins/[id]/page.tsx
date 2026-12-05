import { notFound } from "next/navigation";
import { readImpactCalls } from "@/lib/impact";
import { formatImpactDate, formatImpactNumber, impactHref, parseImpactFilters } from "@/lib/impact-metrics";
import { BackLink, DatasetNote } from "../../impact-ui";

export default async function CheckInDetail({ params, searchParams }: PageProps<"/check-ins/[id]">) {
  const [{ id }, query] = await Promise.all([params, searchParams]);
  if (!/^[a-f0-9]{32}$/.test(id)) notFound();

  const filters = parseImpactFilters(query);
  const [call] = await readImpactCalls(filters.data, id);
  if (!call) notFound();
  const headline = call.facilitator ? `${call.facilitator}’s check-in` : "Weekly check-in";

  return (
    <div className="impact-wrap impact-subpage">
      <BackLink href={impactHref("/check-ins", filters)}>Back to check-ins</BackLink>
      <header className="impact-detail-head">
        <p className={filters.data === "demo" ? "impact-data-status is-demo" : "impact-data-status"}>
          <span aria-hidden="true" />{filters.data === "demo" ? "Demo data" : "Real test call"}
        </p>
        <h1>{headline}</h1>
        <p>{[formatImpactDate(call.date), call.centre, call.callerLast4 && `Caller ending in ${call.callerLast4}`].filter(Boolean).join(" · ")}</p>
        <DatasetNote data={filters.data} />
      </header>

      <div className="impact-detail-grid">
        <article className="impact-panel">
          <h2>What was reported</h2>
          <dl className="impact-detail-facts">
            <div><dt>Class sessions held</dt><dd>{formatImpactNumber(call.sessions)}</dd></div>
            <div><dt>Children reported</dt><dd>{formatImpactNumber(call.children)}</dd></div>
            <div><dt>Hours taught</dt><dd>{call.hours === null ? "Not asked in this call" : formatImpactNumber(call.hours)}</dd></div>
            <div><dt>Topic</dt><dd>{call.topic ?? "Unrecorded"}</dd></div>
          </dl>
        </article>
        <article className="impact-panel impact-detail-story">
          <h2>The week’s story</h2>
          <p>{call.story ?? "A shareable story is unavailable for this call."}</p>
          {call.quote && <blockquote>“{call.quote}”</blockquote>}
          {call.issue && (
            <>
              <h3>Issue raised</h3>
              <p>{call.issue}</p>
              <h3>Follow-up</h3>
              <p>{call.followUp ?? "A follow-up has yet to be recorded."}</p>
            </>
          )}
        </article>
      </div>
      <section className="impact-panel impact-transcript" aria-labelledby="transcript-title">
        <h2 id="transcript-title">Call transcript</h2>
        {call.transcript?.length ? (
          <ol>
            {call.transcript.map((turn, index) => (
              <li key={index}>
                {turn.question && <div><strong>Voice assistant</strong><p>{turn.question}</p></div>}
                {turn.answer && <div><strong>Facilitator</strong><p>{turn.answer}</p></div>}
              </li>
            ))}
          </ol>
        ) : <p>A shareable transcript is unavailable for this call.</p>}
      </section>
    </div>
  );
}
