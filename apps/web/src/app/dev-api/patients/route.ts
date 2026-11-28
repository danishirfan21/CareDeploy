import { NextResponse } from "next/server";

/**
 * Server-side proxy for the dev scheduling console's patient search.
 *
 * The patient directory on the API is a trusted-worker route (it requires the worker secret). The
 * browser must never hold that secret, so the console calls this handler instead, and the secret
 * lives only in a server-side environment variable (`CAREDEPLOY_DEV_WORKER_SECRET`, deliberately
 * not `NEXT_PUBLIC_`). Like the /dev pages, it answers 404 in a production build unless dev pages
 * are explicitly enabled. This is a development convenience over synthetic data, not a
 * production access-control design.
 */
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const API = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

function err(status: number, code: string, message: string) {
  return NextResponse.json({ error: { code, message } }, { status });
}

export async function GET(request: Request) {
  if (
    process.env.NODE_ENV === "production" &&
    process.env.NEXT_PUBLIC_ENABLE_DEV_PAGES !== "1"
  ) {
    return new NextResponse(null, { status: 404 });
  }
  const secret = process.env.CAREDEPLOY_DEV_WORKER_SECRET;
  if (!secret) {
    return err(
      503,
      "dev_lookup_not_configured",
      "Patient search needs CAREDEPLOY_DEV_WORKER_SECRET set for the web server.",
    );
  }
  const params = new URL(request.url).searchParams;
  const clinic = params.get("clinic") ?? "";
  const name = params.get("name") ?? "";
  if (!UUID.test(clinic) || name.trim().length < 2 || name.length > 100) {
    return err(422, "invalid_input", "Provide a clinic and a name to search.");
  }
  try {
    const upstream = await fetch(
      `${API}/api/clinics/${clinic}/patients?name=${encodeURIComponent(name)}`,
      { headers: { "X-Voice-Worker-Secret": secret }, cache: "no-store" },
    );
    const body: unknown = await upstream.json().catch(() => null);
    if (!upstream.ok) {
      return err(upstream.status, "lookup_failed", "Patient search failed.");
    }
    return NextResponse.json(body);
  } catch {
    return err(502, "api_unreachable", "Could not reach the API.");
  }
}
