import Link from "next/link";
import { getAggregateStats, getFeaturedStories } from "@/lib/db";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { SiteHeader } from "@/components/site-header";

export const dynamic = "force-dynamic";

export default async function DashboardPage() {
  const stats = await getAggregateStats();
  const stories = await getFeaturedStories();

  return (
    <>
      <SiteHeader />
      <div className="mx-auto max-w-4xl space-y-8 p-8">
        <h1 className="text-2xl font-semibold">Impact dashboard</h1>

        <div className="grid grid-cols-3 gap-4">
          <Card>
            <CardHeader>
              <CardTitle className="text-sm font-normal text-muted-foreground">Responses collected</CardTitle>
            </CardHeader>
            <CardContent>
              <p className="text-3xl font-semibold">{stats.total_responses}</p>
            </CardContent>
          </Card>
          <Card>
            <CardHeader>
              <CardTitle className="text-sm font-normal text-muted-foreground">Hours taught</CardTitle>
            </CardHeader>
            <CardContent>
              <p className="text-3xl font-semibold">{stats.total_hours}</p>
            </CardContent>
          </Card>
          <Card>
            <CardHeader>
              <CardTitle className="text-sm font-normal text-muted-foreground">Students reached</CardTitle>
            </CardHeader>
            <CardContent>
              <p className="text-3xl font-semibold">{stats.total_students}</p>
            </CardContent>
          </Card>
        </div>

        <div className="space-y-4">
          <h2 className="text-lg font-semibold">Featured stories</h2>
          {stories.length === 0 && (
            <p className="text-sm text-muted-foreground">
              No stories published yet. Publish one from a call&apos;s detail page.
            </p>
          )}
          {stories.map((story) => (
            <Card key={story.slug}>
              <CardContent className="space-y-1 pt-6 text-sm">
                <p className="font-medium">{story.name_english}</p>
                <p className="text-muted-foreground">{story.impact_story}</p>
                <Link href={`/impact/${story.slug}`} className="underline" target="_blank">
                  View public page →
                </Link>
              </CardContent>
            </Card>
          ))}
        </div>
      </div>
    </>
  );
}
