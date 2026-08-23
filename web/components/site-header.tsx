import Image from "next/image";
import Link from "next/link";

export function SiteHeader() {
  return (
    <header className="border-b bg-background">
      <div className="mx-auto flex max-w-4xl items-center gap-3 px-8 py-4">
        <Link href="/internal/calls" className="flex items-center gap-3">
          <Image
            src="/brand/vika-logo.png"
            alt="Vismaya Kalike"
            width={140}
            height={30}
            priority
          />
          <span className="h-5 w-px bg-border" />
          <span className="text-sm font-medium text-muted-foreground">Call Log</span>
        </Link>
      </div>
    </header>
  );
}
