export const impactMetrics = [
  { key: "facilitators", label: "Facilitators reached", note: "Distinct facilitators identified in the call records." },
  { key: "calls", label: "Check-in calls", note: "Weekly calls that captured a report or reached completion." },
  { key: "sessions", label: "Class sessions held", note: "Sum of class sessions reported during check-ins." },
  { key: "children", label: "Children reached", note: "Reported group counts. Children may appear in more than one week." },
  { key: "hours", label: "Hours taught", note: "Reported teaching time or sessions multiplied by minutes per class." },
] as const;

export type Metric = (typeof impactMetrics)[number]["key"];
export type Dataset = "demo" | "real";
type Query = Record<string, string | string[] | undefined>;

export type ImpactCall = {
  id: string;
  date: string;
  week: string;
  facilitatorKey: string | null;
  facilitator: string | null;
  centre: string | null;
  topic: string | null;
  sessions: number | null;
  children: number | null;
  hours: number | null;
  story: string | null;
  quote: string | null;
  issue: string | null;
  followUp: string | null;
};

export type ImpactFilters = {
  data: Dataset;
  metric?: Metric;
  week?: string;
  centre?: string;
  topic?: string;
  support?: "raised" | "followed-up";
};

export function parseImpactFilters(query: Query): ImpactFilters {
  const metric = impactMetrics.find((item) => item.key === query.metric)?.key;
  return {
    data: query.data === "real" ? "real" : "demo",
    metric,
    week: typeof query.week === "string" && /^\d{4}-\d{2}-\d{2}$/.test(query.week) ? query.week : undefined,
    centre: typeof query.centre === "string" ? query.centre : undefined,
    topic: typeof query.topic === "string" ? query.topic : undefined,
    support: query.support === "raised" || query.support === "followed-up" ? query.support : undefined,
  };
}

export function impactHref(path: string, filters: ImpactFilters = { data: "demo" }) {
  const query = new URLSearchParams();
  if (filters.data === "real") query.set("data", "real");
  for (const key of ["metric", "week", "centre", "topic", "support"] as const) {
    const value = filters[key];
    if (value) query.set(key, value);
  }
  return query.size ? `${path}?${query}` : path;
}

function contributes(call: ImpactCall, metric: Metric) {
  if (metric === "calls") return true;
  if (metric === "facilitators") return Boolean(call.facilitatorKey);
  return call[metric] !== null;
}

export function matchingCalls(calls: ImpactCall[], filters: ImpactFilters) {
  return calls.filter((call) =>
    (!filters.metric || contributes(call, filters.metric)) &&
    (!filters.week || call.week === filters.week) &&
    (!filters.centre || call.centre === filters.centre) &&
    (!filters.topic || call.topic === filters.topic) &&
    (!filters.support || (filters.support === "raised" ? call.issue : call.issue && call.followUp)),
  );
}

export function impactTotal(calls: ImpactCall[], metric: Metric) {
  if (metric === "calls") return calls.length;
  if (metric === "facilitators") return new Set(calls.flatMap((call) => call.facilitatorKey ? [call.facilitatorKey] : [])).size;
  return calls.reduce((total, call) => total + (call[metric] ?? 0), 0);
}

export function countBy(calls: ImpactCall[], field: "topic" | "centre") {
  const counts = new Map<string, number>();
  for (const call of calls) {
    const value = call[field];
    if (value) counts.set(value, (counts.get(value) ?? 0) + 1);
  }
  return [...counts].sort(([a, countA], [b, countB]) => countB - countA || a.localeCompare(b));
}

export function recentWeeks(calls: ImpactCall[]) {
  if (!calls.length) return [];
  const latest = new Date(`${calls[0].week}T00:00:00Z`);
  return Array.from({ length: 6 }, (_, index) => {
    const start = new Date(latest);
    start.setUTCDate(latest.getUTCDate() - (5 - index) * 7);
    const week = start.toISOString().slice(0, 10);
    const reports = calls.filter((call) => call.week === week);
    return { week, calls: reports.length, sessions: impactTotal(reports, "sessions") };
  });
}

const dateFormatter = new Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata", day: "numeric", month: "short", year: "numeric" });
const weekFormatter = new Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata", day: "numeric", month: "short" });
const numberFormatter = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 1 });

export const formatImpactDate = (value: string) => dateFormatter.format(new Date(value));
export const formatImpactWeek = (value: string) => weekFormatter.format(new Date(value));
export const formatImpactNumber = (value: number | null) => value === null ? "—" : numberFormatter.format(value);
