import { NextResponse } from "next/server";
import type { NextRequest } from "next/server";

const PROTECTED_PATHS = [
  "/assistant",
  "/dashboard",
  "/admin",
  "/quote",
  "/models",
  "/render",
  "/orders",
  "/production",
  "/production-confirmation",
  "/purchasing",
  "/inventory",
  "/master-data",
  "/door-cad",
];

export function proxy(request: NextRequest) {
  const { pathname } = request.nextUrl;
  const isProtected = PROTECTED_PATHS.some((path) => pathname.startsWith(path));
  if (!isProtected) return NextResponse.next();

  const token = request.cookies.get("auth_token")?.value;
  if (!token) {
    return NextResponse.redirect(new URL("/", request.url));
  }

  return NextResponse.next();
}

export const config = {
  matcher: [
    "/assistant/:path*",
    "/dashboard/:path*",
    "/admin/:path*",
    "/quote/:path*",
    "/models/:path*",
    "/render/:path*",
    "/orders/:path*",
    "/production/:path*",
    "/production-confirmation/:path*",
    "/purchasing/:path*",
    "/inventory/:path*",
    "/master-data/:path*",
    "/door-cad/:path*",
  ],
};
