import { NextRequest, NextResponse } from "next/server";

export function middleware(req: NextRequest) {
  if (req.nextUrl.pathname === "/internal/login") {
    return NextResponse.next();
  }

  const session = req.cookies.get("internal_session")?.value;
  if (session !== process.env.INTERNAL_PASSWORD) {
    return NextResponse.redirect(new URL("/internal/login", req.url));
  }

  return NextResponse.next();
}

export const config = {
  matcher: "/internal/:path*",
};
