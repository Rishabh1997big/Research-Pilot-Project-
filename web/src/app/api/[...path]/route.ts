/**
 * Proxy: /api/* in this app -> the existing ResearchPilot API (FastAPI, default http://127.0.0.1:8000).
 *
 * The backend is unchanged: it has no CORS setting, so the browser talks to this same-origin route and the server
 * forwards the request. When the API runs with API_KEY set, put the same value in RESEARCHPILOT_API_KEY here: the key
 * is added on the server and never reaches the browser.
 *
 * Accounts: the sign-in cookie goes both ways (Cookie to the API, Set-Cookie back to the browser), and the browser's
 * Origin and Sec-Fetch-Site are passed on so the API can refuse forms sent by other websites. Report downloads keep
 * their file name (Content-Disposition).
 */

const BACKEND = (process.env.RESEARCHPILOT_API_URL ?? "http://127.0.0.1:8000").replace(/\/$/, "");
const API_KEY = process.env.RESEARCHPILOT_API_KEY?.trim();

async function forward(request: Request, params: Promise<{ path: string[] }>): Promise<Response> {
  const { path } = await params;
  const url = new URL(request.url);
  const target = `${BACKEND}/api/${path.map(encodeURIComponent).join("/")}${url.search}`;

  const headers = new Headers();
  const type = request.headers.get("content-type");
  if (type) headers.set("content-type", type);
  headers.set("accept", request.headers.get("accept") ?? "application/json");
  if (API_KEY) headers.set("x-api-key", API_KEY);
  for (const name of ["cookie", "origin", "sec-fetch-site"]) {
    const value = request.headers.get(name);
    if (value) headers.set(name, value);
  }

  const hasBody = !["GET", "HEAD"].includes(request.method);
  try {
    const response = await fetch(target, {
      method: request.method,
      headers,
      body: hasBody ? await request.text() : undefined,
      cache: "no-store",
    });
    const out = new Headers();
    const outType = response.headers.get("content-type");
    if (outType) out.set("content-type", outType);
    for (const cookie of response.headers.getSetCookie()) out.append("set-cookie", cookie);
    // retry-after for pauses; content-disposition and cache-control so a report download keeps its file name
    for (const name of ["retry-after", "content-disposition", "cache-control"]) {
      const value = response.headers.get(name);
      if (value) out.set(name, value);
    }
    if (outType?.startsWith("text/event-stream")) {
      // the live progress stream: pass it through as it arrives, never buffered or cached
      out.set("cache-control", "no-cache, no-transform");
      out.set("x-accel-buffering", "no");
    }
    return new Response(response.body, { status: response.status, headers: out });
  } catch {
    return Response.json(
      {
        detail: {
          code: "E_UNREACHABLE",
          message: "The research server is not reachable. Start it with: uv run uvicorn app.api.main:app",
        },
      },
      { status: 502 },
    );
  }
}

type Context = { params: Promise<{ path: string[] }> };

export async function GET(request: Request, { params }: Context) {
  return forward(request, params);
}
export async function POST(request: Request, { params }: Context) {
  return forward(request, params);
}
export async function PUT(request: Request, { params }: Context) {
  return forward(request, params);
}
export async function DELETE(request: Request, { params }: Context) {
  return forward(request, params);
}
export async function PATCH(request: Request, { params }: Context) {
  return forward(request, params);
}
