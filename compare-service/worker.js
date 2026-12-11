/* AI Fluency compare service: one Cloudflare Worker and one D1 database.

   What it does:
   - You sign in with Google or GitHub. The service keeps a keyed hash of the account id
     (never an email, name or login), so each account counts once a month.
   - You save your report's rounded record: level 1 to 5, each habit rounded down to a step
     of 10%, and the scoring version. One row per account per month; sharing again in the
     same month replaces it. You can download or delete your rows at any time.
   - When a month is over, its totals are frozen and published as open data (CC BY). Only
     group totals are published, only groups of MIN_GROUP (25) or more are shown, and a
     second cell is hidden when one hidden cell could be worked out from the total. Single
     rows are never published. Deleting your rows later doesn't change a month already
     published.
   - Your place among everyone is worked out in your browser from the published totals.

   Public paths:   GET  /auth/start, /auth/callback/github, /auth/callback/google
                   GET  /data/index.json, /data/<YYYY-MM>.json, /story
   Site pages:     POST /auth/redeem, /auth/signout, /contribute, /me/delete
                   GET  /me, /me/export
   Owner only:     GET  /admin/summary          (ADMIN_TOKEN)
   A daily cron sweeps expired sign-in rows and freezes last month's totals. */

import { b64url, randomToken, sha256b64, hmacB64, monthOf, previousMonth,
  githubAuthorizeUrl, githubSubject, googleAuthorizeUrl, googleSubject } from "./auth.js";

export const SCHEMA = "af.bench.v1";
export const HABITS = ["say_what_you_need", "plan_first", "check_last_change", "exact_fixes",
  "rules", "saved_steps", "check_handoffs", "check_before_sharing"];
export const BUCKETS = [0, 10, 20, 30, 40, 50, 60, 70, 80, 90];   // 90 means 90 to 100%
export const GROUPS = ["0-19", "20-39", "40-59", "60-79", "80-100"]; // published groups
export const PROVIDERS = ["github", "google"];
export const DEFAULTS = {
  MIN_GROUP: 25,                 // smallest group ever shown
  SCORING_VERSIONS: "2.1.0",     // comma list of versions accepted for new shares
};
export const MAX_BODY = 4000;
export const LICENSE = "CC BY 4.0";
const STATE_TTL = 10 * 60 * 1000, TICKET_TTL = 60 * 1000, SESSION_TTL = 90 * 86400000;

export function config(env = {}) {
  const c = { ...DEFAULTS };
  if (env.MIN_GROUP !== undefined && env.MIN_GROUP !== "") c.MIN_GROUP = Number(env.MIN_GROUP);
  if (env.SCORING_VERSIONS) c.SCORING_VERSIONS = String(env.SCORING_VERSIONS);
  c.versions = c.SCORING_VERSIONS.split(",").map((s) => s.trim()).filter(Boolean);
  // Refuse to run on settings that would weaken a promise.
  const bad = [];
  if (!Number.isInteger(c.MIN_GROUP) || c.MIN_GROUP < DEFAULTS.MIN_GROUP) bad.push("MIN_GROUP");
  if (!c.versions.length || c.versions.some((v) => !/^\d+\.\d+\.\d+$/.test(v))) bad.push("SCORING_VERSIONS");
  if (!env.ID_PEPPER || String(env.ID_PEPPER).length < 32) bad.push("ID_PEPPER");
  if (!env.DB) bad.push("DB");
  if (bad.length) throw new Error("bad settings: " + bad.join(", "));
  return c;
}

const isPlainObject = (v) => !!v && typeof v === "object" && !Array.isArray(v);

// Rebuild the record from allowed fields only: exactly what the report shows before sharing.
export function clean(r, versions = [DEFAULTS.SCORING_VERSIONS]) {
  if (!isPlainObject(r) || r.schema !== SCHEMA) return null;
  if (Object.keys(r).some((k) => !["schema", "scoring_version", "level", "habits"].includes(k))) return null;
  if (!versions.includes(r.scoring_version)) return null;
  if (!Number.isInteger(r.level) || r.level < 1 || r.level > 5) return null;
  if (!isPlainObject(r.habits)) return null;
  const keys = Object.keys(r.habits);
  if (keys.length !== HABITS.length || keys.some((k) => !HABITS.includes(k))) return null;
  const habits = {};
  for (const k of HABITS) {
    const v = r.habits[k];
    if (v !== null && !BUCKETS.includes(v)) return null;
    habits[k] = v;
  }
  return { scoring_version: r.scoring_version, level: r.level, habits };
}

/* ---- Published totals -------------------------------------------------------------------
   Cells under MIN_GROUP become null. If exactly one cell would be hidden, the next smallest
   shown cell is hidden too, so the hidden one can't be worked out from the total. Zero
   cells stay 0: they say nobody is there, not who is. */
export function suppress(counts, k) {
  const out = counts.slice();
  const hidden = [];
  out.forEach((c, i) => { if (c > 0 && c < k) { out[i] = null; hidden.push(i); } });
  if (hidden.length === 1) {
    let best = -1;
    out.forEach((c, i) => { if (c !== null && c > 0 && (best < 0 || c < out[best])) best = i; });
    if (best >= 0) out[best] = null;
  }
  return out;
}

const group = (v) => Math.min(4, Math.floor(v / 20));

// The monthly release for one scoring version, from that month's rows. null below MIN_GROUP.
export function buildRelease(rows, month, version, k) {
  const n = rows.length;
  if (n < k) return null;
  const tally = (pick, size) => { const c = Array(size).fill(0); for (const r of rows) { const i = pick(r); if (i !== null) c[i] += 1; } return c; };
  const levels = suppress(tally((r) => r.level - 1, 5), k);
  // Habits are published in five 20-point groups, not the stored 10% steps: groups fill to 25
  // people far sooner. Only one grouping is ever published, so tables can't be subtracted.
  const habits = {};
  for (const h of HABITS) {
    const c = suppress(tally((r) => (r[h] === null ? GROUPS.length : group(r[h])), GROUPS.length + 1), k);
    habits[h] = Object.fromEntries([...GROUPS.map((g, i) => [g, c[i]]), ["none", c[GROUPS.length]]]);
  }
  const both = rows.filter((r) => r.plan_first !== null && r.check_last_change !== null);
  const grid = Array(25).fill(0);
  for (const r of both) grid[group(r.plan_first) * 5 + group(r.check_last_change)] += 1;
  const shown = both.length >= k ? suppress(grid, k) : Array(25).fill(null);
  return {
    month, scoring_version: version, n, min_group: k, license: LICENSE,
    level: Object.fromEntries(levels.map((c, i) => [String(i + 1), c])),
    habits,
    plan_check: { rows: GROUPS, cols: GROUPS, n: both.length >= k ? both.length : null,
      cells: GROUPS.map((_, i) => shown.slice(i * 5, i * 5 + 5)) },
  };
}

/* ---- The service ------------------------------------------------------------------------ */
export class Service {
  constructor(env, now = () => new Date()) {
    this.env = env;
    this.db = env.DB;
    this.cfg = config(env);
    this.now = now;
  }

  t() { return this.now().getTime(); }

  async subject(provider, id) {
    return hmacB64(this.env.ID_PEPPER, provider + ":" + id);
  }

  // Sign-in step 1: remember the attempt, then send the browser to the provider.
  async startSignin(provider, challenge, back) {
    const state = randomToken(24);
    const pkce = randomToken(32);
    await this.db.prepare("INSERT INTO signins (state, provider, challenge, back, pkce, exp) VALUES (?, ?, ?, ?, ?, ?)")
      .bind(state, provider, challenge, back, pkce, this.t() + STATE_TTL).run();
    return { state, codeChallenge: await sha256b64(pkce) };
  }

  // One use only: the row is deleted as it is read.
  async takeSignin(state) {
    const s = await this.db.prepare("DELETE FROM signins WHERE state = ? RETURNING *").bind(String(state || "")).first();
    if (!s || s.exp < this.t()) return null;
    return s;
  }

  // Sign-in step 2: find or make the account, then hand out a one-use, 60-second ticket that
  // only the browser holding the matching verifier can redeem.
  async finishSignin(provider, providerId, challenge) {
    const subject = await this.subject(provider, providerId);
    let acc = await this.db.prepare("SELECT id FROM accounts WHERE provider = ? AND subject = ?").bind(provider, subject).first();
    if (!acc) {
      const id = randomToken(16);
      await this.db.prepare("INSERT INTO accounts (id, provider, subject, joined_month) VALUES (?, ?, ?, ?) ON CONFLICT (provider, subject) DO NOTHING")
        .bind(id, provider, subject, monthOf(this.now())).run();
      acc = await this.db.prepare("SELECT id FROM accounts WHERE provider = ? AND subject = ?").bind(provider, subject).first();
    }
    const ticket = randomToken(32);
    await this.db.prepare("INSERT INTO tickets (hash, account_id, challenge, exp) VALUES (?, ?, ?, ?)")
      .bind(await sha256b64(ticket), acc.id, challenge, this.t() + TICKET_TTL).run();
    return ticket;
  }

  async redeem(ticket, verifier) {
    if (typeof ticket !== "string" || typeof verifier !== "string" || ticket.length > 100 || verifier.length > 200) return [400, { error: "bad request" }];
    const t = await this.db.prepare("DELETE FROM tickets WHERE hash = ? RETURNING *").bind(await sha256b64(ticket)).first();
    if (!t) return [401, { error: "This sign-in link was already used. Please sign in again." }];
    if (t.exp < this.t()) return [401, { error: "Sign-in took too long. Please try again." }];
    if ((await sha256b64(verifier)) !== t.challenge) return [401, { error: "This sign-in belongs to another browser. Please sign in again." }];
    const token = randomToken(32);
    await this.db.prepare("INSERT INTO sessions (token_hash, account_id, exp) VALUES (?, ?, ?)")
      .bind(await sha256b64(token), t.account_id, this.t() + SESSION_TTL).run();
    return [200, { token, account: await this.accountView(t.account_id) }];
  }

  async session(tokenHash) {
    if (!tokenHash) return null;
    const s = await this.db.prepare("SELECT account_id, exp FROM sessions WHERE token_hash = ?").bind(tokenHash).first();
    if (!s) return null;
    if (s.exp < this.t()) { await this.db.prepare("DELETE FROM sessions WHERE token_hash = ?").bind(tokenHash).run(); return null; }
    return s.account_id;
  }

  async accountView(id) {
    const a = await this.db.prepare("SELECT provider, joined_month FROM accounts WHERE id = ?").bind(id).first();
    if (!a) return null;
    const { results } = await this.db.prepare("SELECT month FROM contributions WHERE account_id = ? ORDER BY month").bind(id).all();
    return { provider: a.provider, joined_month: a.joined_month, months: results.map((r) => r.month) };
  }

  async signout(tokenHash) {
    await this.db.prepare("DELETE FROM sessions WHERE token_hash = ?").bind(tokenHash).run();
    return [200, { ok: true }];
  }

  // Save this month's record. Sharing again in the same month replaces it.
  async contribute(accountId, record) {
    const rec = clean(record, this.cfg.versions);
    if (!rec) return [400, { error: "This report can't be compared. Make a new report with the latest version and try again." }];
    const month = monthOf(this.now());
    const had = await this.db.prepare("SELECT 1 AS x FROM contributions WHERE account_id = ? AND month = ?").bind(accountId, month).first();
    await this.db.prepare(`INSERT INTO contributions (account_id, month, scoring_version, level, ${HABITS.join(", ")})
      VALUES (?, ?, ?, ?, ${HABITS.map(() => "?").join(", ")})
      ON CONFLICT (account_id, month) DO UPDATE SET scoring_version = excluded.scoring_version, level = excluded.level,
      ${HABITS.map((h) => `${h} = excluded.${h}`).join(", ")}`)
      .bind(accountId, month, rec.scoring_version, rec.level, ...HABITS.map((h) => rec.habits[h])).run();
    return [200, { ok: true, month, replaced: !!had, account: await this.accountView(accountId) }];
  }

  // Everything kept about you, as JSON. The keyed hash is left out: it means nothing to you.
  async exportData(accountId) {
    const a = await this.db.prepare("SELECT provider, joined_month FROM accounts WHERE id = ?").bind(accountId).first();
    if (!a) return [404, { error: "No data for this account." }];
    const { results } = await this.db.prepare("SELECT * FROM contributions WHERE account_id = ? ORDER BY month").bind(accountId).all();
    return [200, {
      account: { provider: a.provider, joined_month: a.joined_month },
      contributions: results.map((r) => ({ month: r.month, scoring_version: r.scoring_version, level: r.level,
        habits: Object.fromEntries(HABITS.map((h) => [h, r[h]])) })),
      note: "This is everything the compare service keeps about you. Months already published are group totals only.",
    }];
  }

  // Delete the account, every row it saved and every session, in one step.
  async deleteAccount(accountId) {
    await this.db.batch([
      this.db.prepare("DELETE FROM contributions WHERE account_id = ?").bind(accountId),
      this.db.prepare("DELETE FROM tickets WHERE account_id = ?").bind(accountId),
      this.db.prepare("DELETE FROM sessions WHERE account_id = ?").bind(accountId),
      this.db.prepare("DELETE FROM accounts WHERE id = ?").bind(accountId),
    ]);
    return [200, { ok: true }];
  }

  /* Freeze every finished month that has no release yet. A month's totals are built once,
     from that month's rows only, so releases never overlap and later changes can't be
     subtracted from them. Months under MIN_GROUP are marked as not published. */
  async publish() {
    const cur = monthOf(this.now());
    const { results } = await this.db.prepare(
      `SELECT DISTINCT c.month, c.scoring_version FROM contributions c
       LEFT JOIN releases r ON r.month = c.month AND r.scoring_version = c.scoring_version
       WHERE c.month < ? AND r.month IS NULL`).bind(cur).all();
    for (const { month, scoring_version: v } of results) {
      const { results: rows } = await this.db.prepare(
        `SELECT level, ${HABITS.join(", ")} FROM contributions WHERE month = ? AND scoring_version = ?`).bind(month, v).all();
      const rel = buildRelease(rows, month, v, this.cfg.MIN_GROUP);
      const body = rel ? JSON.stringify(rel) : JSON.stringify({ month, scoring_version: v, n: null, published: false });
      await this.db.prepare("INSERT INTO releases (month, scoring_version, body) VALUES (?, ?, ?) ON CONFLICT DO NOTHING")
        .bind(month, v, body).run();
    }
  }

  async sweep() {
    const t = this.t();
    await this.db.batch(["signins", "tickets", "sessions"].map((tb) => this.db.prepare(`DELETE FROM ${tb} WHERE exp < ?`).bind(t)));
  }

  async releases() {
    const { results } = await this.db.prepare("SELECT body FROM releases ORDER BY month, scoring_version").all();
    return results.map((r) => JSON.parse(r.body)).filter((r) => r.n !== null);
  }

  async dataIndex() {
    await this.publish();
    const all = await this.releases();
    return [200, { license: LICENSE, min_group: this.cfg.MIN_GROUP,
      releases: all.map((r) => ({ month: r.month, scoring_version: r.scoring_version, n: r.n, url: `/data/${r.month}.json` })) }];
  }

  async dataMonth(month) {
    await this.publish();
    const all = (await this.releases()).filter((r) => r.month === month);
    if (!all.length) return [404, { error: "No published totals for that month." }];
    return [200, { license: LICENSE, releases: all }];
  }

  // The newest published month for one scoring version, or null.
  async story(version) {
    await this.publish();
    const all = (await this.releases()).filter((r) => r.scoring_version === version);
    return [200, { story: all.length ? all[all.length - 1] : null }];
  }

  async summary() {
    const acc = await this.db.prepare("SELECT COUNT(*) AS n FROM accounts").first();
    const { results } = await this.db.prepare(
      "SELECT month, scoring_version, COUNT(*) AS n FROM contributions GROUP BY month, scoring_version ORDER BY month").all();
    return [200, { accounts: acc.n, months: results }];
  }
}

/* ---- HTTP ------------------------------------------------------------------------------- */
function allowedOrigins(env) {
  return String(env.ALLOWED_ORIGINS || "").split(",").map((s) => s.trim()).filter(Boolean);
}
function cors(origin) {
  return origin ? { "Access-Control-Allow-Origin": origin, "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type, Authorization", "Vary": "Origin" } : {};
}
function reply(body, status, origin, extra = {}) {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json", "Cache-Control": "no-store", ...cors(origin), ...extra } });
}
async function sameText(a, b) {
  const [x, y] = await Promise.all([sha256b64(String(a)), sha256b64(String(b))]);
  return x === y;   // compare fixed-length hashes, not the secrets themselves
}
function bearer(req) {
  const m = /^Bearer ([A-Za-z0-9_-]{20,100})$/.exec(req.headers.get("Authorization") || "");
  return m ? m[1] : null;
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

// Where sign-in returns: a page on an allowed site. The ticket rides in the #fragment, which
// browsers never send to a server; it works once, for 60 seconds, and only with the verifier
// that stayed in the page's own storage.
function safeBack(back, allowed) {
  try {
    const u = new URL(back);
    if (!allowed.includes(u.origin)) return null;
    return u.origin + u.pathname;
  } catch (e) { return null; }
}
function goBack(back, params) {
  return new Response(null, { status: 302, headers: { Location: back + "#" + new URLSearchParams(params).toString(),
    "Cache-Control": "no-store", "Referrer-Policy": "no-referrer" } });
}

export default {
  async fetch(req, env) {
    const http = env.HTTP || fetch;                       // tests swap in fake providers
    const url = new URL(req.url);
    const allowed = allowedOrigins(env);
    const origin = req.headers.get("Origin");
    const okOrigin = origin && allowed.includes(origin) ? origin : null;
    if (req.method === "OPTIONS") return new Response(null, { status: 204, headers: cors(okOrigin) });
    let svc;
    try { svc = new Service(env, env.NOW); } catch (e) { return reply({ error: "service not set up" }, 503, okOrigin); }
    const base = env.PUBLIC_URL || url.origin;
    const clientFor = (p) => (p === "github"
      ? { id: env.GITHUB_CLIENT_ID, secret: env.GITHUB_CLIENT_SECRET }
      : { id: env.GOOGLE_CLIENT_ID, secret: env.GOOGLE_CLIENT_SECRET });

    // ---- Sign-in (full-page redirects, no popups) ----
    if (req.method === "GET" && url.pathname === "/auth/start") {
      const provider = url.searchParams.get("provider");
      const challenge = url.searchParams.get("challenge") || "";
      const back = safeBack(url.searchParams.get("back") || "", allowed);
      if (!PROVIDERS.includes(provider) || !back || !/^[A-Za-z0-9_-]{43}$/.test(challenge)) return reply({ error: "bad sign-in request" }, 400);
      const client = clientFor(provider);
      if (!client.id || !client.secret) return goBack(back, { aif_error: "This sign-in option isn't switched on yet." });
      // Each start saves a row, so the limit is checked before anything is written.
      if (env.LIMITER) {
        const { success } = await env.LIMITER.limit({ key: "start:" + (req.headers.get("CF-Connecting-IP") || "unknown") });
        if (!success) return goBack(back, { aif_error: "Too many tries. Please wait a minute." });
      }
      const s = await svc.startSignin(provider, challenge, back);
      const redirectUri = `${base}/auth/callback/${provider}`;
      const make = provider === "github" ? githubAuthorizeUrl : googleAuthorizeUrl;
      const providerBase = provider === "github" ? env.GITHUB_BASE : env.GOOGLE_BASE;
      return Response.redirect(make({ clientId: client.id, redirectUri, state: s.state, codeChallenge: s.codeChallenge,
        ...(providerBase ? { base: providerBase } : {}) }), 302);
    }
    const cb = /^\/auth\/callback\/(github|google)$/.exec(url.pathname);
    if (req.method === "GET" && cb) {
      const provider = cb[1];
      const s = await svc.takeSignin(url.searchParams.get("state"));
      if (!s || s.provider !== provider) return new Response("This sign-in link has expired. Go back and try again.", { status: 400, headers: { "Content-Type": "text/plain; charset=utf-8" } });
      if (!url.searchParams.get("code")) return goBack(s.back, { aif_error: "Sign-in was cancelled." });
      const client = clientFor(provider);
      const args = { http, clientId: client.id, clientSecret: client.secret, code: url.searchParams.get("code"),
        redirectUri: `${base}/auth/callback/${provider}`, codeVerifier: s.pkce };
      const id = provider === "github"
        ? await githubSubject({ ...args, ...(env.GITHUB_BASE ? { base: env.GITHUB_BASE, apiBase: env.GITHUB_API_BASE } : {}) }).catch(() => null)
        : await googleSubject({ ...args, now: svc.t(), ...(env.GOOGLE_TOKEN_URL ? { tokenUrl: env.GOOGLE_TOKEN_URL } : {}) }).catch(() => null);
      if (!id) return goBack(s.back, { aif_error: "Sign-in didn't work. Please try again." });
      const ticket = await svc.finishSignin(provider, id, s.challenge);
      return goBack(s.back, { aif_ticket: ticket });
    }

    // ---- Open data: anyone may read it ----
    const pub = okOrigin || "*";
    if (req.method === "GET" && url.pathname === "/data/index.json") { const [st, out] = await svc.dataIndex(); return reply(out, st, pub); }
    const dm = /^\/data\/(\d{4}-\d{2})\.json$/.exec(url.pathname);
    if (req.method === "GET" && dm) { const [st, out] = await svc.dataMonth(dm[1]); return reply(out, st, pub); }
    if (req.method === "GET" && url.pathname === "/story") {
      const [st, out] = await svc.story(String(url.searchParams.get("v") || "").slice(0, 12)); return reply(out, st, pub);
    }

    // ---- Owner ----
    if (url.pathname.startsWith("/admin/")) {
      const tok = (req.headers.get("Authorization") || "").replace(/^Bearer /, "");
      if (!env.ADMIN_TOKEN || !(await sameText(tok, env.ADMIN_TOKEN))) return reply({ error: "not allowed" }, 403);
      if (req.method === "GET" && url.pathname === "/admin/summary") { const [st, out] = await svc.summary(); return reply(out, st); }
      return reply({ error: "not found" }, 404);
    }

    // ---- Everything below is called by the site's own pages only ----
    if (!okOrigin) return reply({ error: "origin not allowed" }, 403);
    if (req.method === "POST") {
      if (!/^application\/json\b/i.test(req.headers.get("Content-Type") || "")) return reply({ error: "send JSON" }, 415, okOrigin);
      if (env.LIMITER) {
        const { success } = await env.LIMITER.limit({ key: req.headers.get("CF-Connecting-IP") || "unknown" });
        if (!success) return reply({ error: "Too many tries. Please wait a minute." }, 429, okOrigin);
      }
    }
    const readJson = async () => {
      const text = await readCapped(req, MAX_BODY);
      if (text === null) return { tooLarge: true };
      try { return JSON.parse(text); } catch (e) { return {}; }
    };
    if (req.method === "POST" && url.pathname === "/auth/redeem") {
      const j = await readJson();
      if (j.tooLarge) return reply({ error: "too large" }, 413, okOrigin);
      const [st, out] = await svc.redeem(j.ticket, j.verifier);
      return reply(out, st, okOrigin);
    }
    const token = bearer(req);
    const tokenHash = token ? await sha256b64(token) : null;
    const accountId = await svc.session(tokenHash);
    if (!accountId) return reply({ error: "Please sign in again." }, 401, okOrigin);
    if (req.method === "GET" && url.pathname === "/me") return reply({ account: await svc.accountView(accountId) }, 200, okOrigin);
    if (req.method === "GET" && url.pathname === "/me/export") {
      const [st, out] = await svc.exportData(accountId);
      return reply(out, st, okOrigin, { "Content-Disposition": 'attachment; filename="ai-fluency-my-data.json"' });
    }
    if (req.method === "POST" && url.pathname === "/contribute") {
      const j = await readJson();
      if (j.tooLarge) return reply({ error: "too large" }, 413, okOrigin);
      const [st, out] = await svc.contribute(accountId, j.record);
      return reply(out, st, okOrigin);
    }
    if (req.method === "POST" && url.pathname === "/me/delete") { const [st, out] = await svc.deleteAccount(accountId); return reply(out, st, okOrigin); }
    if (req.method === "POST" && url.pathname === "/auth/signout") { const [st, out] = await svc.signout(tokenHash); return reply(out, st, okOrigin); }
    return reply({ error: "not found" }, 404, okOrigin);
  },

  // Daily cron (wrangler.toml): sweep expired sign-in rows and freeze finished months.
  async scheduled(event, env, ctx) {
    const svc = new Service(env, env.NOW);
    const job = Promise.all([svc.sweep(), svc.publish()]);
    if (ctx && ctx.waitUntil) ctx.waitUntil(job); else await job;
  },
};

export { b64url };
