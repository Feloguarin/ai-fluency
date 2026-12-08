/* AI Fluency compare service: a Cloudflare Worker with one KV namespace (BENCH).
   POST /submit  takes one anonymous share record, validates it field by field, stores it,
                 and returns the public score lists so the page can compute a percentile.
   GET  /stats   returns the same public lists.
   It never reads or stores IP addresses, headers, cookies or anything outside the record. */

const DIMS = ["Direction", "Verification", "Context", "Iteration", "Toolcraft"];
const TOOLS = ["claude-code", "claude-desktop", "codex", "cursor", "antigravity", "fx"];
const RANGE = /^\d{1,5}(-\d{1,5}|\+)$/;
const BANDS = ["Operator", "Developing", "Proficient", "Advanced", "Expert"];
const ARCHETYPES = ["Autonomous Agent", "Architect", "Debugger", "Collaborator", "Sprinter"];

const cors = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
  "Access-Control-Allow-Headers": "Content-Type",
};
const json = (body, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json", ...cors } });

const score = (v) => Number.isInteger(v) && v >= 0 && v <= 100;

// Rebuilds the record from allowed fields only, so nothing extra can ever be stored.
export function clean(r) {
  if (!r || r.schema !== "ai-fluency-share/1") return null;
  if (!score(r.score) || !BANDS.includes(r.band)) return null;
  if (typeof r.archetype !== "string" || !ARCHETYPES.includes(r.archetype)) return null;
  const dims = {};
  for (const [k, v] of Object.entries(r.dimensions || {})) {
    if (!DIMS.includes(k) || !score(v)) return null;
    dims[k] = v;
  }
  if (!Array.isArray(r.tools) || !r.tools.length || !r.tools.every((t) => TOOLS.includes(t))) return null;
  for (const k of ["prompts_range", "active_hours_range", "projects_range"]) {
    if (typeof r[k] !== "string" || !RANGE.test(r[k])) return null;
  }
  return {
    schema: r.schema, score: r.score, band: r.band, archetype: r.archetype, dimensions: dims,
    tools: [...new Set(r.tools)].sort(), prompts_range: r.prompts_range,
    active_hours_range: r.active_hours_range, projects_range: r.projects_range,
    engine_version: String(r.engine_version || "").slice(0, 20),
  };
}

async function stats(env) {
  return (await env.BENCH.get("stats", "json")) || { n: 0, scores: [], dimensions: {} };
}

export default {
  async fetch(req, env) {
    const url = new URL(req.url);
    if (req.method === "OPTIONS") return new Response(null, { headers: cors });
    if (req.method === "GET" && url.pathname === "/stats") return json(await stats(env));
    if (req.method === "POST" && url.pathname === "/submit") {
      const text = await req.text();
      if (text.length > 4000) return json({ error: "too large" }, 413);
      let rec;
      try { rec = clean(JSON.parse(text)); } catch (e) { rec = null; }
      if (!rec) return json({ error: "invalid record" }, 400);
      // Random key: no link to the person, the request or the time it arrived.
      await env.BENCH.put("rec:" + crypto.randomUUID(), JSON.stringify(rec));
      const s = await stats(env);
      s.n += 1;
      s.scores.push(rec.score);
      for (const [k, v] of Object.entries(rec.dimensions)) (s.dimensions[k] = s.dimensions[k] || []).push(v);
      // Sorted lists only: the order people arrived in is not kept.
      s.scores.sort((a, b) => a - b);
      for (const k in s.dimensions) s.dimensions[k].sort((a, b) => a - b);
      await env.BENCH.put("stats", JSON.stringify(s));
      return json(s);
    }
    return json({ error: "not found" }, 404);
  },
};
