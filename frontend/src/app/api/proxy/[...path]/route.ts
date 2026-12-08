import { NextRequest, NextResponse } from "next/server";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

type RouteContext = {
  params: Promise<{ path: string[] }>;
};

type DuplexRequestInit = RequestInit & {
  duplex?: "half";
};

function getBackendUrl(): string {
  return (process.env.BACKEND_URL || "http://127.0.0.1:8000").replace(/\/+$/, "");
}

function getApiKey(): string {
  return process.env.API_KEY || "change-me-in-local-env";
}

function buildTargetUrl(pathSegments: string[], search: string): string | null {
  if (pathSegments.length === 0) {
    return null;
  }
  for (const segment of pathSegments) {
    if (!segment || segment === "." || segment === ".." || segment.includes("\\")) {
      return null;
    }
  }
  const joined = pathSegments.map((s) => encodeURIComponent(s)).join("/");
  return `${getBackendUrl()}/${joined}${search}`;
}

async function handleProxy(request: NextRequest, context: RouteContext): Promise<NextResponse> {
  const { path } = await context.params;
  const targetUrl = buildTargetUrl(path, request.nextUrl.search);

  if (!targetUrl) {
    return NextResponse.json(
      {
        error: {
          code: "INVALID_QUERY",
          message: "Invalid upstream proxy path.",
          details: null,
        },
      },
      { status: 400 },
    );
  }

  const headers = new Headers();
  const forwardHeaderNames = ["accept", "content-type", "content-disposition", "x-request-id"];
  for (const name of forwardHeaderNames) {
    const value = request.headers.get(name);
    if (value) {
      headers.set(name, value);
    }
  }
  headers.set("X-API-Key", getApiKey());

  const hasBody = request.method !== "GET" && request.method !== "HEAD" && request.body !== null;

  const init: DuplexRequestInit = {
    method: request.method,
    headers,
    cache: "no-store",
  };

  if (hasBody && request.body) {
    init.body = request.body;
    init.duplex = "half";
  }

  try {
    const upstream = await fetch(targetUrl, init);
    const responseHeaders = new Headers();
    const passThroughHeaders = [
      "content-type",
      "content-disposition",
      "content-length",
      "cache-control",
      "x-request-id",
    ];
    for (const name of passThroughHeaders) {
      const val = upstream.headers.get(name);
      if (val) {
        responseHeaders.set(name, val);
      }
    }

    return new NextResponse(upstream.body, {
      status: upstream.status,
      statusText: upstream.statusText,
      headers: responseHeaders,
    });
  } catch (err) {
    const message = err instanceof Error ? err.message : "Failed to reach backend service";
    return NextResponse.json(
      {
        error: {
          code: "SERVICE_UNAVAILABLE",
          message: `Upstream API unreachable: ${message}`,
          details: { upstream_path: `/${path.join("/")}` },
        },
      },
      { status: 502 },
    );
  }
}

export async function GET(request: NextRequest, context: RouteContext): Promise<NextResponse> {
  return handleProxy(request, context);
}

export async function POST(request: NextRequest, context: RouteContext): Promise<NextResponse> {
  return handleProxy(request, context);
}

export async function PATCH(request: NextRequest, context: RouteContext): Promise<NextResponse> {
  return handleProxy(request, context);
}

export async function DELETE(request: NextRequest, context: RouteContext): Promise<NextResponse> {
  return handleProxy(request, context);
}
