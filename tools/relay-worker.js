// ohbus-relay: fixed relay for TheBus public GTFS-realtime feeds.
const FEEDS = new Map([
  ["/vehloc", "https://www.thebus.org/transitdata/production/vehloc/"],
  ["/tripupdates", "https://www.thebus.org/transitdata/production/tripupdates/"],
]);
const CACHE_MS = 20000;
const TIMEOUT_MS = 10000;

// Per-isolate memory cache; works on *.workers.dev, unlike the Cache API.
// Keyed only by the fixed upstream URL, so query strings never create new entries.
const cache = new Map();

const CORS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Methods": "GET, HEAD, OPTIONS",
  "Access-Control-Allow-Headers": "Accept, Content-Type",
  "Access-Control-Expose-Headers": "Last-Modified, Age, X-Relay-Cache",
  "Access-Control-Max-Age": "86400",
};

function error(status, message, head = false, extra = {}) {
  return new Response(head ? null : message, {
    status,
    headers: {
      ...CORS,
      "Content-Type": "text/plain; charset=utf-8",
      "Cache-Control": "no-store",
      ...extra,
    },
  });
}

async function load(upstream) {
  const now = Date.now();
  const hit = cache.get(upstream);
  if (hit && now >= hit.storedAt && now - hit.storedAt < CACHE_MS) {
    return { entry: hit, state: "HIT" };
  }
  cache.delete(upstream);

  const res = await fetch(upstream, {
    method: "GET",
    redirect: "manual",
    signal: AbortSignal.timeout(TIMEOUT_MS),
    headers: { "User-Agent": "ohbus-relay", Accept: "application/x-protobuf, */*" },
  });
  if (res.status !== 200) {
    if (res.body) await res.body.cancel().catch(() => {});
    throw new Error("upstream status " + res.status);
  }
  const bytes = new Uint8Array(await res.arrayBuffer());
  if (bytes.byteLength === 0) throw new Error("empty upstream body");

  const entry = {
    bytes,
    lastModified: res.headers.get("Last-Modified"),
    storedAt: Date.now(),
  };
  cache.set(upstream, entry);
  return { entry, state: "MISS" };
}

export default {
  async fetch(request) {
    const head = request.method === "HEAD";
    const url = new URL(request.url);
    const upstream = FEEDS.get(url.pathname);
    if (!upstream) return error(404, "Not found", head);

    if (request.method === "OPTIONS") {
      return new Response(null, { status: 204, headers: CORS });
    }
    if (request.method !== "GET" && !head) {
      return error(405, "Method not allowed", false, { Allow: "GET, HEAD, OPTIONS" });
    }

    try {
      const { entry, state } = await load(upstream);
      const headers = new Headers({
        ...CORS,
        "Content-Type": "application/x-protobuf",
        "Content-Length": String(entry.bytes.byteLength),
        "Cache-Control": "no-store",
        "Age": String(Math.max(0, Math.floor((Date.now() - entry.storedAt) / 1000))),
        "X-Relay-Cache": state,
        "X-Content-Type-Options": "nosniff",
      });
      if (entry.lastModified) headers.set("Last-Modified", entry.lastModified);
      return new Response(head ? null : entry.bytes, { status: 200, headers });
    } catch {
      return error(502, "Upstream feed unavailable", head);
    }
  },
};
