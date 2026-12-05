import { ArrowLeft, ArrowRight } from "lucide-react";
import Link from "next/link";
import { impactHref, type Dataset, type ImpactFilters } from "@/lib/impact-metrics";

export function DatasetControls({ path, filters }: { path: string; filters: ImpactFilters }) {
  const demo = filters.data === "demo";
  return (
    <div className="impact-data">
      <span className={demo ? "impact-data-status is-demo" : "impact-data-status"}>
        <span aria-hidden="true" />{demo ? "Demo data" : "Real test calls"}
      </span>
      <div className="impact-data-switch" role="group" aria-label="Call dataset">
        <Link href={impactHref(path, { ...filters, data: "demo" })} aria-current={demo ? "true" : undefined}>Demo</Link>
        <Link href={impactHref(path, { ...filters, data: "real" })} aria-current={!demo ? "true" : undefined}>Real calls only</Link>
      </div>
    </div>
  );
}

export function BackLink({ href, children }: { href: string; children: React.ReactNode }) {
  return <Link className="impact-text-link impact-back" href={href}><ArrowLeft size={17} aria-hidden="true" />{children}</Link>;
}

export function CallLink({ href, children }: { href: string; children: React.ReactNode }) {
  return <Link className="impact-text-link" href={href}>{children}<ArrowRight size={17} aria-hidden="true" /></Link>;
}

export function DatasetNote({ data }: { data: Dataset }) {
  return <p className="impact-data-note">{data === "demo"
    ? "Illustrative figures from fictional facilitators and centres."
    : "Recorded test check-ins. Figures cover only what was captured."}</p>;
}
