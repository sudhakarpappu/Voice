"use server";

import { revalidatePath } from "next/cache";
import { cookies } from "next/headers";
import { impactEnabled, setFunderContentHidden } from "@/lib/impact";

export async function changeFunderVisibility(streamSid: string, hidden: boolean) {
  const password = process.env.INTERNAL_PASSWORD;
  if (!password || (await cookies()).get("internal_session")?.value !== password || !impactEnabled()) {
    throw new Error("Staff access is required.");
  }
  if (typeof streamSid !== "string" || streamSid.length === 0 || streamSid.length > 512 || typeof hidden !== "boolean") {
    throw new Error("Invalid visibility change.");
  }
  await setFunderContentHidden(streamSid, hidden);
  revalidatePath(`/internal/review/${encodeURIComponent(streamSid)}`);
  revalidatePath("/");
  revalidatePath("/check-ins/[id]", "page");
}
