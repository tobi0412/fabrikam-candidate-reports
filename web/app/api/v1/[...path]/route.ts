type RouteContext = { params: Promise<{ path: string[] }> };

async function proxy(request: Request, { params }: RouteContext) {
  const { path } = await params;
  const source = new URL(request.url);
  const upstream = new URL(process.env.API_UPSTREAM ?? "http://127.0.0.1:8000");
  upstream.pathname = "/api/v1/" + path.map(encodeURIComponent).join("/");
  upstream.search = source.search;
  const headers = new Headers();
  const identityHeader =
    process.env.PORTAL_AUTH_MODE === "entra"
      ? "x-ms-client-principal"
      : "cookie";
  for (const name of [
    identityHeader,
    "origin",
    "content-type",
    "idempotency-key",
  ]) {
    const value = request.headers.get(name);
    if (value !== null) headers.set(name, value);
  }
  const init: RequestInit & { duplex: "half" } = {
    method: request.method,
    headers,
    body: request.body,
    duplex: "half",
    cache: "no-store",
    redirect: "manual",
    signal: request.signal,
  };
  try {
    const response = await fetch(upstream, init);
    return new Response(response.body, {
      status: response.status,
      headers: response.headers,
    });
  } catch {
    return Response.json(
      {
        code: "portal_api_unreachable",
        message: "The portal service could not be reached.",
      },
      { status: 502, headers: { "Cache-Control": "no-store" } }
    );
  }
}

export { proxy as GET, proxy as POST, proxy as PATCH, proxy as DELETE };
