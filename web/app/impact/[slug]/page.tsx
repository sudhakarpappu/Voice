import { notFound } from "next/navigation";
import Image from "next/image";
import { getPublishedStoryBySlug } from "@/lib/db";

export const dynamic = "force-dynamic";

export default async function ImpactStoryPage({
  params,
}: {
  params: Promise<{ slug: string }>;
}) {
  const { slug } = await params;
  const story = await getPublishedStoryBySlug(slug);

  if (!story) {
    notFound();
  }

  return (
    <div className="mx-auto max-w-2xl space-y-8 p-8 py-16">
      <Image src="/brand/vika-logo.png" alt="Vismaya Kalike" width={180} height={38} priority />
      <div className="space-y-4">
        <h1 className="text-3xl font-semibold">{story.name_english}&apos;s story</h1>
        <p className="text-lg leading-relaxed">{story.impact_story}</p>
      </div>
      <div className="flex gap-10 border-t pt-6">
        <div>
          <p className="text-2xl font-semibold">{story.hours_taught ?? "—"}</p>
          <p className="text-sm text-muted-foreground">hours taught this week</p>
        </div>
        <div>
          <p className="text-2xl font-semibold">{story.students_count ?? "—"}</p>
          <p className="text-sm text-muted-foreground">students reached</p>
        </div>
      </div>
    </div>
  );
}
