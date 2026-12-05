import { ArrowRight, CalendarDays } from "lucide-react";
import Link from "next/link";
import { readImpactCalls } from "@/lib/impact";
import {
  formatImpactDate, formatImpactNumber, impactHref, impactMetrics, impactTotal,
  matchingCalls, parseImpactFilters,
} from "@/lib/impact-metrics";
import { BackLink, CallLink, DatasetControls } from "../impact-ui";

export default async function CheckIns({ searchParams }: PageProps<"/check-ins">) {
  const filters = parseImpactFilters(await searchParams);
  const { data, metric, week, centre, topic, support } = filters;
  const rows = matchingCalls(await readImpactCalls(data), filters);
  const definition = impactMetrics.find(({ key }) => key === metric);
  const title = definition?.label ?? centre ?? topic ?? (support === "raised"
    ? "Issues raised" : support === "followed-up" ? "Follow-up recorded" : "Weekly check-ins");
  const listSubtitle = [
    week ? `Week of ${formatImpactDate(week)}` : null,
    `${formatImpactNumber(rows.length)} ${rows.length === 1 ? "check-in" : "check-ins"}`,
  ].filter(Boolean).join(" · ");
  const filtered = metric || week || centre || topic || support;

  return (
    <div className="impact-wrap impact-subpage">
      <BackLink href={impactHref("/", { data })}>Impact overview</BackLink>
      <div className="impact-section-head">
        <div>
          <p className="impact-eyebrow"><span /> Call records</p>
          <h1>{title}</h1>
          <p>{listSubtitle}</p>
        </div>
        <DatasetControls path="/check-ins" filters={filters} />
      </div>
      {definition && (
        <div className="impact-list-total">
          <strong>{formatImpactNumber(impactTotal(rows, definition.key))}</strong>
          <p>{definition.note}</p>
        </div>
      )}
      {filtered && <CallLink href={impactHref("/check-ins", { data })}>Clear filters</CallLink>}
      {rows.length ? (
        <ul className="impact-call-list">
          {rows.map((call) => (
            <li key={call.id}>
              <Link href={impactHref(`/check-ins/${call.id}`, filters)}>
                <CalendarDays size={23} aria-hidden="true" className="impact-call-icon" />
                <div className="impact-call-text">
                  <strong>{call.facilitator ?? "Facilitator check-in"}</strong>
                  <span>{[formatImpactDate(call.date), call.centre, call.topic].filter(Boolean).join(" · ")}</span>
                </div>
                {metric && (metric === "sessions" || metric === "children" || metric === "hours") && (
                  <span className="impact-call-value">{formatImpactNumber(call[metric])}</span>
                )}
                <ArrowRight size={19} aria-hidden="true" />
              </Link>
            </li>
          ))}
        </ul>
      ) : <p className="impact-empty">{filtered ? "No check-ins match these filters." : "No check-ins have been recorded in this dataset yet."}</p>}
    </div>
  );
}
