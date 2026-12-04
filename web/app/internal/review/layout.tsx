import Link from "next/link";

// Plain light page on purpose: the review prototype is read-only and meant for
// reading calls on a phone or a laptop.
export default function ReviewLayout({ children }: { children: React.ReactNode }) {
  return (
    <div className="min-h-screen bg-white text-slate-900">
      <header className="border-b border-slate-200 bg-slate-50">
        <div className="mx-auto flex max-w-3xl items-center justify-between gap-4 px-4 py-3">
          <Link href="/internal/review" className="font-semibold">
            Call review
          </Link>
          <span className="text-xs text-slate-500">Read only</span>
        </div>
      </header>
      <main className="mx-auto max-w-3xl px-4 py-6">{children}</main>
    </div>
  );
}
