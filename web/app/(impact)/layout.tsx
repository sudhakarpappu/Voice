import Link from "next/link";
import Image from "next/image";
import { ArrowUpRight } from "lucide-react";
import { redirect } from "next/navigation";
import { impactEnabled } from "@/lib/impact";
import { ImpactNav } from "./impact-nav";
import "./impact.css";

export const dynamic = "force-dynamic";

export const metadata = {
  title: "ViKa Impact | Vismaya Kalike",
  description: "See what community-led learning looks like, week by week.",
  robots: { index: false, follow: false },
};

export default function ImpactLayout({ children }: { children: React.ReactNode }) {
  if (!impactEnabled()) redirect("/internal/calls");

  return (
    <div className="impact">
      <a className="impact-skip" href="#main">Skip to content</a>
      <header className="impact-header">
        <div className="impact-wrap impact-header-inner">
          <Link href="/" aria-label="Vismaya Kalike impact overview">
            <Image src="/brand/vika-logo.png" alt="Vismaya Kalike" width={168} height={36} priority />
          </Link>
          <ImpactNav />
          <a className="impact-outline impact-give" href="https://www.vismayakalike.org/en/donate">
            Support ViKa <ArrowUpRight size={15} aria-hidden="true" />
          </a>
        </div>
      </header>
      <main id="main">{children}</main>
      <footer className="impact-footer">
        <div className="impact-wrap impact-footer-inner">
          <Link href="/" aria-label="Vismaya Kalike impact overview">
            <Image src="/brand/vika-logo.png" alt="Vismaya Kalike" width={140} height={30} />
          </Link>
          <p>Community-led learning in Karnataka</p>
          <a href="https://www.vismayakalike.org/en">About ViKa <ArrowUpRight size={15} aria-hidden="true" /></a>
        </div>
      </footer>
    </div>
  );
}
