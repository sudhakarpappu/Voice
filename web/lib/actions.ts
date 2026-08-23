"use server";

import { revalidatePath } from "next/cache";
import { publishStory, unpublishStory } from "@/lib/db";

export async function publishStoryAction(streamSid: string): Promise<void> {
  await publishStory(streamSid);
  revalidatePath(`/internal/calls/${streamSid}`);
  revalidatePath("/internal/dashboard");
}

export async function unpublishStoryAction(streamSid: string): Promise<void> {
  await unpublishStory(streamSid);
  revalidatePath(`/internal/calls/${streamSid}`);
  revalidatePath("/internal/dashboard");
}
