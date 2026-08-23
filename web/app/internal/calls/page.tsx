import Link from "next/link";
import { getCalls } from "@/lib/db";
import { Badge } from "@/components/ui/badge";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { SiteHeader } from "@/components/site-header";

export const dynamic = "force-dynamic";

const STATUS_VARIANT: Record<string, "default" | "secondary" | "destructive"> = {
  completed: "default",
  in_progress: "secondary",
  ended_by_caller: "secondary",
  idle_timeout: "destructive",
  disconnected: "destructive",
  abandoned: "destructive",
};

export default async function CallsPage() {
  const calls = await getCalls();

  return (
    <>
      <SiteHeader />
      <div className="mx-auto max-w-4xl p-8">
        <h1 className="mb-6 text-2xl font-semibold">Call log</h1>
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Started</TableHead>
              <TableHead>Caller</TableHead>
              <TableHead>Status</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {calls.map((call) => (
              <TableRow key={call.stream_sid}>
                <TableCell>{new Date(call.started_at).toLocaleString()}</TableCell>
                <TableCell>
                  <Link href={`/internal/calls/${call.stream_sid}`} className="underline">
                    {call.name_english ?? "Unknown"}
                  </Link>
                </TableCell>
                <TableCell>
                  <Badge variant={STATUS_VARIANT[call.status] ?? "secondary"}>{call.status}</Badge>
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </div>
    </>
  );
}
