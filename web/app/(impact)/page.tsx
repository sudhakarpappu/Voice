import { ArrowDown, ArrowRight, ArrowUpRight, AudioLines, BookOpen, Clock3, HeartHandshake, MapPin, Quote, UsersRound } from "lucide-react";
import Image from "next/image";
import Link from "next/link";
import { readImpactCalls } from "@/lib/impact";
import {
  countBy, formatImpactDate, formatImpactNumber, formatImpactWeek, impactHref,
  impactMetrics, impactTotal, matchingCalls, parseImpactFilters, recentWeeks,
} from "@/lib/impact-metrics";
import { CallLink, DatasetControls, DatasetNote } from "./impact-ui";

const metricIcons = [HeartHandshake, AudioLines, BookOpen, UsersRound, Clock3];

export default async function ImpactOverview({ searchParams }: PageProps<"/">) {
  const { data } = parseImpactFilters(await searchParams);
  const calls = await readImpactCalls(data);
  const weeks = recentWeeks(calls);
  const chartMax = Math.max(1, ...weeks.flatMap((week) => [week.calls, week.sessions]));
  const topics = countBy(calls, "topic");
  const centres = countBy(calls, "centre");
  const stories = calls.filter((call) => call.quote || call.story).slice(0, 3);
  const raised = matchingCalls(calls, { data, support: "raised" }).length;
  const followedUp = matchingCalls(calls, { data, support: "followed-up" }).length;
  const checkIns = impactHref("/check-ins", { data });

  return (
    <>
      <section className="impact-hero">
        <div className="impact-wrap impact-hero-inner">
          <div className="impact-hero-copy">
            <p className="impact-eyebrow"><span /> The ViKa impact report</p>
            <h1>Every week,<br />learning <em>takes root.</em></h1>
            <p>See how facilitators make space for curiosity across Karnataka, one learning centre and one weekly check-in at a time.</p>
            <a className="impact-primary" href="#overview">Explore the impact <ArrowDown size={17} aria-hidden="true" /></a>
          </div>
          <figure className="impact-hero-photo">
            <div>
              <Image src="/brand/learning-centre-art.webp" alt="A colourful drawing of a house and garden from a ViKa learning centre" fill sizes="(max-width: 720px) 92vw, (max-width: 1200px) 45vw, 560px" preload />
            </div>
            <figcaption><MapPin size={15} aria-hidden="true" /> From a Vismaya Kalike learning centre</figcaption>
          </figure>
        </div>
      </section>

      <section id="overview" className="impact-wrap impact-section impact-overview" aria-labelledby="overview-title">
        <div className="impact-section-head">
          <div>
            <h2 id="overview-title">Impact at a glance</h2>
            <DatasetNote data={data} />
          </div>
          <DatasetControls path="/" filters={{ data }} />
        </div>
        <div className="impact-metrics">
          {impactMetrics.map(({ key, label, note }, index) => {
            const Icon = metricIcons[index];
            return (
              <Link key={key} className="impact-metric" href={impactHref("/check-ins", { data, metric: key })} aria-describedby={`metric-${key}`}>
                <span className="impact-metric-top"><Icon size={20} aria-hidden="true" /><ArrowUpRight size={17} aria-hidden="true" /></span>
                <strong>{formatImpactNumber(impactTotal(calls, key))}</strong>
                <span>{label}</span>
                <span id={`metric-${key}`} hidden>{note}</span>
              </Link>
            );
          })}
        </div>
        <div className="impact-overview-foot">
          <p>Children reached sums reported group counts. Children can appear in multiple check-ins.</p>
          <CallLink href={checkIns}>Browse check-ins</CallLink>
        </div>
      </section>

      <section className="impact-wrap impact-section" id="learning" aria-label="Learning activity">
        <div className="impact-split">
          <article className="impact-panel impact-trend">
            <div className="impact-panel-head">
              <div><h2>Week by week</h2><p>Check-ins and classes in the latest six reporting weeks.</p></div>
            </div>
            {weeks.length ? (
              <>
                <div className="impact-chart-key"><span>Check-in calls</span><span>Class sessions</span></div>
                <div className="impact-chart">
                  {weeks.map((week) => (
                    <div className="impact-chart-week" key={week.week}>
                      <div className="impact-chart-bars">
                        {(["calls", "sessions"] as const).map((metric) => (
                          <Link key={metric} className={`impact-chart-bar is-${metric}`}
                            style={{ "--bar": `${week[metric] / chartMax * 100}%` } as React.CSSProperties}
                            href={impactHref("/check-ins", { data, metric, week: week.week })}
                            aria-label={`${week[metric]} ${metric === "calls" ? "check-in calls" : "class sessions"}, week of ${formatImpactDate(week.week)}`}>
                            <span aria-hidden="true">{week[metric]}</span>
                          </Link>
                        ))}
                      </div>
                      <span>{formatImpactWeek(week.week)}</span>
                    </div>
                  ))}
                </div>
                <p className="impact-chart-note">Select a bar to see the calls behind that week.</p>
              </>
            ) : <p className="impact-empty">Weekly activity will appear when calls are recorded.</p>}
          </article>
          <article className="impact-panel">
            <div className="impact-panel-head"><div><h2>What children explored</h2><p>Check-ins grouped by their main topic.</p></div></div>
            {topics.length ? (
              <ul className="impact-rank">
                {topics.map(([topic, count]) => (
                  <li key={topic}>
                    <Link href={impactHref("/check-ins", { data, topic })}>
                      <span>{topic}</span><strong>{formatImpactNumber(count)} <ArrowUpRight size={14} aria-hidden="true" /></strong>
                      <span className="impact-rank-track" aria-hidden="true"><i style={{ width: `${count / topics[0][1] * 100}%` }} /></span>
                    </Link>
                  </li>
                ))}
              </ul>
            ) : <p className="impact-empty">Topics will appear when a check-in includes them.</p>}
          </article>
        </div>
      </section>

      <section className="impact-field" id="stories" aria-labelledby="stories-title">
        <div className="impact-wrap impact-section">
          <div className="impact-section-head">
            <div><p className="impact-eyebrow"><span /> From the centres</p><h2 id="stories-title">In facilitators’ words</h2></div>
          </div>
          {stories.length ? (
            <div className="impact-stories">
              {stories.map((call) => (
                <article className="impact-story" key={call.id}>
                  <Quote size={25} aria-hidden="true" />
                  {call.quote ? <blockquote>“{call.quote}”</blockquote> : <p>{call.story}</p>}
                  <div>
                    <strong>{call.facilitator ?? "Facilitator"}</strong>
                    <span>{[call.centre, formatImpactDate(call.date)].filter(Boolean).join(" · ")}</span>
                  </div>
                  <CallLink href={impactHref(`/check-ins/${call.id}`, { data })}>Read the check-in</CallLink>
                </article>
              ))}
            </div>
          ) : <p className="impact-empty">Reviewed stories and quotes will appear here when they’re ready to share.</p>}
        </div>
      </section>

      <section className="impact-wrap impact-section impact-last" aria-label="Centre coverage and support">
        <div className="impact-split">
          <article className="impact-panel">
            <div className="impact-panel-head"><div><h2>Centre coverage</h2><p>Check-ins by learning centre.</p></div><MapPin size={22} aria-hidden="true" /></div>
            {centres.length ? (
              <ul className="impact-rows">
                {centres.map(([centre, count]) => (
                  <li key={centre}><Link href={impactHref("/check-ins", { data, centre })}><span>{centre}</span><strong>{count} <ArrowRight size={17} aria-hidden="true" /></strong></Link></li>
                ))}
              </ul>
            ) : <p className="impact-empty">Centre names have yet to be recorded for this dataset.</p>}
          </article>
          <article className="impact-panel impact-support">
            <div className="impact-panel-head"><div><h2>Support and follow-up</h2><p>What facilitators raised and where a response was recorded.</p></div><HeartHandshake size={25} aria-hidden="true" /></div>
            <ul className="impact-rows">
              <li><Link href={impactHref("/check-ins", { data, support: "raised" })}><span>Check-ins with issues raised</span><strong>{raised} <ArrowRight size={17} aria-hidden="true" /></strong></Link></li>
              <li><Link href={impactHref("/check-ins", { data, support: "followed-up" })}><span>Check-ins with follow-up recorded</span><strong>{followedUp} <ArrowRight size={17} aria-hidden="true" /></strong></Link></li>
            </ul>
          </article>
        </div>
      </section>
    </>
  );
}
