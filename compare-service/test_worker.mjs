// node compare-service/test_worker.mjs : checks the service only ever stores allowed fields.
import assert from "node:assert";
import worker, { clean } from "./worker.js";

const good = {
  schema: "ai-fluency-share/1", score: 61, band: "Proficient", archetype: "Architect",
  dimensions: { Direction: 70, Verification: 55, Context: 60, Iteration: 58, Toolcraft: 49 },
  tools: ["codex", "claude-code"], prompts_range: "200-499", active_hours_range: "20-49",
  projects_range: "5-9", engine_version: "main",
};
assert.deepStrictEqual(clean({ ...good, email: "x@y.z", prompt: "secret" }).email, undefined);
assert.strictEqual(clean({ ...good, score: 101 }), null);
assert.strictEqual(clean({ ...good, archetype: "my name" }), null);
assert.strictEqual(clean({ ...good, prompts_range: "/Users/me" }), null);
assert.strictEqual(clean({ ...good, dimensions: { Secret: 3 } }), null);
assert.strictEqual(clean({ ...good, tools: ["evil"] }), null);

const store = new Map();
const env = { BENCH: { get: async (k, t) => (store.has(k) ? JSON.parse(store.get(k)) : null), put: async (k, v) => store.set(k, v) } };
for (let i = 0; i < 3; i++) {
  const res = await worker.fetch(new Request("https://x/submit", { method: "POST", body: JSON.stringify({ ...good, score: 50 + i }) }), env);
  assert.strictEqual(res.status, 200);
}
const s = await (await worker.fetch(new Request("https://x/stats"), env)).json();
assert.strictEqual(s.n, 3);
assert.deepStrictEqual(s.scores, [50, 51, 52]);
for (const [k, v] of store) if (k.startsWith("rec:")) assert.deepStrictEqual(Object.keys(JSON.parse(v)).sort(), Object.keys(good).sort());
const bad = await worker.fetch(new Request("https://x/submit", { method: "POST", body: "{}" }), env);
assert.strictEqual(bad.status, 400);
console.log("compare-service: all checks passed");
