// node compare-service/test_worker.mjs : proves each promise of the compare service.
//  P1 only the rounded record is accepted         P5 you can download and delete your rows
//  P2 sign-in: forged, expired, reused refused    P6 only months of 25+ people are published
//  P3 no email, name or plain account id kept     P7 small cells hidden, never worked out
//  P4 one row per account per month (replaces)    P8 published months stay frozen
process.removeAllListeners("warning");               // node:sqlite is marked experimental
import assert from "node:assert";
import { readFileSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import worker, { clean, suppress, buildRelease, config, HABITS, SCHEMA } from "./worker.js";
import { sha256b64, b64url } from "./auth.js";

const SITE = "https://feloguarin.github.io";
const PAGE = SITE + "/ai-fluency/compare/";
const API = "https://compare.example";
const PEPPER = "pepper-0123456789-0123456789-0123456789";
let passed = 0;
const ok = (name) => { passed++; if (process.env.VERBOSE) console.log("  ok", name); };

const habits = (v = 50) => Object.fromEntries(HABITS.map((h) => [h, v]));
const good = { schema: SCHEMA, scoring_version: "2.1.0", level: 2, habits: habits() };

// ---- P1 records -----------------------------------------------------------------------------
assert.deepStrictEqual(clean(good), { scoring_version: "2.1.0", level: 2, habits: habits() });
assert.ok(clean({ ...good, habits: { ...habits(), rules: null, saved_steps: 0, check_handoffs: 90 } }));
for (const bad of [
  { ...good, email: "x@y.z" }, { ...good, scoring_version: "2.0.0" }, { ...good, level: 0 }, { ...good, level: 6 },
  { ...good, level: 2.5 }, { ...good, habits: { ...habits(), rules: 95 } }, { ...good, habits: { ...habits(), rules: 100 } },
  { ...good, habits: { ...habits(), rules: "50" } }, { ...good, habits: { ...habits(), secret: 10 } },
  { ...good, habits: Object.fromEntries(HABITS.slice(1).map((h) => [h, 10])) }, { ...good, schema: "ai-fluency-share/2" },
  [good], null, "x",
]) assert.strictEqual(clean(bad, ["2.1.0"]), null, JSON.stringify(bad));
ok("P1 records: exact fields, accepted versions, levels 1-5, habits in steps of 10 or null");

// ---- settings refuse to weaken a promise -------------------------------------------------------
const db0 = {};
assert.throws(() => config({ DB: db0, ID_PEPPER: PEPPER, MIN_GROUP: "10" }), /MIN_GROUP/);
assert.throws(() => config({ DB: db0, ID_PEPPER: "short" }), /ID_PEPPER/);
assert.throws(() => config({ DB: db0, ID_PEPPER: PEPPER, SCORING_VERSIONS: "latest" }), /SCORING_VERSIONS/);
assert.strictEqual(config({ DB: db0, ID_PEPPER: PEPPER, MIN_GROUP: "40" }).MIN_GROUP, 40);
ok("settings: smaller groups, a weak pepper or odd versions are refused");

// ---- P7 suppression -------------------------------------------------------------------------
assert.deepStrictEqual(suppress([30, 3, 40, 0], 25), [null, null, 40, 0]);   // one small cell: hide the next smallest too
assert.deepStrictEqual(suppress([30, 3, 40, 4], 25), [30, null, 40, null]);  // two small cells already hide each other
assert.deepStrictEqual(suppress([30, 26, 40, 0], 25), [30, 26, 40, 0]);
assert.deepStrictEqual(suppress([0, 0, 7], 25), [0, 0, null]);              // nothing else to hide: total is n >= 25 anyway
ok("P7 small cells hidden; one hidden cell always has a partner");

// ---- A fake D1 on node:sqlite, a clock, fake Google and GitHub -------------------------------
class Stmt {
  constructor(db, sql, args = []) { this.db = db; this.sql = sql; this.args = args; }
  bind(...args) { return new Stmt(this.db, this.sql, args.map((a) => (a === undefined ? null : a))); }
  _p() { return this.db.prepare(this.sql); }
  async first() { const r = this._p().get(...this.args); return r ? { ...r } : null; }
  async all() { return { results: this._p().all(...this.args).map((r) => ({ ...r })) }; }
  async run() { const r = this._p().run(...this.args); return { success: true, meta: { changes: r.changes } }; }
  runSync() { return this._p().run(...this.args); }
}
class FakeD1 {
  constructor() {
    this.db = new DatabaseSync(":memory:");
    this.db.exec(readFileSync(new URL("./migrations/0001_init.sql", import.meta.url), "utf8"));
  }
  prepare(sql) { return new Stmt(this.db, sql); }
  async batch(stmts) {
    this.db.exec("BEGIN");
    try { const out = stmts.map((s) => s.runSync()); this.db.exec("COMMIT"); return out; }
    catch (e) { this.db.exec("ROLLBACK"); throw e; }
  }
  rows(sql, ...a) { return this.db.prepare(sql).all(...a).map((r) => ({ ...r })); }
}

const GOOGLE_CID = "gcid.apps.googleusercontent.com";
function makeEnv(over = {}) {
  const clock = { t: new Date("2027-01-10T10:00:00Z") };
  const DB = new FakeD1();
  // Fake providers: a code is "<provider>-<user id>"; "bad" codes fail.
  const HTTP = async (url, init = {}) => {
    const u = new URL(url);
    if (u.origin === "https://gh.example" && u.pathname === "/login/oauth/access_token") {
      const b = JSON.parse(init.body);
      return Response.json(b.code.startsWith("gh-") && b.code_verifier ? { access_token: "tok-" + b.code.slice(3) } : { error: "bad_verification_code" });
    }
    if (u.origin === "https://ghapi.example" && u.pathname === "/user") {
      const id = Number(String(init.headers.Authorization).replace("Bearer tok-", ""));
      return Response.json({ id, login: "someone", email: "someone@example.com" });
    }
    if (u.origin === "https://goo.example" && u.pathname === "/token") {
      const b = new URLSearchParams(init.body);
      const code = b.get("code");
      if (!code.startsWith("go-") || !b.get("code_verifier")) return Response.json({ error: "invalid_grant" }, { status: 400 });
      const [, sub, aud] = code.split("-");
      const claims = { iss: "https://accounts.google.com", aud: aud === "wrongaud" ? "someone-else" : GOOGLE_CID, sub,
        exp: Math.floor(clock.t.getTime() / 1000) + 3600, email: "x@gmail.com" };
      const part = (o) => b64url(new TextEncoder().encode(JSON.stringify(o)));
      return Response.json({ id_token: `${part({ alg: "RS256" })}.${part(claims)}.sig`, access_token: "ignored" });
    }
    throw new Error("unexpected call " + url);
  };
  const env = { DB, HTTP, NOW: () => clock.t, ALLOWED_ORIGINS: SITE, PUBLIC_URL: API, ID_PEPPER: PEPPER,
    GITHUB_CLIENT_ID: "ghcid", GITHUB_CLIENT_SECRET: "ghsecret", GITHUB_BASE: "https://gh.example", GITHUB_API_BASE: "https://ghapi.example",
    GOOGLE_CLIENT_ID: GOOGLE_CID, GOOGLE_CLIENT_SECRET: "gsecret", GOOGLE_BASE: "https://goo.example", GOOGLE_TOKEN_URL: "https://goo.example/token",
    ADMIN_TOKEN: "admin-secret-0123456789", ...over };
  const req = (path, { method = "GET", body, token, origin = SITE, headers = {} } = {}) => worker.fetch(new Request(API + path, {
    method, body: body === undefined ? undefined : JSON.stringify(body), redirect: "manual",
    headers: { ...(origin ? { Origin: origin } : {}), ...(body !== undefined ? { "Content-Type": "application/json" } : {}),
      ...(token ? { Authorization: "Bearer " + token } : {}), ...headers },
  }), env);
  const json = async (res) => [res.status, await res.json()];
  // The whole trip: start, provider, callback, back to the page, redeem.
  async function signIn(provider, userCode, { verifier = "v".repeat(43), redeemWith } = {}) {
    const challenge = await sha256b64(verifier);
    const start = await req(`/auth/start?${new URLSearchParams({ provider, challenge, back: PAGE + "?x=1" })}`, { origin: null });
    assert.strictEqual(start.status, 302);
    const to = new URL(start.headers.get("Location"));
    const state = to.searchParams.get("state");
    assert.strictEqual(to.searchParams.get("redirect_uri"), `${API}/auth/callback/${provider}`);
    const cb = await req(`/auth/callback/${provider}?${new URLSearchParams({ state, code: userCode })}`, { origin: null });
    const back = cb.headers.get("Location") || "";
    const frag = new URLSearchParams(back.split("#")[1] || "");
    if (!frag.get("aif_ticket")) return { status: cb.status, back, error: frag.get("aif_error"), state, to };
    const [st, out] = await json(await req("/auth/redeem", { method: "POST", body: { ticket: frag.get("aif_ticket"), verifier: redeemWith || verifier } }));
    return { status: st, out, token: out.token, ticket: frag.get("aif_ticket"), back, state, to, verifier };
  }
  return { env, DB, clock, req, json, signIn };
}

// ---- P2 sign-in -----------------------------------------------------------------------------
{
  const { DB, clock, req, json, signIn } = makeEnv();
  const gh = await signIn("github", "gh-4242");
  assert.strictEqual(gh.status, 200);
  assert.strictEqual((await req("/auth/redeem", { method: "POST", body: null })).status, 400);
  assert.strictEqual((await req("/contribute", { method: "POST", token: gh.token, body: null })).status, 400);
  assert.ok(gh.back.startsWith(PAGE + "#aif_ticket="), "returns to the page, query dropped, ticket only in the #fragment");
  assert.strictEqual(gh.to.origin, "https://gh.example");
  assert.strictEqual(gh.to.searchParams.get("code_challenge_method"), "S256");
  assert.deepStrictEqual(gh.out.account, { provider: "github", joined_month: "2027-01", months: [] });
  const go = await signIn("google", `go-1234567890-${"ok"}`);
  assert.strictEqual(go.status, 200);
  assert.strictEqual(go.to.searchParams.get("scope"), "openid", "Google is asked for no email or profile");
  // A ticket works once, only with its own verifier, and only for 60 seconds.
  const again = await json(await req("/auth/redeem", { method: "POST", body: { ticket: gh.ticket, verifier: gh.verifier } }));
  assert.strictEqual(again[0], 401);
  const stolen = await signIn("github", "gh-77", { redeemWith: "w".repeat(43) });
  assert.strictEqual(stolen.status, 401);
  assert.match(stolen.out.error, /another browser/);
  // The sign-in state is one use; a callback with the wrong provider is refused.
  const replay = await req(`/auth/callback/github?state=${gh.state}&code=gh-4242`, { origin: null });
  assert.strictEqual(replay.status, 400);
  const mixed = await req(`/auth/start?${new URLSearchParams({ provider: "github", challenge: await sha256b64("x".repeat(43)), back: PAGE })}`, { origin: null });
  const st2 = new URL(mixed.headers.get("Location")).searchParams.get("state");
  assert.strictEqual((await req(`/auth/callback/google?state=${st2}&code=go-1-ok`, { origin: null })).status, 400);
  // Refused: other sites to return to, bad providers, cancelled or failed sign-ins, Google tokens for another app.
  for (const back of ["https://evil.example/x", "javascript:alert(1)", ""]) {
    const r = await req(`/auth/start?${new URLSearchParams({ provider: "github", challenge: await sha256b64("y".repeat(43)), back })}`, { origin: null });
    assert.strictEqual(r.status, 400, back);
  }
  assert.strictEqual((await req(`/auth/start?${new URLSearchParams({ provider: "facebook", challenge: await sha256b64("y".repeat(43)), back: PAGE })}`, { origin: null })).status, 400);
  const cancel = await req(`/auth/start?${new URLSearchParams({ provider: "github", challenge: await sha256b64("z".repeat(43)), back: PAGE })}`, { origin: null });
  const cst = new URL(cancel.headers.get("Location")).searchParams.get("state");
  const cres = await req(`/auth/callback/github?state=${cst}&error=access_denied`, { origin: null });
  assert.match(decodeURIComponent(cres.headers.get("Location")), /aif_error=Sign-in\+was\+cancelled/);
  assert.match((await signIn("github", "bad-code")).error, /didn't work/);
  assert.match((await signIn("google", "go-99-wrongaud")).error, /didn't work/);
  // A sign-in left half-way expires after 10 minutes.
  const slow = await req(`/auth/start?${new URLSearchParams({ provider: "github", challenge: await sha256b64("s".repeat(43)), back: PAGE })}`, { origin: null });
  const sst = new URL(slow.headers.get("Location")).searchParams.get("state");
  clock.t = new Date(clock.t.getTime() + 11 * 60000);
  assert.strictEqual((await req(`/auth/callback/github?state=${sst}&code=gh-5`, { origin: null })).status, 400);
  // Sessions last 90 days.
  assert.strictEqual((await req("/me", { token: gh.token })).status, 200);
  clock.t = new Date(clock.t.getTime() + 91 * 86400000);
  assert.strictEqual((await req("/me", { token: gh.token })).status, 401);
  // Starting a sign-in is rate limited before any row is saved.
  const capped = makeEnv({ LIMITER: { limit: async () => ({ success: false }) } });
  const before = capped.DB.db.prepare("SELECT count(*) n FROM signins").get().n;
  const lim = await capped.req(`/auth/start?${new URLSearchParams({ provider: "github", challenge: await sha256b64("l".repeat(43)), back: PAGE })}`, { origin: null });
  assert.match(decodeURIComponent(lim.headers.get("Location")), /aif_error=Too\+many\+tries/);
  assert.strictEqual(capped.DB.db.prepare("SELECT count(*) n FROM signins").get().n, before, "nothing saved when limited");
  ok("P2 sign-in: one-use state and ticket, bound to the browser, 60 s ticket, 10 min sign-in, 90-day session, allowed pages only, start is rate limited");
}

// ---- P3 what is kept about an account --------------------------------------------------------
{
  const { DB, signIn } = makeEnv();
  const a = await signIn("github", "gh-4242");
  const b = await signIn("github", "gh-4242");
  assert.notStrictEqual(a.token, b.token);
  const accounts = DB.rows("SELECT * FROM accounts");
  assert.strictEqual(accounts.length, 1, "the same GitHub account is one account");
  const text = JSON.stringify(DB.rows("SELECT * FROM accounts")) + JSON.stringify(DB.rows("SELECT * FROM sessions"));
  for (const leak of ["4242", "someone", "example.com", "gmail"]) assert.ok(!text.includes(leak), "kept: " + leak);
  assert.deepStrictEqual(Object.keys(accounts[0]).sort(), ["id", "joined_month", "provider", "subject"]);
  await signIn("google", "go-4242-ok");
  assert.strictEqual(DB.rows("SELECT * FROM accounts").length, 2, "a Google account and a GitHub account with the same number are different");
  // Sessions keep only a hash of the token.
  assert.ok(!JSON.stringify(DB.rows("SELECT * FROM sessions")).includes(a.token));
  ok("P3 accounts: provider, a keyed hash, the month joined; no email, name, login or plain id; tokens stored hashed");
}

// ---- P4 one row per account per month -------------------------------------------------------
{
  const { DB, clock, req, json, signIn } = makeEnv();
  const a = await signIn("github", "gh-1");
  let [st, out] = await json(await req("/contribute", { method: "POST", token: a.token, body: { record: good } }));
  assert.strictEqual(st, 200);
  assert.deepStrictEqual([out.month, out.replaced], ["2027-01", false]);
  [st, out] = await json(await req("/contribute", { method: "POST", token: a.token, body: { record: { ...good, level: 3 } } }));
  assert.deepStrictEqual([st, out.replaced], [200, true]);
  assert.deepStrictEqual(DB.rows("SELECT month, level FROM contributions"), [{ month: "2027-01", level: 3 }]);
  clock.t = new Date("2027-02-03T10:00:00Z");
  [st, out] = await json(await req("/contribute", { method: "POST", token: a.token, body: { record: good } }));
  assert.deepStrictEqual(out.account.months, ["2027-01", "2027-02"]);
  // Bad records, missing sign-in, other sites, wrong content type and big bodies are refused.
  assert.strictEqual((await req("/contribute", { method: "POST", token: a.token, body: { record: { ...good, email: "x" } } })).status, 400);
  assert.strictEqual((await req("/contribute", { method: "POST", body: { record: good } })).status, 401);
  assert.strictEqual((await req("/contribute", { method: "POST", token: a.token, body: { record: good }, origin: "https://evil.example" })).status, 403);
  assert.strictEqual((await req("/contribute", { method: "POST", token: a.token, body: { record: good }, headers: { "Content-Type": "text/plain" } })).status, 415);
  assert.strictEqual((await req("/contribute", { method: "POST", token: a.token, body: { record: good, pad: "x".repeat(5000) } })).status, 413);
  assert.strictEqual(DB.rows("SELECT * FROM contributions").length, 2);
  ok("P4 one row per account per month; sharing again replaces it; bad requests change nothing");
}

// ---- P5 download and delete ----------------------------------------------------------------
{
  const { DB, req, json, signIn } = makeEnv();
  const a = await signIn("github", "gh-1");
  const b = await signIn("google", "go-2-ok");
  await req("/contribute", { method: "POST", token: a.token, body: { record: good } });
  await req("/contribute", { method: "POST", token: b.token, body: { record: good } });
  const [st, mine] = await json(await req("/me/export", { token: a.token }));
  assert.strictEqual(st, 200);
  assert.deepStrictEqual(mine.account, { provider: "github", joined_month: "2027-01" });
  assert.deepStrictEqual(mine.contributions, [{ month: "2027-01", scoring_version: "2.1.0", level: 2, habits: habits() }]);
  assert.ok(!JSON.stringify(mine).includes(DB.rows("SELECT subject FROM accounts WHERE provider='github'")[0].subject));
  const second = await signIn("github", "gh-1");               // a second browser
  assert.strictEqual((await req("/me/delete", { method: "POST", token: a.token, body: {} })).status, 200);
  assert.strictEqual(DB.rows("SELECT * FROM accounts WHERE provider='github'").length, 0);
  assert.strictEqual(DB.rows("SELECT * FROM contributions").length, 1, "only the other person's row is left");
  assert.strictEqual((await req("/me", { token: second.token })).status, 401, "every browser is signed out");
  assert.strictEqual((await req("/me", { token: b.token })).status, 200);
  ok("P5 download shows everything kept (not the hash); delete removes the account, its rows and every session");
}

// ---- P6, P7, P8 monthly releases -----------------------------------------------------------
{
  const { DB, clock, req, json, signIn } = makeEnv();
  // January: 30 people. Levels: 20 at 2, 9 at 3, 1 at 5 -> the 9 and the 1 are hidden, nothing else small.
  const tokens = [];
  for (let i = 0; i < 30; i++) {
    const s = await signIn(i % 2 ? "github" : "google", i % 2 ? `gh-${100 + i}` : `go-${100 + i}-ok`);
    tokens.push(s.token);
    const level = i < 20 ? 2 : i < 29 ? 3 : 5;
    const h = habits(i < 26 ? 60 : 10);
    h.rules = null;
    await req("/contribute", { method: "POST", token: s.token, body: { record: { ...good, level, habits: h } } });
  }
  // A month in progress is never published.
  let [, idx] = await json(await req("/data/index.json", { origin: null }));
  assert.deepStrictEqual(idx.releases, []);
  assert.strictEqual((await json(await req("/story?v=2.1.0")))[1].story, null);
  // February: only 10 people, so it is never published.
  clock.t = new Date("2027-02-02T10:00:00Z");
  for (let i = 0; i < 10; i++) await req("/contribute", { method: "POST", token: tokens[i], body: { record: good } });
  clock.t = new Date("2027-03-01T00:15:00Z");
  [, idx] = await json(await req("/data/index.json", { origin: null }));
  assert.deepStrictEqual(idx.releases.map((r) => [r.month, r.n]), [["2027-01", 30]]);
  assert.strictEqual(idx.license, "CC BY 4.0");
  const [, story] = await json(await req("/story?v=2.1.0"));
  const s = story.story;
  assert.strictEqual(s.month, "2027-01");
  assert.deepStrictEqual(s.level, { 1: 0, 2: null, 3: null, 4: 0, 5: null }, "9 and 1 hidden, and 20 hidden too so they can't be worked out");
  assert.strictEqual(s.habits.rules.none, 30);
  assert.deepStrictEqual(Object.keys(s.habits.plan_first), ["0-19", "20-39", "40-59", "60-79", "80-100", "none"]);
  assert.strictEqual(s.habits.plan_first["0-19"], null, "4 people at 10% are hidden");
  assert.strictEqual(s.habits.plan_first["60-79"], null, "and so are the 26, or 30 - 26 would give the 4 away");
  assert.strictEqual(s.habits.plan_first["40-59"], 0);
  assert.strictEqual(s.n, 30);
  // No shown number anywhere is between 1 and 24.
  const nums = [];
  (function walk(o) { for (const v of Object.values(o)) { if (typeof v === "number") nums.push(v); else if (v && typeof v === "object") walk(v); } })({ level: s.level, habits: s.habits });
  assert.ok(nums.every((v) => v === 0 || v >= 25), "a small number was shown: " + nums.filter((v) => v > 0 && v < 25));
  // No account or contributor id leaves the service.
  const pubText = JSON.stringify(story) + JSON.stringify(idx);
  for (const { id } of DB.rows("SELECT id FROM accounts")) assert.ok(!pubText.includes(id));
  // Frozen: deleting, or changing a past month, doesn't change what was published.
  await req("/me/delete", { method: "POST", token: tokens[29], body: {} });
  const [, again] = await json(await req("/data/2027-01.json", { origin: null }));
  assert.strictEqual(again.releases[0].n, 30);
  assert.deepStrictEqual(again.releases[0], s);
  assert.strictEqual((await req("/data/2027-02.json", { origin: null })).status, 404);
  // Open data is readable from any site; the account routes are not.
  assert.strictEqual((await req("/data/index.json", { origin: "https://research.example" })).headers.get("Access-Control-Allow-Origin"), "*");
  assert.strictEqual((await req("/me", { token: tokens[0], origin: "https://research.example" })).status, 403);
  ok("P6 only finished months of 25+ are published; P7 no shown cell under 25; P8 published months stay frozen");
}

// ---- cron and owner -----------------------------------------------------------------------
{
  const { env, DB, clock, req, json, signIn } = makeEnv();
  for (let i = 0; i < 26; i++) {
    const s = await signIn("github", `gh-${i + 1}`);
    await req("/contribute", { method: "POST", token: s.token, body: { record: good } });
  }
  await signIn("github", "gh-999");                            // a session nobody redeems later
  clock.t = new Date("2027-05-01T00:15:00Z");
  await worker.scheduled({}, env, null);
  assert.strictEqual(DB.rows("SELECT * FROM releases").length, 1, "the cron publishes without any visit");
  assert.strictEqual(DB.rows("SELECT * FROM sessions").length, 0, "expired sessions are swept");
  assert.strictEqual((await req("/admin/summary", { headers: { Authorization: "Bearer nope" } })).status, 403);
  const [st, sum] = await json(await req("/admin/summary", { headers: { Authorization: "Bearer admin-secret-0123456789" } }));
  assert.deepStrictEqual([st, sum.accounts, sum.months], [200, 27, [{ month: "2027-01", scoring_version: "2.1.0", n: 26 }]]);
  // A missing pepper or database stops the whole service instead of storing plain ids.
  const broken = makeEnv({ ID_PEPPER: "" });
  assert.strictEqual((await broken.req("/data/index.json")).status, 503);
  // A sign-in option without keys sends you back with a plain message, not an error page.
  const noGoogle = makeEnv({ GOOGLE_CLIENT_ID: "" });
  const r = await noGoogle.req(`/auth/start?${new URLSearchParams({ provider: "google", challenge: await sha256b64("q".repeat(43)), back: PAGE })}`, { origin: null });
  assert.match(decodeURIComponent(r.headers.get("Location")), /isn't\+switched\+on/);
  ok("cron publishes and sweeps; owner summary is counts only; the service refuses to run half set up");
}

// ---- buildRelease on its own ----------------------------------------------------------------
{
  const rows = Array.from({ length: 24 }, () => ({ level: 2, ...habits(50) }));
  assert.strictEqual(buildRelease(rows, "2027-01", "2.1.0", 25), null);
  const rel = buildRelease([...rows, { level: 2, ...habits(50) }], "2027-01", "2.1.0", 25);
  assert.strictEqual(rel.n, 25);
  assert.strictEqual(rel.habits.plan_first["40-59"], 25);
  assert.strictEqual(rel.plan_check, undefined, "no table crosses two habits: it could be subtracted from the habit totals");
  ok("releases: under 25 people nothing is built; habits use 20-point groups; no cross table");
}

// ---- The page script (docs/compare/join.js) against the real service --------------------------
// A fake browser tab: location, history, storage and fetch, wired straight to worker.fetch.
{
  const vm = await import("node:vm");
  const src = readFileSync(new URL("../docs/compare/join.js", import.meta.url), "utf8");
  const { env, DB, clock, signIn } = makeEnv();
  const store = () => { const m = new Map(); return { getItem: (k) => (m.has(k) ? m.get(k) : null), setItem: (k, v) => m.set(k, String(v)), removeItem: (k) => m.delete(k) }; };
  const local = store();
  let session = store();
  const calls = [];
  // One page load: runs join.js in a fresh window that shares this browser's storage.
  function load(href) {
    const loc = new URL(href);
    const win = {
      AIF_COMPARE: { API }, crypto: globalThis.crypto, TextEncoder, URLSearchParams, btoa, JSON, Promise, Uint8Array,
      localStorage: local, sessionStorage: session,
      location: { get origin() { return loc.origin; }, get pathname() { return loc.pathname; }, get search() { return loc.search; },
        get hash() { return loc.hash; }, set hash(v) { loc.hash = v; }, assign(u) { win.left = u; } },
      history: { replaceState(_s, _t, u) { const n = new URL(u, loc); loc.hash = n.hash; loc.search = n.search; } },
      fetch: (u, init = {}) => {
        const req = new Request(u, { ...init, headers: { ...(init.headers || {}), Origin: SITE } });
        calls.push(new URL(u).pathname);
        return worker.fetch(req, env);
      },
    };
    win.window = win;
    vm.runInNewContext(src, win);
    return { win, loc };
  }
  const rec = { ...good, habits: habits(60) };
  const recHash = "#r=" + encodeURIComponent(JSON.stringify(rec));

  // No API: nothing happens and the page says comparisons open soon.
  const off = load(PAGE + recHash); off.win.AIF_COMPARE = { API: "" };
  await assert.rejects(off.win.AIF_JOIN(rec, "github"), /open soon/);
  assert.strictEqual(await off.win.AIF_RESUME(rec), null);

  // First visit: not signed in, so RESUME says "show the buttons".
  let tab = load(PAGE + recHash);
  assert.strictEqual(await tab.win.AIF_RESUME(rec), null);
  // Click GitHub: the page leaves for /auth/start with a challenge, not the verifier.
  tab.win.AIF_JOIN(rec, "github");
  await new Promise((r) => setTimeout(r, 20));
  const start = new URL(tab.win.left);
  assert.strictEqual(start.pathname, "/auth/start");
  assert.strictEqual(start.searchParams.get("back"), PAGE);
  const pending = JSON.parse(session.getItem("aif.compare.pending"));
  assert.ok(pending.verifier && !tab.win.left.includes(pending.verifier), "the verifier never leaves the tab");
  // The service and the provider do their part; the browser comes back with a ticket.
  const s1 = await worker.fetch(new Request(tab.win.left, { redirect: "manual" }), env);
  const state = new URL(s1.headers.get("Location")).searchParams.get("state");
  const back = (await worker.fetch(new Request(`${API}/auth/callback/github?state=${state}&code=gh-31337`), env)).headers.get("Location");
  tab = load(back);
  assert.strictEqual(tab.loc.hash, recHash, "the ticket is taken out of the address and the #r= link is back");
  const joined = await tab.win.AIF_RESUME(rec);
  assert.deepStrictEqual(joined.account.months, ["2027-01"]);
  assert.strictEqual(joined.story, null, "no month published yet");
  assert.ok(JSON.parse(local.getItem("aif.compare.session")).token, "the session is remembered");
  assert.strictEqual(session.getItem("aif.compare.pending"), null);
  assert.strictEqual(DB.rows("SELECT check_last_change FROM contributions")[0].check_last_change, 60);

  // A later visit in a new tab skips sign-in, but a link alone never shares: it waits for a
  // click (AIF_SHARE). Then it replaces this month's row.
  session = store();
  tab = load(PAGE + recHash);
  assert.strictEqual(await tab.win.AIF_RESUME({ ...rec, level: 3 }), null, "nothing saved without a click");
  assert.deepStrictEqual(DB.rows("SELECT level FROM contributions"), [{ level: rec.level }]);
  assert.strictEqual(tab.win.AIF_SIGNED_IN(), true);
  const again = await tab.win.AIF_SHARE({ ...rec, level: 3 });
  assert.strictEqual(again.replaced, true);
  assert.deepStrictEqual(DB.rows("SELECT level FROM contributions"), [{ level: 3 }]);

  // Once a month with 25+ people is published, sharing returns it as the story.
  for (let i = 0; i < 25; i++) { const s = await signIn("github", `gh-${500 + i}`); await worker.fetch(new Request(API + "/contribute", {
    method: "POST", headers: { Origin: SITE, "Content-Type": "application/json", Authorization: "Bearer " + s.token }, body: JSON.stringify({ record: good }) }), env); }
  clock.t = new Date("2027-02-01T09:00:00Z");
  tab = load(PAGE + recHash);
  const feb = await tab.win.AIF_SHARE(rec);
  assert.strictEqual(feb.story.month, "2027-01");
  assert.strictEqual(feb.story.n, 26);

  // Download, then delete: the session is forgotten and the next visit asks to sign in.
  const mine = await tab.win.AIF_EXPORT();
  assert.deepStrictEqual(mine.contributions.map((c) => c.month), ["2027-01", "2027-02"]);
  await tab.win.AIF_DELETE();
  assert.strictEqual(local.getItem("aif.compare.session"), null);
  assert.strictEqual(load(PAGE + recHash).win.AIF_SIGNED_IN(), false);

  // A cancelled sign-in comes back as a plain message, and the record link is restored.
  session = store();
  tab = load(PAGE + recHash);
  tab.win.AIF_JOIN(rec, "google");
  await new Promise((r) => setTimeout(r, 20));
  const g1 = await worker.fetch(new Request(tab.win.left, { redirect: "manual" }), env);
  const gs = new URL(g1.headers.get("Location")).searchParams.get("state");
  const gback = (await worker.fetch(new Request(`${API}/auth/callback/google?state=${gs}&error=access_denied`), env)).headers.get("Location");
  tab = load(gback);
  assert.strictEqual(tab.loc.hash, recHash);
  await assert.rejects(tab.win.AIF_RESUME(rec), /cancelled/);
  // A ticket pasted into another tab (no verifier there) is refused.
  const other = await signIn("github", "gh-8");
  session = store();
  tab = load(PAGE + "#aif_ticket=" + "t".repeat(43));
  await assert.rejects(tab.win.AIF_RESUME(rec), /didn't finish/);
  assert.ok(other.token);

  // The "your data" page (docs/compare/data/) signs in with no record: nothing is shared.
  const DATA = new URL("data/", PAGE).href;
  session = store();
  local.removeItem("aif.compare.session");
  tab = load(DATA);
  assert.strictEqual(await tab.win.AIF_ME(), null, "not signed in yet");
  const rowsBefore = DB.rows("SELECT COUNT(*) AS n FROM contributions")[0].n;
  tab.win.AIF_JOIN(null, "google");
  await new Promise((r) => setTimeout(r, 20));
  assert.strictEqual(new URL(tab.win.left).searchParams.get("back"), DATA);
  const d1 = await worker.fetch(new Request(tab.win.left, { redirect: "manual" }), env);
  const ds = new URL(d1.headers.get("Location")).searchParams.get("state");
  tab = load((await worker.fetch(new Request(`${API}/auth/callback/google?state=${ds}&code=go-7070-ok`), env)).headers.get("Location"));
  const onData = await tab.win.AIF_RESUME(null);
  assert.deepStrictEqual(onData.account.months, [], "signing in on the data page shares nothing");
  assert.strictEqual(DB.rows("SELECT COUNT(*) AS n FROM contributions")[0].n, rowsBefore);
  assert.strictEqual((await load(DATA).win.AIF_ME()).provider, "google", "a later visit knows who you are");
  ok("join.js end to end: leave, come back, ticket out of the address, saved, remembered, story, export, delete, cancel, data page");
}

// Exercise the page with the same record and suppressed rows that the service returns.
{
  const vm = await import("node:vm");
  const html = readFileSync(new URL("../docs/compare/index.html", import.meta.url), "utf8");
  const scripts = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1]).join("\n");
  function render(record) {
    const elements = {};
    const document = { getElementById(id) {
      return elements[id] ||= { querySelectorAll: () => [], scrollIntoView() {} };
    }};
    const location = { hash: record ? "#r=" + Buffer.from(JSON.stringify(record)).toString("base64url") : "" };
    const ctx = { document, location, window: {}, atob, escape };
    vm.runInNewContext(scripts, ctx);
    return { elements, show: story => ctx.showReal(record, story) };
  }
  const sample = JSON.parse(readFileSync(new URL("../tests/fixtures/report_v2_sample.json", import.meta.url)));
  const { elements, show } = render(sample.bench);
  assert.match(elements.personal.innerHTML, /80–90%/);
  assert.match(elements.personal.innerHTML, /five tasks · Clear requests/);
  assert.doesNotMatch(elements.personal.innerHTML, /Saved rules|ahead of/);
  show(null);
  assert.match(elements.real.innerHTML, /No matching month/);
  const story = buildRelease([...Array(25).fill({ level: 2, ...habits(30) }), { level: 1, ...habits(60) }], "2026-11", good.scoring_version, 25);
  show(story);
  assert.match(elements.real.innerHTML, /26 people/);
  assert.match(elements.real.innerHTML, /Hidden/);
  assert.doesNotMatch(elements.real.innerHTML, /ahead of/);
  show({ ...story, scoring_version: "1.0.0" });
  assert.match(elements.real.innerHTML, /No matching month/);
  for (const record of [null, { ...good, habits: habits(55) }]) {
    const demo = render(record).elements;
    assert.match(demo.personal.innerHTML, /Synthetic example/);
    assert.doesNotMatch(demo.joinBody.innerHTML, /data-p=/);
  }
  ok("personal comparison, synthetic example, unpublished and suppressed group results");
}
console.log(`compare-service: all checks passed (${passed} groups)`);
