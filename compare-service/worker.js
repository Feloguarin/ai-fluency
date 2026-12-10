/* AI Fluency compare service: a Cloudflare Worker plus one Durable Object (Bench).

   What it keeps: counters, never rows. Each accepted record adds 1 to a few 10-point
   score bins and is then thrown away. Nothing links two submissions or a submission to
   a person: no ids, no IP addresses, no headers, no timestamps are stored.

   What it publishes: a frozen release, not live numbers. A new release is made at most once
   a week, and only when at least MIN_N new submissions arrived since the last one. So the
   difference between two releases always mixes 50+ submissions. Each release also adds a
   little random noise to every bin (see addNoise), so even someone who sends most of
   those 50 themselves can't read off one real person's score. Adjacent bins are merged
   until every published bin holds at least K submissions.

   POST /submit  validate one record, count it, return the current release
   GET  /stats   return the current release
   All writes go through the single Durable Object, which processes requests one at a time,
   so concurrent submissions can't overwrite each other. */

export const SCHEMA = "ai-fluency-share/2";
export const DIMS = ["Direction", "Verification", "Context", "Iteration", "Toolcraft"];
export const MIN_N = 50;        // new submissions needed before a release is published
export const K = 25;            // minimum submissions in any published bin
export const MAX_BODY = 2000;   // bytes; a real record is about 150
export const HOURLY_CAP = 300;  // submissions per hour from everyone combined (flood backstop)
export const NOISE_EPS = 0.5;   // privacy budget per histogram per release (noise of about +-2 per bin)
const BINS = 10;                // 0-9, 10-19, ... 90-100

const corsFor = (origin) => ({
  "Access-Control-Allow-Origin": origin || "*",
  "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
  "Access-Control-Allow-Headers": "Content-Type",
  "Vary": "Origin",
});
const json = (body, status = 200, origin) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json", ...corsFor(origin) } });

const isScore = (v) => Number.isInteger(v) && v >= 0 && v <= 100;
const isPlainObject = (v) => !!v && typeof v === "object" && !Array.isArray(v);

// Rebuild the record from allowed fields only. Anything else makes the record invalid,
// so a client can't smuggle extra data in and nothing outside the schema is ever counted.
// Habit scores come as all five or none: a partial set would hint at which tools someone uses.
export function clean(r) {
  if (!isPlainObject(r) || r.schema !== SCHEMA) return null;
  const allowed = new Set(["schema", "score", "dimensions"]);
  if (Object.keys(r).some((k) => !allowed.has(k))) return null;
  if (!isScore(r.score)) return null;
  if (!isPlainObject(r.dimensions)) return null;
  const keys = Object.keys(r.dimensions);
  if (keys.length !== 0 && keys.length !== DIMS.length) return null;
  const dims = {};
  for (const k of keys) {
    if (!DIMS.includes(k) || !isScore(r.dimensions[k])) return null;
    dims[k] = r.dimensions[k];
  }
  return { score: r.score, dimensions: dims };
}

const bin = (v) => Math.min(BINS - 1, Math.floor(v / 10));
const empty = () => ({ n: 0, score: Array(BINS).fill(0), dimensions: Object.fromEntries(DIMS.map((d) => [d, Array(BINS).fill(0)])) });
const sum = (a) => a.reduce((x, y) => x + y, 0);

// Merge neighbouring 10-point bins until each holds at least k submissions.
export function mergeBins(counts, k) {
  const out = [];
  let lo = 0, acc = 0;
  counts.forEach((c, i) => {
    acc += c;
    if (acc >= k) { out.push({ lo: lo * 10, hi: i === BINS - 1 ? 100 : i * 10 + 9, count: acc }); lo = i + 1; acc = 0; }
  });
  if (acc > 0) {
    if (out.length) { const last = out[out.length - 1]; last.hi = 100; last.count += acc; }
    else out.push({ lo: lo * 10, hi: 100, count: acc });
  }
  return out;
}

// ISO week label, e.g. "2026-W50". Releases are considered at the start of each week.
export function isoWeek(d) {
  const t = new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate()));
  const day = t.getUTCDay() || 7;
  t.setUTCDate(t.getUTCDate() + 4 - day);
  const y = t.getUTCFullYear();
  const w = Math.ceil(((t - Date.UTC(y, 0, 1)) / 86400000 + 1) / 7);
  return `${y}-W${String(w).padStart(2, "0")}`;
}

// Two-sided geometric noise, the whole-number version of Laplace noise. Each release adds
// fresh noise to every 10-point bin before bins are merged. Without accounts the service
// can't stop one person sending many scores, so the noise is what keeps someone who floods
// a release with known fake scores from reading off the one real score mixed in with them.
function geometric(alpha, rand) {
  return Math.floor(Math.log(1 - rand()) / Math.log(alpha));
}
function cryptoRand() {
  const u = new Uint32Array(1);
  crypto.getRandomValues(u);
  return u[0] / 4294967296;
}
export function addNoise(counts, rand = cryptoRand, eps = NOISE_EPS) {
  const alpha = Math.exp(-eps);
  return counts.map((c) => Math.max(0, c + geometric(alpha, rand) - geometric(alpha, rand)));
}

/* Decide what to publish for `week`, given the running counts and the last release.
   - The overall score updates only when MIN_N or more submissions arrived since the last
     release. Otherwise the last release stays as it is.
   - Each habit's bins update only when MIN_N or more new records carried habit scores;
     otherwise that habit keeps its previous bins.
   - Before the first release, only a rough count (rounded down to 10) is shown.
   `seen` holds the totals behind the last release (kept privately, never published). */
export function nextRelease(counts, prev, seen, week, noise = addNoise) {
  const fresh = counts.n - (seen ? seen.n : 0);
  if (fresh < MIN_N) {
    if (prev && prev.ready) return { release: prev, seen };
    return { release: { week, ready: false, n: Math.floor(counts.n / 10) * 10, min_n: MIN_N }, seen };
  }
  const dims = {}, dimSeen = {};
  for (const d of DIMS) {
    const total = sum(counts.dimensions[d]);
    const before = (seen && seen.dims && seen.dims[d]) || 0;
    if (total - before >= MIN_N) { dims[d] = mergeBins(noise(counts.dimensions[d]), K); dimSeen[d] = total; }
    else if (prev && prev.dimensions && prev.dimensions[d]) { dims[d] = prev.dimensions[d]; dimSeen[d] = before; }
  }
  const release = { week, ready: true, n: counts.n, min_n: MIN_N, k: K, score: mergeBins(noise(counts.score), K), dimensions: dims };
  return { release, seen: { n: counts.n, dims: dimSeen } };
}

// Read a request body, refusing anything over `max` bytes without buffering it all.
export async function readCapped(req, max) {
  const len = Number(req.headers.get("Content-Length"));
  if (len > max) return null;
  if (!req.body) return "";
  const reader = req.body.getReader();
  const chunks = [];
  let size = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    size += value.byteLength;
    if (size > max) { try { await reader.cancel(); } catch (e) { /* ignore */ } return null; }
    chunks.push(value);
  }
  const all = new Uint8Array(size);
  let off = 0;
  for (const c of chunks) { all.set(c, off); off += c.byteLength; }
  return new TextDecoder().decode(all);
}

export class Bench {
  constructor(state, env, now = () => new Date(), noise = addNoise) {
    this.storage = state.storage;
    this.now = now;
    this.noise = noise;
  }

  async release() {
    const week = isoWeek(this.now());
    const rel = await this.storage.get("release");
    if (rel && (await this.storage.get("checked")) === week) return rel;
    // Once per week: decide whether there are enough new submissions for a new release.
    const out = nextRelease((await this.storage.get("counts")) || empty(), rel || null,
                            (await this.storage.get("seen")) || null, week, this.noise);
    await this.storage.put("release", out.release);
    if (out.seen) await this.storage.put("seen", out.seen);
    await this.storage.put("checked", week);
    return out.release;
  }

  // A cap on all submissions per hour, everyone combined. It stores one number for the
  // current hour, nothing about who sent what.
  async underHourlyCap() {
    const hour = Math.floor(this.now().getTime() / 3600000);
    const cur = (await this.storage.get("hour")) || { h: hour, c: 0 };
    if (cur.h !== hour) { cur.h = hour; cur.c = 0; }
    if (cur.c >= HOURLY_CAP) return false;
    cur.c += 1;
    await this.storage.put("hour", cur);
    return true;
  }

  async fetch(req) {
    const url = new URL(req.url);
    const origin = req.headers.get("X-Allowed-Origin") || undefined;
    if (req.method === "GET" && url.pathname === "/stats") return json(await this.release(), 200, origin);
    if (req.method === "POST" && url.pathname === "/submit") {
      const text = await readCapped(req, MAX_BODY);
      if (text === null) return json({ error: "too large" }, 413, origin);
      let rec;
      try { rec = clean(JSON.parse(text)); } catch (e) { rec = null; }
      if (!rec) return json({ error: "invalid record" }, 400, origin);
      const rel = await this.release();   // decide this week's release first, so this submission lands in a later one
      if (!(await this.underHourlyCap())) return json({ error: "busy, try again later" }, 429, origin);
      const counts = (await this.storage.get("counts")) || empty();
      counts.n += 1;
      counts.score[bin(rec.score)] += 1;
      for (const [d, v] of Object.entries(rec.dimensions)) counts.dimensions[d][bin(v)] += 1;
      await this.storage.put("counts", counts);
      return json({ ok: true, release: rel }, 200, origin);
    }
    return json({ error: "not found" }, 404, origin);
  }
}

/* The front door. Checks that need nothing stored happen here, before the Durable Object:
   - only the site's own pages may submit (ALLOWED_ORIGINS), and only as JSON, which also
     makes browsers ask permission first, so another website can't post on a visitor's behalf;
   - bodies over MAX_BODY are refused before they are read in full;
   - an optional Cloudflare rate limit (LIMITER) slows down floods. It counts requests per
     connection for one minute at Cloudflare's edge. This service never sees or stores it. */
export default {
  async fetch(req, env) {
    const allowed = String((env && env.ALLOWED_ORIGINS) || "").split(",").map((s) => s.trim()).filter(Boolean);
    const origin = req.headers.get("Origin");
    const okOrigin = !allowed.length || (origin && allowed.includes(origin));
    const corsOrigin = allowed.length ? (okOrigin ? origin : allowed[0]) : "*";
    if (req.method === "OPTIONS") return new Response(null, { status: 204, headers: corsFor(corsOrigin) });
    const stub = env.BENCH.get(env.BENCH.idFromName("global"));
    const url = new URL(req.url);
    if (req.method === "POST" && url.pathname === "/submit") {
      if (!okOrigin) return json({ error: "origin not allowed" }, 403, corsOrigin);
      if (!/^application\/json\b/i.test(req.headers.get("Content-Type") || "")) return json({ error: "send JSON" }, 415, corsOrigin);
      if (env.LIMITER) {
        const key = req.headers.get("CF-Connecting-IP") || "unknown";
        const { success } = await env.LIMITER.limit({ key });
        if (!success) return json({ error: "too many requests" }, 429, corsOrigin);
      }
      const text = await readCapped(req, MAX_BODY);
      if (text === null) return json({ error: "too large" }, 413, corsOrigin);
      return stub.fetch(new Request(req.url, {
        method: "POST", body: text,
        headers: { "Content-Type": "application/json", "X-Allowed-Origin": corsOrigin },
      }));
    }
    return stub.fetch(new Request(req.url, { method: req.method, headers: { "X-Allowed-Origin": corsOrigin } }));
  },
};
