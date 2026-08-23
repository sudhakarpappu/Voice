import Image from "next/image";
import Link from "next/link";

export function SiteHeader() {
  return (
    <header className="border-b bg-background">
      <div className="mx-auto flex max-w-4xl items-center gap-6 px-8 py-4">
        <Link href="/internal/calls" className="flex items-center gap-3">
          <Image src="/brand/vika-logo.png" alt="Vismaya Kalike" width={140} height={30} priority />
        </Link>
        <nav className="flex items-center gap-4 text-sm font-medium text-muted-foreground">
          <Link href="/internal/calls" className="hover:text-foreground">
            Call Log
          </Link>
          <Link href="/internal/dashboard" className="hover:text-foreground">
            Dashboard
          </Link>
        </nav>
      </div>
    </header>
  );
}
