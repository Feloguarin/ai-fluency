// node compare-service/test_worker.mjs : proves each property of the compare service.
//  S1 each account counts once, ever          S5 the "fakes around one real share" guess <= 20%
//  S2 age floor + approval on every share     S6 rank data only for recent sharers
//  S3 no stored value links account and score S7 sign-in: forged/expired/reused things refused
//  S4 A accounts control exactly A/n          + releases are disjoint, noise keeps ranks useful
import assert from "node:assert";
import worker, { Bench, clean, addNoise, percentile, config, enrollmentLabel, SCHEMA, MAX_BODY } from "./worker.js";
import { sha256b64, weekOf } from "./auth.js";
import { attackerShare, worstCaseShift, guessRate, worstGuess, rankError } from "./simulate.mjs";

const SITE = "https://feloguarin.github.io";
const API = "https://compare.example";
const DAY = 86400000;
const good = { schema: SCHEMA, score: 61, dimensions: { Direction: 70, Verification: 55, Context: 60, Iteration: 58, Toolcraft: 49 } };
let passed = 0;
const ok = (name) => { passed++; if (process.env.VERBOSE) console.log("  ok", name); };

// ---- Validation ---------------------------------------------------------------------------
assert.deepStrictEqual(clean(good), { score: 61, dimensions: good.dimensions });
assert.deepStrictEqual(clean({ ...good, dimensions: {} }), { score: 61, dimensions: {} });
for (const bad of [{ ...good, email: "x" }, { ...good, score: 101 }, { ...good, score: 60.5 }, { ...good, dimensions: [] },
  { ...good, dimensions: { Direction: 70 } }, { ...good, dimensions: { Secret: 3 } }, [good], { ...good, schema: "ai-fluency-share/1" }]) {
  assert.strictEqual(clean(bad), null, JSON.stringify(bad));
}
ok("records: only the allowed fields; habits all five or none");

// ---- A fake Cloudflare: in-memory storage, a clock, fake GitHub and Turnstile ---------------
// noiseless: the noise draws cancel exactly, for tests about which releases happen at all.
function makeEnv(over = {}, { noiseless = false } = {}) {
  const mem = new Map();
  const faults = { failNextPut: false };
  const ops = (m) => ({
    get: async (k) => structuredClone(m.get(k)),
    put: async (k, v) => {
      if (typeof k === "object" && Object.keys(k).length > 128) throw new Error("more than 128 keys in one put");
      if (faults.failNextPut) { faults.failNextPut = false; throw new Error("simulated crash"); }
      if (typeof k === "object") { for (const [a, b] of Object.entries(k)) m.set(a, structuredClone(b)); }
      else m.set(k, structuredClone(v));
    },
    delete: async (k) => {
      if (Array.isArray(k) && k.length > 128) throw new Error("more than 128 keys in one delete");
      for (const x of [].concat(k)) m.delete(x);
    },
    // Paged like Cloudflare's list: prefix, startAfter, limit.
    list: async ({ prefix, startAfter, limit = Infinity }) => new Map([...m].filter(([k]) => k.startsWith(prefix) && (startAfter === undefined || k > startAfter))
      .sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0)).slice(0, limit).map(([k, v]) => [k, structuredClone(v)])),
  });
  // Like Cloudflare's storage.transaction: changes are staged and land only if the whole step succeeds.
  const storage = { ...ops(mem), transaction: async (fn) => {
    const stage = new Map([...mem].map(([k, v]) => [k, structuredClone(v)]));
    const out = await fn(ops(stage));
    mem.clear(); for (const [k, v] of stage) mem.set(k, v);
    return out;
  } };
  const clock = { t: new Date("2027-01-04T10:00:00Z") };
  const cfgEnv = { ALLOWED_ORIGINS: SITE, PUBLIC_URL: API, GITHUB_CLIENT_ID: "cid", GITHUB_CLIENT_SECRET: "csecret", GOOGLE_CLIENT_ID: "gcid", GOOGLE_CLIENT_SECRET: "gsecret",
    TURNSTILE_SECRET: "tsecret", TURNSTILE_HOSTNAME: "feloguarin.github.io", ADMIN_TOKEN: "admin-secret-0123456789", MIN_N: "200", ...over };
  const bench = new Bench({ storage }, cfgEnv, () => clock.t, noiseless ? () => 0.5 : undefined);
  // A Durable Object handles one request at a time; this queue gives the fake the same rule.
  let queue = Promise.resolve();
  const serial = (req) => { const p = queue.then(() => bench.fetch(req)); queue = p.catch(() => {}); return p; };
  const github = new Map();   // code -> profile
  const google = new Map();   // code -> { claims, codeChallenge }
  const jwt = (claims) => ["e30", btoa(JSON.stringify(claims)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, ""), "sig"].join(".");
  const http = async (url, init = {}) => {
    if (url === "https://oauth2.googleapis.com/token") {
      assert.strictEqual(init.headers["Content-Type"], "application/x-www-form-urlencoded");
      const b = new URLSearchParams(init.body);
      const g = google.get(b.get("code"));
      const ok = g && b.get("client_secret") === "gsecret" && b.get("grant_type") === "authorization_code"
        && (await sha256b64(b.get("code_verifier"))) === g.codeChallenge && b.get("redirect_uri") === API + "/auth/callback";
      return Response.json(ok ? { access_token: "ya29", id_token: jwt(g.claims) } : { error: "invalid_grant" });
    }
    if (url.startsWith("https://github.com/login/oauth/access_token")) {
      const b = JSON.parse(init.body);
      const p = github.get(b.code);
      const pkceOk = p && (await sha256b64(b.code_verifier)) === p.codeChallenge;
      return Response.json(pkceOk && b.client_secret === "csecret" ? { access_token: "gho_" + b.code } : { error: "bad_verification_code" });
    }
    if (url === "https://api.github.com/user") {
      const code = init.headers.Authorization.replace("Bearer gho_", "");
      const p = github.get(code);
      return Response.json({ id: p.id, login: p.login, created_at: p.created_at, public_repos: 3, followers: 1 });
    }
    if (url.startsWith("https://challenges.cloudflare.com/turnstile/")) {
      const tok = init.body.get("response");
      return Response.json(tok.startsWith("human") ? { success: true, hostname: "feloguarin.github.io", action: "share" } : { success: false });
    }
    throw new Error("unexpected network call " + url);
  };
  const env = { ...cfgEnv, HTTP: http, BENCH: { idFromName: () => "id", get: () => ({ fetch: serial }) } };
  for (const [k, v] of Object.entries(env)) if (v === null) delete env[k];
  const call = (path, init = {}) => worker.fetch(new Request(API + path, init), env);
  const json = (method, path, body, token, origin = SITE) => call(path, { method,
    headers: { "Content-Type": "application/json", Origin: origin, ...(token ? { Authorization: "Bearer " + token } : {}) },
    body: body === undefined ? undefined : JSON.stringify(body) });

  // The whole popup sign-in, as the page and GitHub would do it.
  let codes = 0;
  async function signIn(id, { ageDays = 400, login = "user" + id } = {}) {
    const verifier = "v".repeat(10) + Math.random().toString(36).slice(2) + "x".repeat(20);
    const challenge = await sha256b64(verifier);
    const start = await call(`/auth/start?challenge=${challenge}&origin=${encodeURIComponent(SITE)}`);
    assert.strictEqual(start.status, 302);
    const gh = new URL(start.headers.get("Location"));
    const code = "c" + ++codes;
    github.set(code, { id, login, created_at: new Date(clock.t.getTime() - ageDays * DAY).toISOString(), codeChallenge: gh.searchParams.get("code_challenge") });
    const cb = await call(`/auth/callback?code=${code}&state=${gh.searchParams.get("state")}`);
    const html = await cb.text();
    const ticket = /"ticket":"([^"]+)"/.exec(html)[1];
    const red = await json("POST", "/auth/redeem", { ticket, verifier });
    const out = await red.json();
    return { token: out.token, account: out.account, ticket, verifier, html, cb, gh };
  }
  // Google sign-in, as the page and Google would do it. `claims` overrides the ID token's claims.
  async function signInGoogle(sub, claims = {}) {
    const verifier = "g".repeat(10) + Math.random().toString(36).slice(2) + "y".repeat(20);
    const challenge = await sha256b64(verifier);
    const start = await call(`/auth/start?provider=google&challenge=${challenge}&origin=${encodeURIComponent(SITE)}`);
    assert.strictEqual(start.status, 302);
    const gl = new URL(start.headers.get("Location"));
    const code = "g" + ++codes;
    google.set(code, { codeChallenge: gl.searchParams.get("code_challenge"), claims: { iss: "https://accounts.google.com", aud: "gcid", sub,
      email: "Person" + sub + "@Example.com", email_verified: true, exp: Math.floor(Date.now() / 1000) + 3600, ...claims } });
    const cb = await call(`/auth/callback?code=${code}&state=${gl.searchParams.get("state")}`);
    const html = await cb.text();
    const m = /"ticket":"([^"]+)"/.exec(html);
    if (!m) return { html, gl };
    const out = await (await json("POST", "/auth/redeem", { ticket: m[1], verifier })).json();
    return { token: out.token, account: out.account, html, gl };
  }
  const approve = (id, status = "approved") => call("/admin/approve", { method: "POST",
    headers: { Authorization: "Bearer admin-secret-0123456789", "Content-Type": "application/json" }, body: JSON.stringify({ id: String(id), status }) });
  let checks = 0;   // each share solves a fresh person check, as a real browser would
  const share = (token, record = good, turnstile = "human-" + ++checks) => json("POST", "/submit", { record, turnstile }, token);
  const rank = (token) => call("/rank-data", { headers: { Origin: SITE, ...(token ? { Authorization: "Bearer " + token } : {}) } });
  const nextWeek = (n = 1) => { clock.t = new Date(clock.t.getTime() + n * 7 * DAY); };
  return { mem, faults, bench, clock, env, call, json, signIn, signInGoogle, approve, share, rank, nextWeek, github };
}

// ---- S7: sign-in --------------------------------------------------------------------------
{
  const t = makeEnv();
  const s = await t.signIn(1);
  assert.ok(s.token && s.token.length >= 40, "a session token comes back");
  assert.strictEqual(s.account.status, "pending", "invite mode: new accounts wait for approval");
  // The GitHub redirect carries PKCE and no scopes; the popup page posts only to the site.
  assert.strictEqual(s.gh.searchParams.get("code_challenge_method"), "S256");
  assert.ok(!s.gh.searchParams.has("scope"));
  assert.ok(s.html.includes(`, "${SITE}")`), "postMessage is addressed to the site's exact origin");
  assert.match(s.cb.headers.get("Content-Security-Policy"), /default-src 'none'/);
  // No cookies anywhere, so blocked third-party cookies don't matter.
  assert.strictEqual(s.cb.headers.get("Set-Cookie"), null);
  // A ticket works once, only with the browser secret, only for 60 seconds.
  assert.strictEqual((await t.json("POST", "/auth/redeem", { ticket: s.ticket, verifier: s.verifier })).status, 401, "reused ticket");
  const s2 = await t.signIn(2);
  const again = await t.json("POST", "/auth/redeem", { ticket: s2.ticket, verifier: s2.verifier });
  assert.strictEqual(again.status, 401);
  // Fresh ticket, wrong browser secret.
  const verifier = "w".repeat(43); const challenge = await sha256b64(verifier);
  const st = await t.call(`/auth/start?challenge=${challenge}&origin=${encodeURIComponent(SITE)}`);
  const gh = new URL(st.headers.get("Location"));
  t.github.set("cx", { id: 3, login: "u3", created_at: "2020-01-01T00:00:00Z", codeChallenge: gh.searchParams.get("code_challenge") });
  const cb = await (await t.call(`/auth/callback?code=cx&state=${gh.searchParams.get("state")}`)).text();
  const ticket = /"ticket":"([^"]+)"/.exec(cb)[1];
  assert.strictEqual((await t.json("POST", "/auth/redeem", { ticket, verifier: "z".repeat(43) })).status, 401, "ticket bound to the browser");
  // State is one-use and expires after 5 minutes.
  assert.strictEqual((await t.call(`/auth/callback?code=cx&state=${gh.searchParams.get("state")}`)).status, 400, "reused state");
  const st2 = new URL((await t.call(`/auth/start?challenge=${challenge}&origin=${encodeURIComponent(SITE)}`)).headers.get("Location"));
  t.clock.t = new Date(t.clock.t.getTime() + 6 * 60000);
  assert.strictEqual((await t.call(`/auth/callback?code=cx&state=${st2.searchParams.get("state")}`)).status, 400, "expired state");
  // Expired ticket.
  const s4 = await (async () => {
    const v = "q".repeat(43); const c = await sha256b64(v);
    const g = new URL((await t.call(`/auth/start?challenge=${c}&origin=${encodeURIComponent(SITE)}`)).headers.get("Location"));
    t.github.set("cy", { id: 4, login: "u4", created_at: "2020-01-01T00:00:00Z", codeChallenge: g.searchParams.get("code_challenge") });
    const h = await (await t.call(`/auth/callback?code=cy&state=${g.searchParams.get("state")}`)).text();
    return { v, ticket: /"ticket":"([^"]+)"/.exec(h)[1] };
  })();
  t.clock.t = new Date(t.clock.t.getTime() + 61000);
  assert.strictEqual((await t.json("POST", "/auth/redeem", { ticket: s4.ticket, verifier: s4.v })).status, 401, "expired ticket");
  // Other sites can't start a sign-in or redeem; a bad challenge is refused.
  assert.strictEqual((await t.call(`/auth/start?challenge=${challenge}&origin=${encodeURIComponent("https://evil.example")}`)).status, 400);
  assert.strictEqual((await t.call(`/auth/start?challenge=short&origin=${encodeURIComponent(SITE)}`)).status, 400);
  assert.strictEqual((await t.json("POST", "/auth/redeem", { ticket: "x", verifier: "y" }, null, "https://evil.example")).status, 403);
  // Forged and expired sessions.
  assert.strictEqual((await t.rank("A".repeat(43))).status, 401, "forged token");
  const s5 = await t.signIn(5);
  t.clock.t = new Date(t.clock.t.getTime() + 61 * 60000);
  assert.strictEqual((await t.rank(s5.token)).status, 401, "expired session");
  ok("S7 sign-in: PKCE, exact-origin popup, no cookies, one-use browser-bound tickets, expiring state and sessions");
}

// ---- S2: approval and age floor --------------------------------------------------------------
{
  const t = makeEnv();
  const young = await t.signIn(10, { ageDays: 100 });
  const old = await t.signIn(11, { ageDays: 400 });
  assert.strictEqual((await t.share(old.token)).status, 403, "invite mode: not approved yet");
  await t.approve(11); await t.approve(10);
  assert.strictEqual((await t.share(old.token)).status, 200);
  const r = await t.share(young.token);
  assert.strictEqual(r.status, 403, "approved but younger than 180 days");
  assert.strictEqual((await r.json()).status, "too_new");
  await t.approve(11, "blocked");
  const old2 = await t.signIn(11);
  assert.strictEqual(old2.account.status, "blocked");
  // Open mode: aged accounts are approved automatically, up to a daily cap; young ones wait.
  const o = makeEnv({ ENROLLMENT: "open", DAILY_APPROVALS: "2" });
  assert.strictEqual((await o.signIn(20)).account.status, "approved");
  assert.strictEqual((await o.signIn(21, { ageDays: 30 })).account.status, "pending");
  assert.strictEqual((await o.signIn(22)).account.status, "approved");
  assert.strictEqual((await o.signIn(23)).account.status, "pending", "daily cap reached");
  // Turnstile: a failed human check is refused before anything is counted.
  const h = await o.signIn(20);
  assert.strictEqual((await o.share(h.token, good, "bot")).status, 403);
  // Exact age, never early: 1 hour short of 180 days is too new, even though it rounds to 180 days.
  const edge = makeEnv();
  const e = await edge.signIn(60, { ageDays: 180 - 1 / 24 }); await edge.approve(60);
  assert.strictEqual((await (await edge.share(e.token)).json()).status, "too_new", "one hour short of 180 days");
  edge.nextWeek(1);
  const e2 = await edge.signIn(60, { ageDays: 187 });
  assert.strictEqual((await edge.share(e2.token)).status, 200, "a week later it may share");
  assert.ok(!JSON.stringify([...edge.mem]).match(/created|CreatedDay/), "no creation date is stored, only a week number");
  ok("S2 approval: invite by default, exact 180-day floor (rounded up to a week), blocking, open mode with a daily cap, Turnstile");
}

// ---- S7b: the person check is required, spent once, and a retry gets its receipt ----------------
{
  const t = makeEnv({ MIN_N: "1" });
  const a = await t.signIn(70); await t.approve(70);
  const b = await t.signIn(71); await t.approve(71);
  // No Turnstile secret set: sharing is refused, never waved through.
  const unset = { ...t.env }; delete unset.TURNSTILE_SECRET;
  const r0 = await worker.fetch(new Request(API + "/submit", { method: "POST", headers: { Origin: SITE, "Content-Type": "application/json", Authorization: "Bearer " + a.token }, body: JSON.stringify({ record: good, turnstile: "human-x" }) }), unset);
  assert.strictEqual(r0.status, 503, "missing Turnstile secret fails closed");
  // One solved check can't be spent by two accounts, even if Cloudflare would accept it twice.
  assert.strictEqual((await t.share(a.token, good, "human-same")).status, 200);
  const dup = await t.share(b.token, good, "human-same");
  assert.strictEqual(dup.status, 403, "a reused person check is refused");
  assert.strictEqual(t.mem.get("week:" + weekOf(t.clock.t)).n, 1);
  // The first reply got lost and the browser retries with a stale check: it gets the receipt.
  const retry = await t.share(a.token, good, "stale-token");
  assert.strictEqual(retry.status, 200); assert.strictEqual((await retry.json()).already, true, "retry gets the receipt");
  ok("S7b person check: required (fails closed), spent with the vote, retries get a receipt");
}

// ---- Google sign-in: no age to check, so the owner always approves -------------------------------
{
  const t = makeEnv({ ENROLLMENT: "open", MIN_N: "1" });
  const s = await t.signInGoogle("1234567890");
  // The Google redirect carries PKCE, asks only for openid + email, and lets you pick an account.
  assert.strictEqual(s.gl.origin + s.gl.pathname, "https://accounts.google.com/o/oauth2/v2/auth");
  assert.strictEqual(s.gl.searchParams.get("scope"), "openid email");
  assert.strictEqual(s.gl.searchParams.get("code_challenge_method"), "S256");
  assert.strictEqual(s.gl.searchParams.get("redirect_uri"), API + "/auth/callback", "same callback as GitHub");
  assert.strictEqual(s.account.provider, "google");
  assert.strictEqual(s.account.login, "person1234567890@example.com", "the email names the account for the owner");
  assert.strictEqual(s.account.status, "pending", "even in open mode, a Google account waits for the owner");
  const row = t.mem.get("user:g:1234567890");
  assert.ok(row && !("createdAt" in row) && row.eligibleWeek === row.joinedWeek, "no age is stored or needed");
  assert.strictEqual((await t.approve("g:1234567890")).status, 200);
  const again = await t.signInGoogle("1234567890");
  assert.strictEqual(again.account.status, "approved");
  assert.strictEqual((await t.share(again.token)).status, 200, "an approved Google account can share");
  assert.strictEqual((await (await t.share(again.token)).json()).already, true, "and counts once");
  // A GitHub account and a Google account with the same number are different accounts.
  const gh = await t.signIn(1234567890);
  assert.strictEqual(gh.account.provider, "github"); assert.strictEqual(gh.account.status, "approved", "aged GitHub: auto-approved in open mode");
  assert.strictEqual(gh.account.shared, false);
  // Tokens that aren't for this app, from someone else, unverified or expired are refused.
  for (const bad of [{ aud: "other-app" }, { iss: "https://evil.example" }, { email_verified: false }, { exp: 1 }, { sub: "not a number" }]) {
    const r = await t.signInGoogle("555", bad);
    assert.ok(!r.token && r.html.includes("Google sign-in failed"), JSON.stringify(bad));
  }
  // Delete signs the Google account out everywhere, like GitHub.
  assert.strictEqual((await t.json("POST", "/account/delete", {}, again.token)).status, 200);
  assert.strictEqual((await t.rank(again.token)).status, 401);
  // Unknown provider, or Google not set up: refused before anything is stored.
  const c = await sha256b64("k".repeat(43));
  assert.strictEqual((await t.call(`/auth/start?provider=apple&challenge=${c}&origin=${encodeURIComponent(SITE)}`)).status, 400);
  const off = makeEnv({ GOOGLE_CLIENT_ID: null });
  assert.strictEqual((await off.call(`/auth/start?provider=google&challenge=${c}&origin=${encodeURIComponent(SITE)}`)).status, 503);
  ok("Google sign-in: PKCE, openid+email only, token checks, always owner-approved, counts once, separate from GitHub");
}

// ---- S1b: deleting the account doesn't reset the cooldown or a block -----------------------------
{
  const o = makeEnv({ ENROLLMENT: "open", MIN_N: "1" });
  const a = await o.signIn(80);
  assert.strictEqual((await o.share(a.token)).status, 200);
  const other = await o.signIn(80);   // a second tab, still signed in
  // A sign-in that got as far as its one-use ticket, but wasn't redeemed yet.
  const v = "u".repeat(43), c = await sha256b64(v);
  const g = new URL((await o.call(`/auth/start?challenge=${c}&origin=${encodeURIComponent(SITE)}`)).headers.get("Location"));
  o.github.set("cz", { id: 80, login: "user80", created_at: "2020-01-01T00:00:00Z", codeChallenge: g.searchParams.get("code_challenge") });
  const pending = /"ticket":"([^"]+)"/.exec(await (await o.call(`/auth/callback?code=cz&state=${g.searchParams.get("state")}`)).text())[1];
  assert.strictEqual((await o.json("POST", "/account/delete", {}, a.token)).status, 200);
  assert.strictEqual((await o.rank(other.token)).status, 401, "deleting signs out every session");
  assert.strictEqual((await o.json("POST", "/auth/redeem", { ticket: pending, verifier: v })).status, 401, "and cancels unused sign-in tickets");
  const back = await o.signIn(80);
  assert.strictEqual(back.account.status, "approved", "open mode lets the account back in");
  assert.strictEqual((await (await o.share(back.token)).json()).already, true, "but it can't be counted again");
  assert.strictEqual(o.mem.get("week:" + weekOf(o.clock.t)).n, 1);
  // Blocking an account that shared also closes its rank.
  const sb = await o.signIn(86); await o.share(sb.token); await o.approve(86, "blocked");
  assert.strictEqual((await o.rank((await o.signIn(86)).token)).status, 403, "blocked: no rank data");
  // A blocked account that deletes itself comes back blocked.
  const bad = await o.signIn(81); await o.approve(81, "blocked");
  await o.json("POST", "/account/delete", {}, bad.token);
  assert.strictEqual((await o.signIn(81)).account.status, "blocked");
  // An account with 200 open sessions can still delete itself (deletes go in chunks of 128).
  const many = await o.signIn(84); await o.share(many.token);
  for (let i = 0; i < 200; i++) o.mem.set("sess:!m" + String(i).padStart(4, "0"), { uid: "84", exp: Date.now() + 3600000 });
  assert.strictEqual((await o.json("POST", "/account/delete", {}, many.token)).status, 200, "200 sessions deleted in chunks");
  assert.strictEqual([...o.mem.keys()].filter((k) => k.startsWith("sess:!m")).length, 0);
  // A year later, delete and rejoin again: still counted once.
  const back2 = await o.signIn(80);
  await o.json("POST", "/account/delete", {}, back2.token);
  o.nextWeek(52);
  const back3 = await o.signIn(80);
  assert.strictEqual((await (await o.share(back3.token)).json()).already, true, "a year later, still once");
  // Invite mode: a returning sharer waits for approval again, but still sees the rank.
  const inv = makeEnv({ MIN_N: "1" });
  const r1 = await inv.signIn(85); await inv.approve(85); await inv.share(r1.token);
  await inv.json("POST", "/account/delete", {}, r1.token);
  const r2 = await inv.signIn(85);
  assert.strictEqual(r2.account.status, "pending"); assert.strictEqual(r2.account.shared, true, "page is told it already shared");
  assert.strictEqual((await inv.rank(r2.token)).status, 200, "and the rank stays unlocked");
  ok("S1b delete-and-rejoin can't count twice or escape a block; deletion signs out every session and ticket");
}

// ---- S1 + S6: once per 12 weeks, atomic; rank only for recent sharers -------------------------
{
  const t = makeEnv({ MIN_N: "1" });
  const a = await t.signIn(30); await t.approve(30);
  assert.strictEqual((await t.rank(null)).status, 401, "signed out: no rank data");
  assert.strictEqual((await t.rank(a.token)).status, 403, "signed in but hasn't shared: no rank data");
  // 100 shares at once from one account: exactly one counts.
  const results = await Promise.all(Array.from({ length: 100 }, () => t.share(a.token)));
  assert.ok(results.every((r) => r.status === 200));
  const bodies = await Promise.all(results.map((r) => r.json()));
  assert.strictEqual(bodies.filter((b) => !b.already).length, 1, "only one of 100 parallel shares counted");
  const wk = weekOf(t.clock.t);
  assert.strictEqual(t.mem.get("week:" + wk).n, 1);
  assert.strictEqual((await t.rank(a.token)).status, 200, "shared: rank data");
  // Weeks and a year later: still counted once, and the rank stays unlocked.
  for (const weeks of [11, 1, 40]) {
    t.nextWeek(weeks);
    const again = await t.signIn(30);
    assert.strictEqual((await (await t.share(again.token)).json()).already, true, "counted once, ever");
    assert.strictEqual((await t.rank(again.token)).status, 200, "rank stays unlocked");
  }
  ok("S1 each account counts once, ever (100 parallel tries -> 1 vote, refused again at +12 and +52 weeks); S6 rank data only for sharers");
}

// ---- Releases: disjoint cohorts, thresholds, noise, gating, and S3 storage scan -----------------
{
  const t = makeEnv({ MIN_N: "200", HABIT_MIN: "1000" });
  const users = [];
  for (let i = 0; i < 199; i++) {
    const s = await t.signIn(1000 + i); await t.approve(1000 + i);
    users.push(s);
    const score = (i * 37) % 101;
    assert.strictEqual((await t.share(s.token, { schema: SCHEMA, score, dimensions: {} })).status, 200);
  }
  t.nextWeek();
  const pub0 = await (await t.call("/stats", { headers: { Origin: SITE } })).json();
  assert.strictEqual(pub0.last_release, null, "199 shares: nothing published");
  assert.ok(!JSON.stringify(pub0).match(/bands|dims|199/), "public stats show no live counts");
  const last = await t.signIn(2000); await t.approve(2000);
  await t.share(last.token, { schema: SCHEMA, score: 90, dimensions: {} });
  t.nextWeek();
  let me = await t.signIn(2000);                 // sessions last an hour; sign in again
  const r = await (await t.rank(me.token)).json();
  assert.strictEqual(r.overall.n, 200, "200 shares: the cohort is released");
  assert.strictEqual(r.overall.bands.length, 10);
  assert.strictEqual(r.overall.enrollment, "invite", "each release says how accounts were admitted");
  assert.strictEqual(r.habits, null, "habits wait for 1,000");
  const sumBands = r.overall.bands.reduce((a, b) => a + b, 0);
  assert.notDeepStrictEqual(r.overall.bands, Array(10).fill(20), "bands are noised");
  assert.ok(Math.abs(sumBands - 200) < 60, "noise is small next to the cohort");
  const pub = await (await t.call("/stats", { headers: { Origin: SITE } })).json();
  assert.deepStrictEqual(Object.keys(pub.last_release).sort(), ["n", "week"], "public: cohort size and week only");
  // Released counters are deleted: the next release needs 200 brand-new shares.
  const left = [...t.mem].filter(([k]) => k.startsWith("week:")).map(([, w]) => w);
  assert.ok(left.every((w) => w.n === 0 && w.score.every((c) => c === 0)), "released overall counters zeroed");
  assert.strictEqual(left.reduce((x, w) => x + w.hall, 0), 200, "the same shares still wait for the habit release");
  t.nextWeek();
  me = await t.signIn(2000);
  const again = await (await t.rank(me.token)).json();
  assert.deepStrictEqual(again.overall, r.overall, "no new shares: the same release, no differencing");
  // S3: no stored value has both an account and a score.
  for (const [k, v] of t.mem) {
    const text = JSON.stringify(v);
    if (k.startsWith("user:")) assert.ok(!/score|bands|dims|Direction/.test(text), k + " holds no scores");
    if (k.startsWith("week:") || k.startsWith("release:")) assert.ok(!/githubId|login|user/.test(text), k + " holds no account");
    assert.ok(/^(user|sess|tick|state|week|release|checked|swept|hour|approvals|human|cool):?/.test(k), "unexpected key " + k);
  }
  for (const [k, v] of t.mem) if (k.startsWith("user:")) assert.ok(!("lastShareTime" in v) && Number.isInteger(v.lastShareWeek ?? 0), "only a week number is kept");
  ok("releases: none below 200, disjoint cohorts, signed noise, enrollment label, public shows size + week only; S3 storage scan clean");
}

// ---- Shares older than 12 weeks expire unreleased (no account twice in one cohort) ---------------
{
  const t = makeEnv({ MIN_N: "3" });
  for (const id of [40, 41]) { const s = await t.signIn(id); await t.approve(id); await t.share(s.token); }
  t.nextWeek(13);
  const s = await t.signIn(42); await t.approve(42); await t.share(s.token);
  const s40 = await t.signIn(40); await t.share(s40.token);   // 40 again: not counted
  t.nextWeek();
  const s42 = await t.signIn(42);
  const r = await (await t.rank(s42.token)).json();
  assert.strictEqual(r.overall, null, "the 13-week-old shares expired and 40 isn't counted twice, so only 1 is pooled (< 3)");
  ok("old unreleased shares expire after 12 weeks");
}

// ---- Each share counts once per kind of release; labels; crash-safe; weekly cron ----------------
{
  const o = makeEnv({ ENROLLMENT: "open", MIN_N: "2", HABIT_MIN: "3", DAILY_APPROVALS: "10" }, { noiseless: true });
  const seen = { overall: [], habits: [] };
  const look = async (id) => {
    const r = await (await o.rank((await o.signIn(id)).token)).json();
    for (const k of ["overall", "habits"]) if (r[k] && !seen[k].some((x) => x.week === r[k].week)) seen[k].push(r[k]);
    return r;
  };
  const a = await o.signIn(90); await o.share(a.token);                       // auto-approved
  const b = await o.signIn(91, { ageDays: 30 }); await o.approve(91);         // owner-approved, too new yet
  o.nextWeek(26);
  const b2 = await o.signIn(91, { ageDays: 30 + 182 });
  await o.share(b2.token);
  const c = await o.signIn(92); await o.share(c.token);
  o.nextWeek();
  let r = await look(92);
  assert.strictEqual(r.overall.n, 2); assert.strictEqual(r.overall.enrollment, "mixed", "a cohort with both kinds says mixed");
  assert.strictEqual(r.habits, null);
  const d = await o.signIn(93); await o.share(d.token);
  o.nextWeek();
  r = await look(93);
  assert.ok(r.habits && Number.isInteger(r.habits.n) && r.habits.n >= 1, "habits release once 3 shares are pooled; its count is noised");
  o.nextWeek(); await look(93); o.nextWeek(); await look(93);
  assert.strictEqual(seen.habits.length, 1, "each habit share in exactly one habit release");
  assert.ok([...o.mem].filter(([k]) => k.startsWith("week:")).every(([, w]) => w.hall === 0 && w.hn === 0), "habit counters retired");
  assert.strictEqual(seen.overall.reduce((x, y) => x + y.n, 0), 2, "the third overall share waits for a new cohort, not a repeat");
  // Whether the last share had habit scores doesn't change whether habits are released.
  for (const dims of [good.dimensions, {}]) {
    const w = makeEnv({ MIN_N: "2", HABIT_MIN: "3" }, { noiseless: true });
    for (const id of [300, 301]) { const s = await w.signIn(id); await w.approve(id); await w.share(s.token); }
    const s = await w.signIn(302); await w.approve(302); await w.share(s.token, { schema: SCHEMA, score: 40, dimensions: dims });
    w.nextWeek();
    const rr = await (await w.rank((await w.signIn(302)).token)).json();
    assert.ok(rr.habits, "habit release happens either way (" + (Object.keys(dims).length ? "with" : "without") + " habits)");
    assert.ok([...w.mem].filter(([k]) => k.startsWith("week:")).every(([, x]) => x.hall === 0), "the habit cohort closes the same week either way");
  }
  // Enough shares waiting, but almost none with habit scores: no habit ranking from noise, and
  // the cohort is used up so it's never looked at twice.
  const z = makeEnv({ MIN_N: "3", HABIT_MIN: "3" }, { noiseless: true });
  for (const id of [310, 311, 312]) { const s = await z.signIn(id); await z.approve(id); await z.share(s.token, { schema: SCHEMA, score: 50, dimensions: {} }); }
  z.nextWeek();
  const zr = await (await z.rank((await z.signIn(310)).token)).json();
  assert.strictEqual(zr.habits, null, "no habit scores: no habit ranking");
  assert.ok([...z.mem].filter(([k]) => k.startsWith("week:")).every(([, w]) => w.hall === 0), "the habit cohort is used up anyway");
  assert.strictEqual(enrollmentLabel(0, 5), "invite"); assert.strictEqual(enrollmentLabel(5, 5), "open");

  // A crash in the middle of a release changes nothing; the next try publishes.
  const t = makeEnv({ MIN_N: "1" });
  const s = await t.signIn(95); await t.approve(95); await t.share(s.token);
  t.nextWeek();
  await t.bench.sweep();   // today's cleanup first, so the crash below hits the release itself
  const before = JSON.stringify([...t.mem].filter(([k]) => k.startsWith("week:")));
  t.faults.failNextPut = true;
  await assert.rejects(t.bench.release(), /simulated crash/);
  assert.strictEqual(JSON.stringify([...t.mem].filter(([k]) => k.startsWith("week:"))), before, "counters intact after a crash");
  assert.ok(!t.mem.has("release:overall") && t.mem.get("checked") !== weekOf(t.clock.t), "no release, not marked as checked");
  // The weekly cron publishes it with no visitors at all.
  const jobs = [];
  await worker.scheduled({}, t.env, { waitUntil: (p) => jobs.push(p) });
  await Promise.all(jobs);
  assert.strictEqual(t.mem.get("release:overall").n, 1, "published by the weekly cron");
  // Cleanup runs daily on its own marker and pages through thousands of expired keys.
  for (let i = 0; i < 2500; i++) t.mem.set("sess:!x" + String(i).padStart(5, "0"), { uid: "1", exp: 0 });
  t.clock.t = new Date(t.clock.t.getTime() + 86400000);
  await t.bench.release();
  assert.strictEqual([...t.mem.keys()].filter((k) => k.startsWith("sess:!x")).length, 0, "2,500 expired sessions swept in pages");
  ok("each share in one overall and one habit release; habit release can't reveal who sent habits; labels; crash-safe; cron; paged cleanup");
}

// ---- Settings are checked: a bad value stops the service instead of weakening it -------------------
{
  for (const bad of [{ EPS_HABIT: "0.2" }, { EPS_OVERALL: "0" }, { EPS_OVERALL: "1e-20" }, { EPS_HABIT_COUNT: "0.5" }, { WINDOW_WEEKS: "abc" }, { MIN_N: "-5" }, { ENROLLMENT: "everyone" }]) {
    assert.throws(() => config(bad), /bad settings/, JSON.stringify(bad));
  }
  assert.strictEqual(config({ EPS_HABIT: "0.05" }).EPS_HABIT, 0.05, "stronger noise is allowed");
  const t = makeEnv();
  const broken = await worker.fetch(new Request(API + "/stats", { headers: { Origin: SITE } }), { ...t.env, WINDOW_WEEKS: "twelve" });
  assert.strictEqual(broken.status, 503);
  ok("settings: weaker noise, broken cooldowns or unknown modes are refused (503)");
}

// ---- Front-door checks ---------------------------------------------------------------------------
{
  const t = makeEnv();
  const s = await t.signIn(50); await t.approve(50);
  assert.strictEqual((await t.json("POST", "/submit", { record: good, turnstile: "human" }, s.token, "https://evil.example")).status, 403);
  assert.strictEqual((await t.call("/submit", { method: "POST", headers: { Origin: SITE, "Content-Type": "text/plain", Authorization: "Bearer " + s.token }, body: "{}" })).status, 415);
  assert.strictEqual((await t.json("POST", "/submit", { record: good, turnstile: "human", pad: "x".repeat(MAX_BODY) }, s.token)).status, 413);
  assert.strictEqual((await t.json("POST", "/submit", { record: { ...good, dimensions: [] }, turnstile: "human" }, s.token)).status, 400);
  assert.strictEqual((await t.call("/admin/users", { headers: { Authorization: "Bearer wrong" } })).status, 403);
  const users = await (await t.call("/admin/users", { headers: { Authorization: "Bearer admin-secret-0123456789" } })).json();
  assert.deepStrictEqual(Object.keys(users.users[0]).sort(), ["approved_by", "id", "joined_week", "login", "old_enough_from", "provider", "shared", "status"]);
  let limited = 0;
  const env2 = { ...t.env, LIMITER: { limit: async () => { limited++; return { success: false }; } } };
  const lr = await worker.fetch(new Request(API + "/submit", { method: "POST", headers: { Origin: SITE, "Content-Type": "application/json", Authorization: "Bearer " + s.token }, body: "{}" }), env2);
  assert.strictEqual(lr.status, 429); assert.strictEqual(limited, 1);
  const del = await t.json("POST", "/account/delete", {}, s.token);
  assert.strictEqual(del.status, 200); assert.ok(!t.mem.has("user:50"), "account deleted on request");
  ok("front door: origin, JSON only, size cap, rate limit, owner-only user list, account deletion");
}

// ---- S4 + S5 + usefulness: simulations ------------------------------------------------------
{
  const cfg = config();
  for (const A of [1, 10, 49]) assert.strictEqual(attackerShare(A, 200), A / (A + 200));
  assert.ok(worstCaseShift(10, 200) <= 3, "10 fake accounts move a median person's rank by 3 points at most");
  // The exact percentile code on clean counts, and robust to signed noise.
  assert.strictEqual(percentile(Array(10).fill(20), 200, 55), 55);
  assert.strictEqual(percentile([-3, 2, 0, 0, 0, 0, 0, 0, 0, 201], 200, 5), 0);
  assert.strictEqual(percentile([0, 0, 0, 0, 0, 0, 0, 0, 0, 200], 200, 100), 50);
  const n = addNoise(Array(10).fill(30), 0.5);
  assert.ok(n.every(Number.isInteger) && n.some((x) => x !== 30));
  const g = guessRate(40000);
  assert.ok(g <= 0.20, "S5: worst-case guess of a target's range " + (g * 100).toFixed(1) + "% must be <= 20%");
  const wg = worstGuess(40000);
  assert.ok(wg.rate <= 0.20, `S5: even if who sends habits depends on the score (${wg.split}), the guess is ${(wg.rate * 100).toFixed(1)}%`);
  const e200 = rankError(200, cfg.EPS_OVERALL, 1500);
  const eHab = rankError(1000, cfg.EPS_HABIT, 800);
  assert.ok(e200 <= 10, "overall rank within 10 points at 200 (95%): " + e200);
  assert.ok(eHab <= 10, "habit rank within 10 points at 1,000 (95%): " + eHab);
  ok(`S4 attacker share = A/n; S5 guess ${(g * 100).toFixed(1)}%, worst habit split ${(wg.rate * 100).toFixed(1)}% (blind 10%); rank error ${e200} pts at 200, habits ${eHab} pts at 1,000`);
}

console.log(`compare-service: all checks passed (${passed} groups)`);
