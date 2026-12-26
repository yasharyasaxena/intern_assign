import type { NextRequest } from "next/server";

type Context = { params: Promise<{ path: string[] }> };

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

async function proxy(request: NextRequest, { params }: Context) {
  const { path } = await params;
  const endpoint = path.join("/");
  const readable = ["workspace", "automation/status", "automation/health", "invoices/export"].includes(endpoint) ||
    /^invoices\/\d+\/messages$/.test(endpoint);
  const writable =
    /^reviews\/[a-zA-Z0-9_-]+\/resolve$/.test(endpoint) ||
    /^automation\/(start|pause|resume)$/.test(endpoint) ||
    /^automation\/jobs\/(inbound|outbound)\/\d+\/retry$/.test(endpoint) ||
    /^automation\/jobs\/inbound\/\d+\/dismiss$/.test(endpoint);

  if (!(request.method === "GET" ? readable : writable)) {
    return Response.json({ detail: "Unknown workspace endpoint." }, { status: 404 });
  }
  if (request.method === "POST") {
    const origin = request.headers.get("origin");
    const host = request.headers.get("host") ?? request.nextUrl.host;
    if (origin && origin !== `${request.nextUrl.protocol}//${host}`) {
      return Response.json({ detail: "Workspace actions require a same-origin request." }, { status: 403 });
    }
    if (request.headers.get("content-type")?.split(";")[0] !== "application/json") {
      return Response.json({ detail: "Workspace decisions require JSON." }, { status: 415 });
    }
  }

  try {
    const backend = new URL(`/api/v1/${endpoint}`, process.env.BACKEND_URL ?? "http://127.0.0.1:8000");
    const csv = endpoint === "invoices/export";
    if (csv) {
      for (const name of ["q", "status", "customer", "sort"]) {
        const value = request.nextUrl.searchParams.get(name);
        if (value) backend.searchParams.set(name, value);
      }
    }
    const body = request.method === "POST" ? await request.text() : undefined;
    const upstream = await fetch(backend, {
      method: request.method,
      body,
      headers: { accept: csv ? "text/csv" : "application/json", ...(body ? { "content-type": "application/json" } : {}) },
      cache: "no-store",
      redirect: "error",
      signal: AbortSignal.timeout(15000),
    });
    const headers = new Headers({
      "content-type": upstream.headers.get("content-type") ?? "application/json",
      "cache-control": "no-store",
    });
    const disposition = upstream.headers.get("content-disposition");
    if (csv && disposition) headers.set("content-disposition", disposition);
    return new Response(upstream.body, {
      status: upstream.status,
      headers,
    });
  } catch {
    return Response.json({ detail: "The agent API is unavailable." }, { status: 502 });
  }
}

export const GET = proxy;
export const POST = proxy;
