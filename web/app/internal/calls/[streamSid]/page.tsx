import { notFound } from "next/navigation";
import { getCallDetail } from "@/lib/db";
import { publishStoryAction, unpublishStoryAction } from "@/lib/actions";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { SiteHeader } from "@/components/site-header";

export const dynamic = "force-dynamic";

export default async function CallDetailPage({
  params,
}: {
  params: Promise<{ streamSid: string }>;
}) {
  const { streamSid } = await params;
  const { call, turns, feedback } = await getCallDetail(streamSid);

  if (!call) {
    notFound();
  }

  return (
    <>
      <SiteHeader />
      <div className="mx-auto max-w-3xl space-y-6 p-8">
        <div>
          <h1 className="text-2xl font-semibold">Call {streamSid}</h1>
          <p className="text-sm text-muted-foreground">
            {new Date(call.started_at).toLocaleString()} — {call.status}
          </p>
        </div>

        {feedback && (
          <Card>
            <CardHeader>
              <CardTitle>Extracted summary</CardTitle>
            </CardHeader>
            <CardContent className="space-y-1 text-sm">
              <p>Name: {feedback.name_english} ({feedback.name_tamil})</p>
              <p>Hours taught: {feedback.hours_taught}</p>
              <p>Students: {feedback.students_count}</p>
              <p>Story: {feedback.impact_story ?? "—"}</p>
              <div className="flex items-center gap-3 pt-3">
                {feedback.published_slug ? (
                  <>
                    <Badge>Published</Badge>
                    <a
                      href={`/impact/${feedback.published_slug}`}
                      className="text-sm underline"
                      target="_blank"
                      rel="noreferrer"
                    >
                      View public page
                    </a>
                    <form action={unpublishStoryAction.bind(null, streamSid)}>
                      <button type="submit" className="text-sm text-destructive underline">
                        Unpublish
                      </button>
                    </form>
                  </>
                ) : (
                  feedback.impact_story && (
                    <form action={publishStoryAction.bind(null, streamSid)}>
                      <button
                        type="submit"
                        className="rounded bg-primary px-3 py-1.5 text-sm text-primary-foreground"
                      >
                        Publish to funders
                      </button>
                    </form>
                  )
                )}
              </div>
            </CardContent>
          </Card>
        )}

        <div className="space-y-4">
          <h2 className="text-lg font-semibold">Transcript</h2>
          {turns.length === 0 && (
            <p className="text-sm text-muted-foreground">No questions were answered on this call.</p>
          )}
          {turns.map((turn) => (
            <Card key={turn.turn_index}>
              <CardContent className="space-y-1 pt-6 text-sm">
                <p className="font-medium">Q: {turn.question_text}</p>
                <p>A: {turn.raw_transcript}</p>
              </CardContent>
            </Card>
          ))}
        </div>
      </div>
    </>
  );
}
