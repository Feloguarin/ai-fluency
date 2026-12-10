// node compare-service/test_worker.mjs : the service keeps counts only, publishes frozen
// releases only after MIN_N new submissions, never publishes a bin under K, and refuses
// anything that isn't a small JSON record from the site.
import assert from "node:assert";
import worker, { Bench, clean, mergeBins, isoWeek, nextRelease, readCapped, addNoise, MIN_N, K, SCHEMA, MAX_BODY, HOURLY_CAP } from "./worker.js";

const good = { schema: SCHEMA, score: 61, dimensions: { Direction: 70, Verification: 55, Context: 60, Iteration: 58, Toolcraft: 49 } };

// ---- Validation: only the allowed fields, only valid values -------------------------------
assert.deepStrictEqual(clean(good), { score: 61, dimensions: good.dimensions });
assert.deepStrictEqual(clean({ ...good, dimensions: {} }), { score: 61, dimensions: {} });   // score only is fine
assert.strictEqual(clean({ ...good, email: "x@y.z" }), null);           // extra field rejected outright
assert.strictEqual(clean({ ...good, tools: ["codex"] }), null);         // v1 fields no longer accepted
assert.strictEqual(clean({ ...good, score: 101 }), null);
assert.strictEqual(clean({ ...good, score: 60.5 }), null);
assert.strictEqual(clean({ ...good, dimensions: { Secret: 3 } }), null);
assert.strictEqual(clean({ ...good, dimensions: [] }), null);           // arrays are not objects here
assert.strictEqual(clean({ ...good, dimensions: { Direction: 70 } }), null);   // partial sets would hint at tools
assert.strictEqual(clean([good]), null);
assert.strictEqual(clean({ ...good, schema: "ai-fluency-share/1" }), null);

// ---- Bin merging: every published bin has at least K --------------------------------------
const merged = mergeBins([30, 3, 2, 40, 0, 0, 1, 25, 0, 9], K);
assert.ok(merged.every((b) => b.count >= K), JSON.stringify(merged));
assert.strictEqual(merged.reduce((a, b) => a + b.count, 0), 110);
assert.strictEqual(merged[0].lo, 0); assert.strictEqual(merged[merged.length - 1].hi, 100);
assert.deepStrictEqual(mergeBins([5, 0, 0, 0, 0, 0, 0, 0, 0, 0], K), [{ lo: 0, hi: 100, count: 5 }]);
assert.strictEqual(isoWeek(new Date("2026-12-10T12:00:00Z")), "2026-W50");

// ---- Noise: whole numbers, never negative, centred on the true count ----------------------
const noisy = addNoise(Array(10).fill(30));
assert.ok(noisy.every((c) => Number.isInteger(c) && c >= 0));
let drift = 0;
for (let i = 0; i < 2000; i++) drift += addNoise([1000])[0] - 1000;
assert.ok(Math.abs(drift / 2000) < 0.5, "noise averages out to about zero");
let changed = 0;
for (let i = 0; i < 200; i++) if (addNoise([1000])[0] !== 1000) changed++;
assert.ok(changed > 100, "most releases are noised");
const none = (c) => c.slice();   // the tests below check the release rules without noise

// ---- Release rule, directly --------------------------------------------------------------
const zeros = () => Array(10).fill(0);
const countsOf = (n, dimN = n) => ({ n, score: [n, ...zeros().slice(1)],
  dimensions: Object.fromEntries(Object.keys(good.dimensions).map((d) => [d, [dimN, ...zeros().slice(1)]])) });
let out = nextRelease(countsOf(MIN_N - 1), null, null, "w1", none);
assert.strictEqual(out.release.ready, false);
assert.strictEqual(out.release.n, 40);                      // rough count only, rounded down to 10
out = nextRelease(countsOf(MIN_N), null, null, "w2", none);
assert.strictEqual(out.release.ready, true);
assert.deepStrictEqual(out.seen, { n: MIN_N, dims: Object.fromEntries(Object.keys(good.dimensions).map((d) => [d, MIN_N])) });
const first = out.release;
// One more submission a week later: nothing new is published, so no before/after difference.
out = nextRelease(countsOf(MIN_N + 1), first, out.seen, "w3", none);
assert.strictEqual(out.release, first);
// 50 new submissions, but only 10 of them carry habit scores: the score updates, the habits don't.
out = nextRelease(countsOf(2 * MIN_N, MIN_N + 10), first, { n: MIN_N, dims: out.seen.dims }, "w4", none);
assert.strictEqual(out.release.week, "w4");
assert.strictEqual(out.release.n, 2 * MIN_N);
assert.deepStrictEqual(out.release.dimensions.Direction, first.dimensions.Direction);
assert.strictEqual(out.seen.dims.Direction, MIN_N);

// ---- Body cap ----------------------------------------------------------------------------
assert.strictEqual(await readCapped(new Request("https://x", { method: "POST", body: "x".repeat(MAX_BODY + 1) }), MAX_BODY), null);
assert.strictEqual(await readCapped(new Request("https://x", { method: "POST", body: "{}" }), MAX_BODY), "{}");

// ---- Durable Object with in-memory storage, a fake clock, and a stub binding --------------
const mem = new Map();
const state = { storage: { get: async (k) => structuredClone(mem.get(k)), put: async (k, v) => { mem.set(k, structuredClone(v)); } } };
let now = new Date("2026-12-07T09:00:00Z");   // week 50
const bench = new Bench(state, {}, () => now, none);
const SITE = "https://feloguarin.github.io";
const env = { ALLOWED_ORIGINS: SITE, BENCH: { idFromName: () => "id", get: () => ({ fetch: (r) => bench.fetch(r) }) } };
const post = (body, headers = {}) => worker.fetch(new Request("https://x/submit", {
  method: "POST", body, headers: { "Content-Type": "application/json", Origin: SITE, ...headers } }), env);
const submit = (rec) => post(JSON.stringify(rec));
const stats = async () => (await worker.fetch(new Request("https://x/stats"), env)).json();

// Front-door checks.
assert.strictEqual((await post(JSON.stringify(good), { Origin: "https://evil.example" })).status, 403);
assert.strictEqual((await post(JSON.stringify(good), { "Content-Type": "text/plain" })).status, 415);
assert.strictEqual((await post(JSON.stringify({ ...good, pad: "x".repeat(MAX_BODY) }))).status, 413);
assert.strictEqual((await submit({})).status, 400);
assert.strictEqual((await submit({ ...good, dimensions: [] })).status, 400);
const pre = await worker.fetch(new Request("https://x/submit", { method: "OPTIONS", headers: { Origin: SITE } }), env);
assert.strictEqual(pre.headers.get("Access-Control-Allow-Origin"), SITE);
assert.ok(!mem.has("counts"), "refused requests are never counted");

// A rate limiter, when bound, is asked before anything is counted.
let limited = 0;
const envLimited = { ...env, LIMITER: { limit: async () => { limited++; return { success: false }; } } };
const r429 = await worker.fetch(new Request("https://x/submit", { method: "POST", body: JSON.stringify(good),
  headers: { "Content-Type": "application/json", Origin: SITE } }), envLimited);
assert.strictEqual(r429.status, 429); assert.strictEqual(limited, 1);

for (let i = 0; i < 60; i++) {
  const res = await submit({ ...good, score: (i * 7) % 101 });
  assert.strictEqual(res.status, 200);
  assert.strictEqual(res.headers.get("Access-Control-Allow-Origin"), SITE);
}
// Only counters are stored: no key holds a record.
assert.deepStrictEqual([...mem.keys()].sort(), ["checked", "counts", "hour", "release"]);
assert.strictEqual(mem.get("counts").n, 60);
assert.ok(!JSON.stringify([...mem.values()]).includes("Direction\":70"), "no raw record stored");

// Same week: the release is still the frozen, empty one (no live numbers).
let rel = await stats();
assert.strictEqual(rel.week, "2026-W50");
assert.strictEqual(rel.ready, false);
assert.strictEqual(rel.n, 0);

// Next week: the release freezes the 60 submissions, every bin >= K, no raw scores.
now = new Date("2026-12-14T09:00:00Z");
rel = await stats();
assert.strictEqual(rel.week, "2026-W51");
assert.strictEqual(rel.ready, true);
assert.strictEqual(rel.n, 60);
assert.ok(rel.score.every((b) => b.count >= K));
assert.strictEqual(rel.score.reduce((a, b) => a + b.count, 0), 60);
assert.strictEqual(Object.keys(rel.dimensions).length, 5);
for (const d of Object.values(rel.dimensions)) assert.ok(d.every((b) => b.count >= K));
assert.ok(!("scores" in rel));
assert.ok(!("seen" in rel));

// One submission this week, then a new week: still the same release, because fewer than
// MIN_N new people arrived. Comparing releases can't reveal that one person.
await submit({ ...good, score: 99 });
assert.deepStrictEqual(await stats(), rel);
now = new Date("2026-12-21T09:00:00Z");
assert.deepStrictEqual(await stats(), rel);

// The hourly cap refuses floods without storing anything about the sender.
mem.set("hour", { h: Math.floor(now.getTime() / 3600000), c: HOURLY_CAP });
assert.strictEqual((await submit(good)).status, 429);
assert.strictEqual(mem.get("counts").n, 61);
console.log("compare-service: all checks passed");
