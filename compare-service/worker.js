/* AI Fluency compare service: a Cloudflare Worker plus one SQLite-backed Durable Object.

   The problem it solves: without accounts, one person could send many fake scores, either
   to skew the benchmark or to surround one real share with known fakes and read it off.

   How:
   - You sign in with GitHub or Google to share. Each account (approved; GitHub accounts must
     also be 180+ days old) counts once, ever. The account list is the owner's user database.
     Google shares no account age, so Google accounts always wait for the owner's approval.
   - Scores never sit next to an account. A share adds 1 to a few counters for its week
     and is thrown away; the account row only gets the week number it last shared.
   - Releases use disjoint cohorts: a share counts in at most one overall release and at
     most one habit release (it expires if its cohort never fills), so no two releases of the
     same kind can be subtracted. An overall release needs MIN_N shares (200 at launch).
   - The published band counts get random noise. Overall bands: eps 0.5. The five habits:
     eps 0.075 each, and only once HABIT_MIN (1,000) shares are waiting; the number of habit
     shares: eps 0.1. The overall release size, week and approval label are exact. In the
     worst case (all habits in the same band as the overall score, the attacker knows every
     other vote and nothing about the target's score) the best possible guess of one share's
     10-point range is right about 19% of the time on average, against 10% for a blind guess.
     Side knowledge about the score, or one person sharing from two accounts, does better;
     README.md says exactly what the figure covers.
   - Your rank is the reward: release data goes only to accounts that have shared. The rank
     itself is worked out in your browser.
   - Counting each account once keeps one account's total exposure to up to one overall
     release and one habit release, which is what the guessing figure above measures. Habit
     releases are triggered by the number of shares (with or without habits), so their timing
     can't reveal whether one share had habits; the habit count they publish is noised.

   Public paths (front Worker):   GET  /auth/start, /auth/callback, /stats
                                  POST /auth/redeem, /submit, /account/delete
                                  GET  /rank-data
   Owner only (ADMIN_TOKEN):      GET  /admin/users      POST /admin/approve
   Everything stateful happens inside the one Durable Object, one request at a time, so
   "check the cooldown, count, mark the account, spend the person check" is one atomic step.
   A daily cron cleans up and publishes ready cohorts even when nobody visits. */

import { b64url, randomToken, sha256b64, weekOf, weekStart, dayOf, githubAuthorizeUrl, githubProfile, googleAuthorizeUrl, googleProfile, turnstileOk } from "./auth.js";

export const SCHEMA = "ai-fluency-share/2";
export const DIMS = ["Direction", "Verification", "Context", "Iteration", "Toolcraft"];
export const BANDS = 10;                 // 0-9, 10-19, ... 90-100
export const DEFAULTS = {
  MIN_N: 200,            // shares in a cohort before its overall release
  HABIT_MIN: 1000,       // shares waiting (with or without habit scores) before a habit release
  EPS_OVERALL: 0.5,      // noise budget for the overall bands, per release
  EPS_HABIT: 0.075,      // noise budget per habit, per release
  EPS_HABIT_COUNT: 0.1,  // noise budget for the published number of habit shares
  WINDOW_WEEKS: 12,      // how long an unreleased share can wait for its cohort
  MIN_AGE_DAYS: 180,     // GitHub account age needed to share (Google has no age)
  ENROLLMENT: "invite",  // "invite": the owner approves accounts; "open": auto-approve aged accounts
  DAILY_APPROVALS: 50,   // open mode: most accounts auto-approved per day
  HOURLY_CAP: 300,       // shares per hour, everyone combined
};
export const MAX_BODY = 4000;
const STATE_TTL = 5 * 60 * 1000, TICKET_TTL = 60 * 1000, SESSION_TTL = 60 * 60 * 1000;
const DAY_MS = 86400000;

export function config(env = {}) {
  const c = { ...DEFAULTS };
  for (const k of Object.keys(DEFAULTS)) {
    if (env[k] === undefined || env[k] === "") continue;
    c[k] = typeof DEFAULTS[k] === "number" ? Number(env[k]) : String(env[k]);
  }
  // Refuse to run on bad settings rather than quietly weakening a promise.
  const bad = [];
  for (const k of ["MIN_N", "HABIT_MIN", "WINDOW_WEEKS", "DAILY_APPROVALS", "HOURLY_CAP"]) if (!Number.isInteger(c[k]) || c[k] < 1) bad.push(k);
  if (!Number.isInteger(c.MIN_AGE_DAYS) || c.MIN_AGE_DAYS < 0) bad.push("MIN_AGE_DAYS");
  // Noise can be made stronger (a smaller budget), never weaker than the tested defaults.
  for (const k of ["EPS_OVERALL", "EPS_HABIT", "EPS_HABIT_COUNT"]) if (!(c[k] >= 0.01 && c[k] <= DEFAULTS[k])) bad.push(k);
  if (!["invite", "open"].includes(c.ENROLLMENT)) bad.push("ENROLLMENT");
  if (bad.length) throw new Error("bad settings: " + bad.join(", "));
  return c;
}

// Which kind of approval a cohort's accounts came through. Published with each release.
export function enrollmentLabel(auto, n) {
  return auto === 0 ? "invite" : auto === n ? "open" : "mixed";
}

const isScore = (v) => Number.isInteger(v) && v >= 0 && v <= 100;
const isPlainObject = (v) => !!v && typeof v === "object" && !Array.isArray(v);
const band = (v) => Math.min(BANDS - 1, Math.floor(v / 10));
const zeros = () => Array(BANDS).fill(0);
const chunks = (a, size = 128) => Array.from({ length: Math.ceil(a.length / size) }, (_, i) => a.slice(i * size, (i + 1) * size));
const weekDate = (w) => (Number.isInteger(w) ? weekStart(w).toISOString().slice(0, 10) : null);

// Rebuild the record from allowed fields only. Habit scores are all five or none.
export function clean(r) {
  if (!isPlainObject(r) || r.schema !== SCHEMA) return null;
  if (Object.keys(r).some((k) => !["schema", "score", "dimensions"].includes(k))) return null;
  if (!isScore(r.score) || !isPlainObject(r.dimensions)) return null;
  const keys = Object.keys(r.dimensions);
  if (keys.length !== 0 && keys.length !== DIMS.length) return null;
  const dims = {};
  for (const k of keys) {
    if (!DIMS.includes(k) || !isScore(r.dimensions[k])) return null;
    dims[k] = r.dimensions[k];
  }
  return { score: r.score, dimensions: dims };
}

// Two-sided geometric noise (whole-number Laplace). Fresh for every published count.
// Counts are published signed (they can dip below zero); clamping each one would push
// sparse tails up. The browser clamps the running totals instead (see percentile).
function cryptoRand() {
  const u = new Uint32Array(1);
  crypto.getRandomValues(u);
  return (u[0] + 0.5) / 4294967296;
}
function geometric(alpha, rand) {
  return Math.floor(Math.log(rand()) / Math.log(alpha));
}
export function addNoise(counts, eps, rand = cryptoRand) {
  const alpha = Math.exp(-eps);
  return counts.map((c) => c + geometric(alpha, rand) - geometric(alpha, rand));
}

// Your percentile from a release's noisy bands. below[k] = people under band k, estimated
// from whichever end adds up fewer noisy bands (less noise), using the exact cohort size n
// for the top end. Then each total is kept within [0, n] and never decreases.
// The browser runs the same code (docs/app/app.js).
export function percentile(bands, n, score) {
  const below = [0];
  for (let k = 1; k < BANDS; k++) {
    const est = k <= BANDS / 2
      ? bands.slice(0, k).reduce((a, x) => a + x, 0)
      : n - bands.slice(k).reduce((a, x) => a + x, 0);
    below.push(Math.max(below[k - 1], Math.min(n, Math.max(0, est))));
  }
  below.push(n);
  const b = band(score);
  return Math.max(0, Math.min(100, Math.round(((below[b] + (below[b + 1] - below[b]) / 2) / n) * 100)));
}

// n / auto: shares waiting for an overall release, and how many came from auto-approved accounts.
// hall / hauto: every share waiting for a habit release (with or without habit scores), so the
// habit release decision never depends on whether one share had habits. hn: those with habits.
const emptyWeek = () => ({ n: 0, auto: 0, score: zeros(), hall: 0, hauto: 0, hn: 0, dims: Object.fromEntries(DIMS.map((d) => [d, zeros()])) });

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

/* ---------------------------------------------------------------------------------------
   The Durable Object. Its storage keys:
     user:<uid>        {uid, provider, login, eligibleWeek, joinedWeek, status, via, lastShareWeek}
                       uid: the GitHub id ("123") or "g:" + the Google id; login: the GitHub
                       user name, or the Google email (so the owner can tell who to approve)
     cool:<uid>        a deleted account that had shared or was blocked, so it can't come back
                       and count again or escape the block
     human:<hash>      a used Turnstile token (until the end of the next day), so one check
                       can't be spent twice
     state:<id>        sign-in in progress (5 minutes)       tick:<hash>  one-use ticket (60 s)
     sess:<hash>       session (1 hour, only the hash of the token is kept)
     week:<n>          counters for shares made in week n, until they are released
     release:overall / release:habits   the latest frozen releases
     checked, swept, hour, approvals:<day>     bookkeeping numbers
   Multi-key changes go through commit(), one transaction, so a crash can't half-apply them.
   No key ever holds a score next to an account. ------------------------------------------ */
export class Bench {
  constructor(state, env = {}, now = () => new Date(), rand = cryptoRand) {
    this.storage = state.storage;
    this.cfg = config(env);
    this.now = now;
    this.rand = rand;
  }

  async fetch(req) {
    const url = new URL(req.url);
    const body = req.method === "POST" ? await req.json().catch(() => ({})) : {};
    const route = {
      "/i/auth-start": () => this.authStart(body),
      "/i/auth-state": () => this.authState(body),
      "/i/auth-finish": () => this.authFinish(body),
      "/i/redeem": () => this.redeem(body),
      "/i/submit": () => this.submit(body),
      "/i/share-check": () => this.shareCheck(body),
      "/i/tick": async () => { await this.release(); return [200, { ok: true }]; },
      "/i/rank-data": () => this.rankData(body),
      "/i/stats": () => this.stats(),
      "/i/delete": () => this.deleteAccount(body),
      "/i/admin-users": () => this.adminUsers(),
      "/i/admin-approve": () => this.adminApprove(body),
    }[url.pathname];
    if (!route) return Response.json({ error: "not found" }, { status: 404 });
    const [status, out] = await route();
    return Response.json(out, { status });
  }

  // All-or-nothing write: Cloudflare's storage transaction when there is one.
  // Cloudflare takes at most 128 keys per put or delete call, so big changes go in chunks.
  async commit(writes = {}, dels = []) {
    const s = this.storage;
    const entries = Object.entries(writes);
    const ops = (st) => [
      ...chunks(dels).map((c) => () => st.delete(c)),
      ...chunks(entries).map((c) => () => st.put(Object.fromEntries(c))),
    ];
    if (s.transaction) return s.transaction(async (txn) => { for (const op of ops(txn)) await op(); });
    // No await between the calls, so a Durable Object still commits them together.
    await Promise.all(ops(s).map((op) => op()));
  }

  // Walk every key with a prefix, a page at a time (storage lists are paged).
  async scan(prefix, fn) {
    let startAfter;
    for (;;) {
      const page = await this.storage.list(startAfter ? { prefix, startAfter, limit: 1000 } : { prefix, limit: 1000 });
      for (const [k, v] of page) { await fn(k, v); startAfter = k; }
      if (page.size < 1000) return;
    }
  }

  // ---- Sign-in ------------------------------------------------------------------------
  async authStart({ challenge, origin, provider = "github" }) {
    const id = randomToken(24);
    const pkce = randomToken(32);
    await this.storage.put("state:" + id, { challenge, origin, provider, pkce, exp: this.now().getTime() + STATE_TTL });
    return [200, { state: id, codeChallenge: await sha256b64(pkce) }];
  }

  async authState({ state }) {
    const key = "state:" + String(state || "");
    const s = await this.storage.get(key);
    if (!s) return [400, { error: "unknown or used sign-in" }];
    await this.storage.delete(key);                      // one use only
    if (s.exp < this.now().getTime()) return [400, { error: "sign-in took too long" }];
    return [200, s];
  }

  async authFinish({ profile, challenge }) {
    const now = this.now();
    if (!profile || typeof profile.uid !== "string" || !profile.uid) return [400, { error: "bad profile" }];
    const uid = profile.uid;
    const key = "user:" + uid;
    const writes = {}, dels = [];
    let user = await this.storage.get(key);
    if (!user) {
      // A deleted account that comes back keeps its cooldown and any block.
      const cool = await this.storage.get("cool:" + uid);
      user = { uid, provider: profile.provider, joinedWeek: weekOf(now), lastShareWeek: cool ? cool.lastShareWeek : null,
               status: cool && cool.blocked ? "blocked" : "pending", via: null };
      if (cool) dels.push("cool:" + uid);
    }
    user.login = profile.login;
    if (Number.isFinite(profile.createdAt)) {
      // Store only the first whole week the account is old enough (rounded up, never early),
      // not its creation date.
      const exact = profile.createdAt + this.cfg.MIN_AGE_DAYS * DAY_MS;
      let ew = weekOf(new Date(exact));
      if (weekStart(ew).getTime() < exact) ew += 1;
      user.eligibleWeek = ew;
    } else {
      user.eligibleWeek = user.joinedWeek;   // no age to check (Google): approval is the guard
    }
    // Open mode auto-approves only accounts whose age was checked (GitHub).
    if (user.status === "pending" && this.cfg.ENROLLMENT === "open" && user.provider === "github" && this.oldEnough(user)) {
      const dkey = "approvals:" + dayOf(now);
      const done = (await this.storage.get(dkey)) || 0;
      if (done < this.cfg.DAILY_APPROVALS) { user.status = "approved"; user.via = "auto"; writes[dkey] = done + 1; }
    }
    writes[key] = user;
    const ticket = randomToken(32);
    writes["tick:" + (await sha256b64(ticket))] = { uid, challenge, exp: now.getTime() + TICKET_TTL };
    await this.commit(writes, dels);
    return [200, { ticket }];
  }

  async redeem({ ticket, verifier }) {
    if (typeof ticket !== "string" || typeof verifier !== "string") return [400, { error: "bad request" }];
    const key = "tick:" + (await sha256b64(ticket));
    const t = await this.storage.get(key);
    if (!t) return [401, { error: "unknown or used ticket" }];
    await this.storage.delete(key);                      // one use only
    if (t.exp < this.now().getTime()) return [401, { error: "ticket expired" }];
    if ((await sha256b64(verifier)) !== t.challenge) return [401, { error: "ticket belongs to another browser" }];
    const token = randomToken(32);
    await this.storage.put("sess:" + (await sha256b64(token)), { uid: t.uid, exp: this.now().getTime() + SESSION_TTL });
    return [200, { token, account: await this.accountView(t.uid) }];
  }

  async session(tokenHash) {
    const s = tokenHash && (await this.storage.get("sess:" + tokenHash));
    if (!s) return null;
    if (s.exp < this.now().getTime()) { await this.storage.delete("sess:" + tokenHash); return null; }
    return (await this.storage.get("user:" + s.uid)) || null;
  }

  oldEnough(user) {
    return Number.isInteger(user.eligibleWeek) && weekOf(this.now()) >= user.eligibleWeek;
  }

  // Each account counts once, ever. After that its rank stays unlocked.
  hasShared(user) {
    return user.lastShareWeek !== null && user.lastShareWeek !== undefined;
  }

  async accountView(uid) {
    const u = await this.storage.get("user:" + uid);
    if (!u) return null;
    const status = u.status === "approved" && !this.oldEnough(u) ? "too_new" : u.status;
    return {
      login: u.login, provider: u.provider, status,
      shared: this.hasShared(u),
      sharedWeek: this.hasShared(u) ? weekDate(u.lastShareWeek) : null,
      oldEnoughFrom: status === "too_new" ? weekDate(u.eligibleWeek) : null,
    };
  }

  // ---- Sharing ------------------------------------------------------------------------
  // Before the person check: may this session share at all? If it already shared (say, a
  // retry after a lost reply), the answer is the receipt, with no new Turnstile needed.
  async shareCheck({ tokenHash }) {
    const user = await this.session(tokenHash);
    if (!user) return [401, { error: "sign in again" }];
    if (user.status !== "approved") return [403, { error: "account not approved yet", status: user.status }];
    if (!this.oldEnough(user)) return [403, { error: "account too new", status: "too_new" }];
    if (this.hasShared(user)) return [200, { ok: true, already: true, account: await this.accountView(user.uid) }];
    return [200, { ok: true, already: false }];
  }

  async submit({ tokenHash, record, humanHash }) {
    const [st, pre] = await this.shareCheck({ tokenHash });
    if (st !== 200 || pre.already) return [st, pre];
    const user = await this.session(tokenHash);
    const rec = clean(record);
    if (!rec) return [400, { error: "invalid record" }];
    if (typeof humanHash !== "string" || !humanHash) return [403, { error: "couldn't confirm you're a person" }];
    if (await this.storage.get("human:" + humanHash)) return [403, { error: "that person check was already used" }];
    await this.release();                                // close last week first, so this share joins a later release
    if (!(await this.underHourlyCap())) return [429, { error: "busy, try again later" }];
    const wk = weekOf(this.now());
    const w = (await this.storage.get("week:" + wk)) || emptyWeek();
    const auto = user.via === "auto" ? 1 : 0;
    w.n += 1; w.auto += auto;
    w.score[band(rec.score)] += 1;
    w.hall += 1; w.hauto += auto;
    if (Object.keys(rec.dimensions).length) {
      w.hn += 1;
      for (const d of DIMS) w.dims[d][band(rec.dimensions[d])] += 1;
    }
    user.lastShareWeek = wk;
    // One transaction: the share counts, the account is marked and the person check is spent,
    // or none of them happen.
    await this.commit({ ["week:" + wk]: w, ["user:" + user.uid]: user,
      // Kept until the end of the next day: long enough to outlive the check, and only a day,
      // not a time, so it doesn't record when the share happened.
      ["human:" + humanHash]: { exp: (dayOf(this.now()) + 2) * DAY_MS } });
    return [200, { ok: true, account: await this.accountView(user.uid) }];
  }

  async underHourlyCap() {
    const hour = Math.floor(this.now().getTime() / 3600000);
    const cur = (await this.storage.get("hour")) || { h: hour, c: 0 };
    if (cur.h !== hour) { cur.h = hour; cur.c = 0; }
    if (cur.c >= this.cfg.HOURLY_CAP) return false;
    cur.c += 1;
    await this.storage.put("hour", cur);
    return true;
  }

  /* Once a week: pool the unreleased shares of the last WINDOW_WEEKS closed weeks. If the
     pool reaches MIN_N, publish it (with noise) and zero those counters, so every share is in
     exactly one overall release. Habits pool separately and publish once HABIT_MIN shares
     (with or without habits) are waiting. Counters older than the window are dropped unreleased. */
  async release() {
    await this.sweep();                                  // daily, on its own marker
    const cur = weekOf(this.now());
    if ((await this.storage.get("checked")) === cur) return;
    const { MIN_N, HABIT_MIN, EPS_OVERALL, EPS_HABIT, EPS_HABIT_COUNT, WINDOW_WEEKS } = this.cfg;
    const weeks = [];
    await this.scan("week:", (k, v) => { weeks.push([k, v]); });
    const pool = emptyWeek();
    const inPool = [], dels = [];
    for (const [key, w] of weeks) {
      const n = Number(key.slice(5));
      if (n >= cur) continue;                            // this week is still open
      if (n < cur - WINDOW_WEEKS) { dels.push(key); continue; }
      inPool.push([key, w]);
      pool.n += w.n; pool.auto += w.auto; pool.hall += w.hall; pool.hauto += w.hauto; pool.hn += w.hn;
      w.score.forEach((c, i) => { pool.score[i] += c; });
      for (const d of DIMS) w.dims[d].forEach((c, i) => { pool.dims[d][i] += c; });
    }
    const label = weekStart(cur).toISOString().slice(0, 10);
    const writes = { checked: cur };
    if (pool.n >= MIN_N) {
      writes["release:overall"] = { week: label, n: pool.n, enrollment: enrollmentLabel(pool.auto, pool.n), bands: addNoise(pool.score, EPS_OVERALL, this.rand) };
      for (const [, w] of inPool) { w.n = 0; w.auto = 0; w.score = zeros(); }
    }
    // Triggered by all shares in the pool, so it can't reveal whether one share had habits.
    // The number with habits is published with its own noise.
    if (pool.hall >= HABIT_MIN) {
      // Publish only if the noisy count of habit shares is big enough to rank against;
      // otherwise the cohort is still used up, so no second noisy look at it ever happens.
      const hn = addNoise([pool.hn], EPS_HABIT_COUNT, this.rand)[0];
      if (hn >= MIN_N) writes["release:habits"] = { week: label, n: hn, enrollment: enrollmentLabel(pool.hauto, pool.hall),
        dims: Object.fromEntries(DIMS.map((d) => [d, addNoise(pool.dims[d], EPS_HABIT, this.rand)])) };
      for (const [, w] of inPool) { w.hall = 0; w.hauto = 0; w.hn = 0; for (const d of DIMS) w.dims[d] = zeros(); }
    }
    for (const [key, w] of inPool) {
      if (w.n === 0 && w.hall === 0) dels.push(key);
      else writes[key] = w;
    }
    // Counter changes, the new releases and the "checked" mark land together or not at all.
    await this.commit(writes, dels);
  }

  // Once a day, on its own marker: delete expired sign-ins, tickets, sessions and spent
  // person checks, in pages. If it fails, the next request tries again.
  async sweep() {
    const day = dayOf(this.now());
    if ((await this.storage.get("swept")) === day) return;
    const t = this.now().getTime();
    const dels = [];
    for (const prefix of ["state:", "tick:", "sess:", "human:"]) {
      await this.scan(prefix, (key, v) => { if (v.exp < t) dels.push(key); });
    }
    for (const c of chunks(dels)) await this.storage.delete(c);   // 128 keys per call
    await this.storage.put("swept", day);
  }

  nextCheck() {
    return weekStart(weekOf(this.now()) + 1).toISOString().slice(0, 10);
  }

  async rankData({ tokenHash }) {
    const user = await this.session(tokenHash);
    if (!user) return [401, { error: "sign in again" }];
    if (user.status === "blocked") return [403, { error: "this account can't see rankings" }];
    if (!this.hasShared(user)) return [403, { error: "share to see your rank" }];
    await this.release();
    return [200, {
      overall: (await this.storage.get("release:overall")) || null,
      habits: (await this.storage.get("release:habits")) || null,
      min_n: this.cfg.MIN_N, habit_min: this.cfg.HABIT_MIN, next_check: this.nextCheck(),
    }];
  }

  // Public: when the next check is, and how big the last release was. No live counts.
  async stats() {
    await this.release();
    const rel = await this.storage.get("release:overall");
    return [200, { last_release: rel ? { week: rel.week, n: rel.n } : null, min_n: this.cfg.MIN_N, next_check: this.nextCheck() }];
  }

  async deleteAccount({ tokenHash }) {
    const user = await this.session(tokenHash);
    if (!user) return [401, { error: "sign in again" }];
    const id = user.uid;
    const dels = ["user:" + id];
    // Sign out everywhere: every session and unused ticket of this account.
    for (const prefix of ["sess:", "tick:"]) {
      await this.scan(prefix, (key, v) => { if (v.uid === id) dels.push(key); });
    }
    // Keep just enough to stop a delete-and-rejoin from counting twice or escaping a block:
    // the account number, the week it shared, and whether it was blocked.
    const writes = {};
    if (this.hasShared(user) || user.status === "blocked") {
      writes["cool:" + id] = { lastShareWeek: this.hasShared(user) ? user.lastShareWeek : null, blocked: user.status === "blocked" };
    }
    await this.commit(writes, dels);
    return [200, { ok: true }];
  }

  // ---- Owner ----------------------------------------------------------------------------
  async adminUsers() {
    const users = [];
    await this.scan("user:", (k, u) => {
      users.push({ id: u.uid, provider: u.provider, login: u.login, status: u.status, approved_by: u.via || null,
                   joined_week: weekStart(u.joinedWeek).toISOString().slice(0, 10),
                   old_enough_from: weekDate(u.eligibleWeek), shared: this.hasShared(u) });
    });
    return [200, { users }];
  }

  // `id` as /admin/users lists it: a GitHub id ("123") or a Google one ("g:...").
  async adminApprove({ id, status = "approved" }) {
    if (!["approved", "pending", "blocked"].includes(status)) return [400, { error: "bad status" }];
    if ((typeof id !== "string" && !Number.isInteger(id)) || String(id).length > 80) return [400, { error: "bad id" }];
    const key = "user:" + String(id);
    const u = await this.storage.get(key);
    if (!u) return [404, { error: "no such user" }];
    u.status = status;
    if (status === "approved") u.via = "owner";
    await this.storage.put(key, u);
    return [200, { ok: true }];
  }
}

/* ---------------------------------------------------------------------------------------
   The front Worker: checks that need no storage, the calls out to GitHub, Google and Turnstile
   (kept outside the Durable Object so its one-at-a-time step is never paused mid-way),
   and the sign-in popup page. --------------------------------------------------------- */
function allowedOrigins(env) {
  return String(env.ALLOWED_ORIGINS || "").split(",").map((s) => s.trim()).filter(Boolean);
}
function cors(origin) {
  return origin ? { "Access-Control-Allow-Origin": origin, "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type, Authorization", "Vary": "Origin" } : {};
}
function reply(body, status, origin) {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json", "Cache-Control": "no-store", ...cors(origin) } });
}
async function sameText(a, b) {
  const [x, y] = await Promise.all([sha256b64(String(a)), sha256b64(String(b))]);
  return x === y;   // compare fixed-length hashes, not the secrets themselves
}
function bearer(req) {
  const m = /^Bearer ([A-Za-z0-9_-]{20,100})$/.exec(req.headers.get("Authorization") || "");
  return m ? m[1] : null;
}

// The popup's last page: hands the one-use ticket to the site's tab, then closes.
function popupPage(origin, payload) {
  const nonce = randomToken(16);
  const html = `<!doctype html><meta charset="utf-8"><title>Signing in</title><p>Signing you in…</p>
<script nonce="${nonce}">if (window.opener) window.opener.postMessage(${JSON.stringify({ type: "aif-signin", ...payload })}, ${JSON.stringify(origin)}); window.close();</script>`;
  return new Response(html, { headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store",
    "Content-Security-Policy": `default-src 'none'; script-src 'nonce-${nonce}'; base-uri 'none'; frame-ancestors 'none'`,
    "Referrer-Policy": "no-referrer" } });
}

export default {
  async fetch(req, env) {
    const http = env.HTTP || fetch;                       // tests swap in fake GitHub/Google/Turnstile
    const url = new URL(req.url);
    const allowed = allowedOrigins(env);
    const origin = req.headers.get("Origin");
    const okOrigin = origin && allowed.includes(origin) ? origin : null;
    if (req.method === "OPTIONS") return new Response(null, { status: 204, headers: cors(okOrigin) });
    try { config(env); } catch (e) { return reply({ error: "service not set up" }, 503, okOrigin); }
    const stub = env.BENCH.get(env.BENCH.idFromName("global"));
    const call = async (path, body) => {
      const res = await stub.fetch(new Request("https://bench" + path, { method: "POST", body: JSON.stringify(body || {}) }));
      return [res.status, await res.json()];
    };
    const redirectUri = (env.PUBLIC_URL || url.origin) + "/auth/callback";

    if (req.method === "GET" && url.pathname === "/auth/start") {
      const challenge = url.searchParams.get("challenge") || "";
      const pageOrigin = url.searchParams.get("origin") || "";
      const provider = url.searchParams.get("provider") || "github";
      if (!allowed.includes(pageOrigin) || !/^[A-Za-z0-9_-]{43}$/.test(challenge)) return reply({ error: "bad sign-in request" }, 400);
      if (!["github", "google"].includes(provider)) return reply({ error: "bad sign-in request" }, 400);
      if (!(provider === "google" ? env.GOOGLE_CLIENT_ID : env.GITHUB_CLIENT_ID)) return reply({ error: "this sign-in isn't set up" }, 503);
      const [, s] = await call("/i/auth-start", { challenge, origin: pageOrigin, provider });
      const args = { redirectUri, state: s.state, codeChallenge: s.codeChallenge };
      return Response.redirect(provider === "google"
        ? googleAuthorizeUrl({ ...args, clientId: env.GOOGLE_CLIENT_ID })
        : githubAuthorizeUrl({ ...args, clientId: env.GITHUB_CLIENT_ID, base: env.GITHUB_BASE || undefined }), 302);
    }
    if (req.method === "GET" && url.pathname === "/auth/callback") {
      const [st, s] = await call("/i/auth-state", { state: url.searchParams.get("state") });
      if (st !== 200) return new Response("This sign-in link has expired. Close this window and try again.", { status: 400 });
      const code = url.searchParams.get("code");
      const google = s.provider === "google";
      const profile = code && (google
        ? await googleProfile({ http, clientId: env.GOOGLE_CLIENT_ID, clientSecret: env.GOOGLE_CLIENT_SECRET,
            code, redirectUri, codeVerifier: s.pkce, now: Date.now() })
        : await githubProfile({ http, clientId: env.GITHUB_CLIENT_ID, clientSecret: env.GITHUB_CLIENT_SECRET,
            code, redirectUri, codeVerifier: s.pkce,
            base: env.GITHUB_BASE || undefined, apiBase: env.GITHUB_API_BASE || undefined }));
      if (!profile) return popupPage(s.origin, { error: (google ? "Google" : "GitHub") + " sign-in failed" });
      const [, f] = await call("/i/auth-finish", { profile, challenge: s.challenge });
      return popupPage(s.origin, { ticket: f.ticket });
    }
    if (url.pathname === "/stats" && req.method === "GET") {
      const [st, out] = await call("/i/stats");
      return reply(out, st, okOrigin || "*");
    }
    if (url.pathname.startsWith("/admin/")) {
      const tok = (req.headers.get("Authorization") || "").replace(/^Bearer /, "");
      if (!env.ADMIN_TOKEN || !(await sameText(tok, env.ADMIN_TOKEN))) return reply({ error: "not allowed" }, 403);
      if (req.method === "GET" && url.pathname === "/admin/users") { const [st, out] = await call("/i/admin-users"); return reply(out, st); }
      if (req.method === "POST" && url.pathname === "/admin/approve") {
        const body = await readCapped(req, MAX_BODY);
        let j = {}; try { j = JSON.parse(body || "{}"); } catch (e) { /* bad json */ }
        const [st, out] = await call("/i/admin-approve", j); return reply(out, st);
      }
      return reply({ error: "not found" }, 404);
    }

    // Everything below is called by the site's own pages only.
    if (!okOrigin) return reply({ error: "origin not allowed" }, 403);
    if (req.method === "POST") {
      if (!/^application\/json\b/i.test(req.headers.get("Content-Type") || "")) return reply({ error: "send JSON" }, 415, okOrigin);
      if (env.LIMITER) {
        const { success } = await env.LIMITER.limit({ key: req.headers.get("CF-Connecting-IP") || "unknown" });
        if (!success) return reply({ error: "too many requests" }, 429, okOrigin);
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
      const [st, out] = await call("/i/redeem", { ticket: j.ticket, verifier: j.verifier });
      return reply(out, st, okOrigin);
    }
    const token = bearer(req);
    const tokenHash = token ? await sha256b64(token) : null;
    if (req.method === "POST" && url.pathname === "/submit") {
      const j = await readJson();
      if (j.tooLarge) return reply({ error: "too large" }, 413, okOrigin);
      if (!tokenHash) return reply({ error: "sign in first" }, 401, okOrigin);
      if (!env.TURNSTILE_SECRET) return reply({ error: "service not set up" }, 503, okOrigin);   // never share unchecked
      // Already shared (a retry after a lost reply)? Answer with the receipt, no new check.
      const [pst, pre] = await call("/i/share-check", { tokenHash });
      if (pst !== 200 || pre.already) return reply(pre, pst, okOrigin);
      const human = await turnstileOk({ http, secret: env.TURNSTILE_SECRET, token: j.turnstile,
        hostname: env.TURNSTILE_HOSTNAME, action: env.TURNSTILE_ACTION ?? "share" });
      if (!human) return reply({ error: "couldn't confirm you're a person" }, 403, okOrigin);
      // The service also spends this check's hash, in the same step as the vote.
      const [st, out] = await call("/i/submit", { tokenHash, record: j.record, humanHash: await sha256b64(j.turnstile) });
      return reply(out, st, okOrigin);
    }
    if (req.method === "GET" && url.pathname === "/rank-data") {
      if (!tokenHash) return reply({ error: "sign in first" }, 401, okOrigin);
      const [st, out] = await call("/i/rank-data", { tokenHash });
      return reply(out, st, okOrigin);
    }
    if (req.method === "POST" && url.pathname === "/account/delete") {
      if (!tokenHash) return reply({ error: "sign in first" }, 401, okOrigin);
      const [st, out] = await call("/i/delete", { tokenHash });
      return reply(out, st, okOrigin);
    }
    return reply({ error: "not found" }, 404, okOrigin);
  },

  // Daily cron (wrangler.toml): clean up, and publish a ready cohort on the first day of a
  // week, even if nobody visits.
  async scheduled(event, env, ctx) {
    const stub = env.BENCH.get(env.BENCH.idFromName("global"));
    const job = stub.fetch(new Request("https://bench/i/tick", { method: "POST", body: "{}" }));
    if (ctx && ctx.waitUntil) ctx.waitUntil(job); else await job;
  },
};

export { b64url };
