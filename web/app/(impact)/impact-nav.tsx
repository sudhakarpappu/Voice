"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { impactHref, parseImpactFilters } from "@/lib/impact-metrics";

export function ImpactNav() {
  const query = useSearchParams();
  const { data } = parseImpactFilters({ data: query.get("data") ?? undefined });
  const home = impactHref("/", { data });

  return (
    <nav aria-label="Impact portal">
      <Link href={`${home}#overview`}>Overview</Link>
      <Link href={`${home}#learning`}>Learning</Link>
      <Link href={`${home}#stories`}>Stories</Link>
    </nav>
  );
}
