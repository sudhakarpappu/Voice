import Link from "next/link";
import { formatDuration, formatTime, listReviewCalls, type ReviewCall } from "@/lib/review";

export const dynamic = "force-dynamic";

const STATE_STYLE: Record<ReviewCall["state"], string> = {
  completed: "bg-green-100 text-green-900",
  dropped: "bg-red-100 text-red-900",
  "in progress": "bg-slate-100 text-slate-800",
};

export default async function ReviewListPage() {
  const calls = await listReviewCalls();
  return (
    <>
      <h1 className="mb-1 text-xl font-semibold">Calls, newest first</h1>
      <p className="mb-4 text-sm text-slate-600">Times are India time. Tap a call to read it.</p>
      {calls.length === 0 && <p className="text-sm text-slate-600">No calls yet.</p>}
      <ul className="space-y-3">
        {calls.map((call) => (
          <li key={call.stream_sid}>
            <Link
              href={`/internal/review/${call.stream_sid}`}
              className="block rounded-lg border border-slate-200 p-3 hover:bg-slate-50"
            >
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-medium">{formatTime(call.started_at)}</span>
                <span className={`rounded px-2 py-0.5 text-xs ${STATE_STYLE[call.state]}`}>{call.state}</span>
                {call.needsReview && <span className="rounded bg-amber-100 px-2 py-0.5 text-xs text-amber-900">needs review</span>}
                {call.urgent && <span className="rounded bg-red-600 px-2 py-0.5 text-xs text-white">urgent</span>}
              </div>
              <div className="mt-1 text-sm text-slate-600">
                {call.callerLast4 && <>Caller ends {call.callerLast4} - </>}
                Duration {formatDuration(call.durationSeconds)} - language not recorded
              </div>
              {call.summary && <p className="mt-2 text-sm">{call.summary}</p>}
            </Link>
          </li>
        ))}
      </ul>
    </>
  );
}
