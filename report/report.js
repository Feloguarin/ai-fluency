/* AI Fluency report v2. Draws every screen from window.AIF_DATA (af.report.v2, see
   docs/v2/report-data.md). One plain sentence and one big picture per screen, strengths
   before gaps, never the same kind of chart twice in a row. No network calls. */
(function () {
"use strict";
const D = window.AIF_DATA;
const $ = (id) => document.getElementById(id);
const app = $("app");
if (!D || D.schema !== "af.report.v2") {
  app.innerHTML = '<section class="ch"><h2>No report data yet.</h2><p class="tell">Run the AI Fluency engine to fill this page.</p></section>';
  return;
}
const COMPARE_URL = "https://feloguarin.github.io/ai-fluency/compare/";
const SITE_URL = "https://feloguarin.github.io/ai-fluency/";
const ORDER = ["say_what_you_need", "plan_first", "check_last_change", "exact_fixes", "rules", "saved_steps", "check_handoffs", "check_before_sharing"];
const H = D.habits || {};
const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const pct = (r) => Math.round((r || 0) * 100);
const percent = (r) => r > 0 && r < .01 ? "<1%" : r > .99 && r < 1 ? ">99%" : pct(r) + "%";
const fmt = (n) => Number(n || 0).toLocaleString("en-US");
const tens = (r) => Math.max(0, Math.min(10, Math.round((r || 0) * 10)));
// Rate in words. Under 1 in 10 says "1 in 20", not a rounded-up "1 in 10".
const inTen = (r) => {
  r = r || 0;
  if (r <= 0) return "none";
  if (r >= 0.095) return r < 1 && tens(r) === 10 ? "over 9 in 10" : `${tens(r)} in 10`;
  if (r < 0.01) return "under 1 in 100";
  const n = 1 / r;
  return `1 in ${n < 12.5 ? Math.round(n) : [15, 20, 25, 30, 40, 50, 100].reduce((a, b) => Math.abs(b - n) < Math.abs(a - n) ? b : a)}`;
};
const plural = (n, one, many) => n === 1 ? one : (many || one + "s");
const motion = !matchMedia("(prefers-reduced-motion: reduce)").matches;
if (motion && "IntersectionObserver" in window) document.documentElement.classList.add("anim");
const range = (h) => h && h.lo != null && h.hi != null ? `Likely range ${pct(h.lo)} to ${pct(h.hi)}%` : "";
const goalNote = (h) => h && h.goal != null ? `Level ${h.goal_level} goal ${pct(h.goal)}%` : "";
const joinFine = (...p) => p.filter(Boolean).join(" · ");
const name = (k) => (H[k] && H[k].name) || k;
const enough = (k) => H[k] && H[k].enough && H[k].rate != null;
const moreFor = (h) => h.goal != null && h.rate < h.goal ? Math.max(1, Math.ceil(h.goal * h.n - h.x)) : 0;

/* ---------- words for each habit ---------- */
const T = {
  exact_fixes: {
    good: "You tell the AI exactly what to fix.", grow: "Say exactly what to fix.",
    goodTell: (h) => `<b>${h.x} of ${h.n}</b> times you named the problem and the fix.` + (h.goal != null && h.rate >= h.goal ? ` That's already past the Level ${h.goal_level} mark.` : ""),
    growTell: (h) => `In <b>${h.n - h.x} of ${h.n}</b> corrections the AI had to guess what was wrong. Name the thing and the change you want.`,
    head: (h) => [`Exact fixes`, `How I tell my AI exactly what to fix, ${pct(h.rate)}% of the time.`, `How I tell my AI exactly what to fix, <em>${pct(h.rate)}% of the time.</em>`],
    stat: (h) => [`${pct(h.rate)}%`, "of my fixes say exactly what to change"],
  },
  plan_first: {
    good: "Big changes often start with a plan.", grow: "Plan before big changes.",
    goodTell: (h) => `A plan appeared before editing in <b>${h.x} of ${h.n}</b> large changes. The assistant can create that plan too.`,
    growTell: (h) => `Before <b>${h.n - h.x} of ${h.n}</b> big changes, the AI started editing with no plan. Ask for a short plan first when a change touches many files.`,
    head: (h) => [`Planning`, `I plan before ${tens(h.rate)} in 10 big AI changes. Here's my report.`, `I plan before <em>${tens(h.rate)} in 10</em> big AI changes. Here's my report.`],
    stat: (h) => [`${tens(h.rate)} in 10`, "big changes planned first"],
  },
  check_last_change: {
    good: "Your workflow includes final checks.", grow: "Check the work after the AI's last change.",
    goodTell: (h) => `<b>${h.x} of ${h.n}</b> coding tasks ended with a real check after the last change.`,
    growTell: (h) => `In <b>${h.n - h.x} of ${h.n}</b> coding tasks, the log showed no check after the last edit. Ask for lint and test results on the final version.`,
    head: (h) => [`Checks`, `My logs show a final check on ${pct(h.rate)}% of coding tasks.`, `I check my AI's work after <em>${pct(h.rate)}%</em> of its changes.`],
    stat: (h) => [`${pct(h.rate)}%`, "of tasks checked after the last change"],
  },
  say_what_you_need: {
    good: "You give the AI the whole job up front.", grow: "Give the AI the whole job in your first message.",
    goodTell: (h) => `<b>${h.x} of ${h.n}</b> of your task briefs included a goal, a limit and how to tell it's done.`,
    growTell: (h) => (h.rate > 0 ? `Only <b>${inTen(h.rate)}</b> of your task briefs include all three parts.` : "None of your first messages give the whole job yet.") + (h.goal != null ? ` The Level ${h.goal_level} target is <b>${percent(h.goal)}</b>.` : "") + " Try stating all three parts before work starts.",
    head: (h) => [`Clear asks`, `I give my AI the whole job up front, ${pct(h.rate)}% of the time.`, `I give my AI the whole job up front, <em>${pct(h.rate)}% of the time.</em>`],
    stat: (h) => [`${pct(h.rate)}%`, "of first messages give the whole job"],
  },
  check_before_sharing: {
    good: "Checks often come before sharing.", grow: "Check before you push or publish.",
    goodTell: (h) => `<b>${tens(h.rate)} times in 10</b>, the work was checked before you pushed, published or shipped it.`,
    growTell: (h) => `<b>${h.n - h.x} of ${h.n}</b> times, work went out with no check of the final version. Run the tests right before you push.`,
    head: (h) => [`Shipping`, `I check before I ship, ${tens(h.rate)} times in 10.`, `I check before I ship, <em>${tens(h.rate)} times in 10.</em>`],
    stat: (h) => [`${tens(h.rate)} in 10`, "releases checked first"],
  },
  check_handoffs: {
    good: "Your handoffs include a review.", grow: "Check the work you hand to AI helpers.",
    goodTell: (h) => `<b>${h.x} of ${h.n}</b> jobs you handed to other AI helpers came back checked.`,
    growTell: (h) => `<b>${h.n - h.x} of ${h.n}</b> jobs you handed off were never checked when they came back.`,
    head: (h) => [`Hand-offs`, `I check ${pct(h.rate)}% of the work I hand to AI.`, `I check <em>${pct(h.rate)}%</em> of the work I hand to AI.`],
    stat: (h) => [`${pct(h.rate)}%`, "of hand-offs checked"],
  },
  rules: {
    good: "You turn repeat fixes into rules.", grow: "Turn repeat fixes into saved rules.",
    goodTell: (h) => `<b>${h.x} of ${h.n}</b> things you had to correct more than once became a saved rule.`,
    growTell: (h) => `You corrected the same thing again and again <b>${h.n - h.x} times</b> without saving it as a rule.`,
    head: (h) => [`Rules`, `I turn repeat fixes into rules for my AI.`, `I turn repeat fixes into <em>rules</em> for my AI.`],
    stat: (h) => [`${h.x}`, "repeat fixes saved as rules"],
  },
  saved_steps: {
    good: "You reuse saved steps.", grow: "Save jobs you repeat as steps you can rerun.",
    goodTell: (h) => `<b>${h.x} of ${h.n}</b> jobs you do again and again ran from saved steps.`,
    growTell: (h) => `You typed the same kind of job by hand <b>${h.n - h.x} times</b>. Save it once and run it by name.`,
    head: (h) => [`Saved steps`, `I reuse saved steps for the jobs I repeat.`, `I reuse <em>saved steps</em> for the jobs I repeat.`],
    stat: (h) => [`${h.x}`, "repeat jobs run from saved steps"],
  },
};

/* ---------- pick what to show ---------- */
const nextMissing = ((D.level && D.level.next && D.level.next.missing) || []).filter((m) => enough(m.habit)).sort((a,b)=>a.have-b.have);
const missingKeys = nextMissing.map((m) => m.habit);
const isGood = (k) => { const h = H[k]; return h.goal != null ? h.rate >= h.goal : h.rate >= 0.5; };
const ready = ORDER.filter(enough);
let strengths = ready.filter((k) => isGood(k) && !missingKeys.includes(k)).sort((a, b) => H[b].rate - H[a].rate).slice(0, 2);
if (!strengths.length) strengths = ready.filter((k) => !missingKeys.includes(k) && H[k].rate >= 0.3).sort((a, b) => H[b].rate - H[a].rate).slice(0, 1);
let grows = [];
missingKeys.concat(ready.filter((k) => !isGood(k)).sort((a, b) => H[a].rate - H[b].rate)).forEach((k) => {
  if (!grows.includes(k) && !strengths.includes(k)) grows.push(k);
});
grows = grows.slice(0, 2);

/* ---------- charts ---------- */
const post = [];   // drawing that needs the element on the page (sizes)
const CH = {};
CH.ring = (h, id) => {
  const v = h.rate, r = 120, C = 2 * Math.PI * r;
  let goal = "";
  if (h.goal != null) {
    const ga = (h.goal * 360 - 90) * Math.PI / 180, gx = (a) => 150 + a * Math.cos(ga), gy = (a) => 150 + a * Math.sin(ga);
    goal = `<line x1="${gx(96)}" y1="${gy(96)}" x2="${gx(146)}" y2="${gy(146)}" style="stroke:var(--goal)" stroke-width="5" stroke-linecap="round"/>
 <text x="${gx(160)}" y="${gy(160) + 6}" text-anchor="${h.goal > .5 ? "end" : "start"}" style="fill:var(--goal)" font-family="Inter, system-ui, -apple-system, Segoe UI, sans-serif" font-weight="700" font-size="17">Level ${h.goal_level} · ${pct(h.goal)}%</text>`;
  }
  return `<svg class="ring" id="${id}" viewBox="-70 -10 440 330" role="img" aria-label="${h.x} of ${h.n}: ${pct(v)} percent.">
 <circle cx="150" cy="150" r="${r}" fill="none" style="stroke:var(--empty)" stroke-width="34"/>
 <circle class="arc" transform="rotate(-90 150 150)" cx="150" cy="150" r="${r}" fill="none" style="stroke:var(--you);--c:${C.toFixed(1)};--o:${(C * (1 - v)).toFixed(1)}" stroke-width="34" stroke-linecap="round" stroke-dasharray="${C.toFixed(1)}" stroke-dashoffset="${(C * (1 - v)).toFixed(1)}"/>${goal}
 <text x="150" y="162" text-anchor="middle" style="fill:var(--you)" font-family="Inter Tight, Inter, system-ui, -apple-system, Segoe UI, sans-serif" font-weight="800" font-size="66">${pct(v)}%</text>
 <text x="150" y="192" text-anchor="middle" style="fill:var(--mute)" font-family="Inter, system-ui, -apple-system, Segoe UI, sans-serif" font-size="16">${h.x} of ${h.n}</text></svg>`;
};
CH.fork = (h, id) => {
  const big = (h.detail && h.detail.big) || h.n, planned = (h.detail && h.detail.planned != null) ? h.detail.planned : h.x;
  const T0 = 40, B = 260, Hh = B - T0, x0 = 24, x1 = 170, x2 = 430, x3 = 460, hp = Math.max(8, Math.min(Hh - 14, Hh * planned / Math.max(1, big))), top2 = 18, bot2 = top2 + hp + 40, hb = Hh - hp - 6;
  const band = (ya, yb, yc, yd) => `M${x1},${ya} C${(x1 + x2) / 2},${ya} ${(x1 + x2) / 2},${yc} ${x2},${yc} L${x3},${yc} L${x3},${yd} L${x2},${yd} C${(x1 + x2) / 2},${yd} ${(x1 + x2) / 2},${yb} ${x1},${yb}Z`;
  const ly1 = Math.max(top2 + 34, top2 + hp / 2), ly2 = Math.max(bot2 + hb / 2, ly1 + 70);
  return `<svg class="fork" id="${id}" viewBox="0 0 680 310" role="img" aria-label="${big} big changes. ${planned} were planned first, ${big - planned} jumped straight in.">
 <rect x="${x0}" y="${T0}" width="${x1 - x0}" height="${Hh}" rx="14" style="fill:var(--ink)"/>
 <text x="${(x0 + x1) / 2}" y="${T0 + Hh / 2}" text-anchor="middle" style="fill:var(--bg)" font-family="Inter Tight, Inter, system-ui, -apple-system, Segoe UI, sans-serif" font-weight="800" font-size="48">${big}</text>
 <text x="${(x0 + x1) / 2}" y="${T0 + Hh / 2 + 28}" text-anchor="middle" style="fill:var(--bg)" font-family="Inter, system-ui, -apple-system, Segoe UI, sans-serif" font-weight="600" font-size="16">big changes</text>
 <g class="flow"><path d="${band(T0, T0 + hp, top2, top2 + hp)}" style="fill:var(--you)"/><path d="${band(T0 + hp + 6, B, bot2, bot2 + hb)}" style="fill:var(--empty)"/></g>
 <text x="${x3 + 16}" y="${ly1 - 4}" style="fill:var(--you)" font-family="Inter Tight, Inter, system-ui, -apple-system, Segoe UI, sans-serif" font-weight="800" font-size="46">${planned}</text>
 <text x="${x3 + 16}" y="${ly1 + 22}" style="fill:var(--ink)" font-family="Inter, system-ui, -apple-system, Segoe UI, sans-serif" font-weight="600" font-size="17">planned first</text>
 <text x="${x3 + 16}" y="${ly2 - 2}" style="fill:var(--mute)" font-family="Inter Tight, Inter, system-ui, -apple-system, Segoe UI, sans-serif" font-weight="800" font-size="30">${big - planned}</text>
 <text x="${x3 + 16}" y="${ly2 + 20}" style="fill:var(--mute)" font-family="Inter, system-ui, -apple-system, Segoe UI, sans-serif" font-weight="600" font-size="17">jumped in</text></svg>`;
};
CH.squares = (h) => {
  let n = h.n, f = h.x, g = moreFor(h), unit = "";
  if (n > 100) { const k = n / 100; n = 100; f = Math.round(h.rate * 100); g = h.goal != null && h.rate < h.goal ? Math.round(h.goal * 100) - f : 0; unit = ` · each square is about ${Math.round(k)} tasks`; }
  const cells = Array.from({ length: n }, (_, i) => i < f ? `<i class="f" style="--d:${i}"></i>` : i < f + g ? '<i class="gl"></i>' : "<i></i>").join("");
  const leg = `<span><i class="a"></i>Checked · ${h.x}</span>` + (g ? `<span><i class="g"></i>${moreFor(h)} more to meet this target at the same sample size</span>` : "") + `<span><i class="e"></i>No check recorded</span>`;
  const d = h.detail || {}, kinds = d.kinds || {};
  const counts = `<div class="counts"><h3>What counts as a check</h3><ul><li class="ok">Ran the tests</li><li class="ok">Opened the page or app</li><li class="ok">Ran it and read the output</li><li class="no">Only re-read the code</li></ul></div>`;
  const outcome = d.passed != null ? `${d.passed} passed · ${d.failed || 0} failed · ${d.unknown || 0} unclear` : "";
  // Asking for a check is good, but only a check that really ran counts.
  const asked = h.x && d.prompted != null ? `${d.prompted} of ${h.x} checked tasks showed an earlier request to verify. No request detected in ${h.x-d.prompted}. Standing instructions may be missing.` : "";
  return { html: `<div class="sq" role="img" aria-label="${h.x} of ${h.n} checked">${cells}</div><div class="leg">${leg}</div>${counts}`, fine: joinFine(outcome, asked, unit.replace(/^ · /, "")) };
};
CH.msgs = (h) => {
  const p = (h.detail && h.detail.parts) || null, b = (h.detail && h.detail.briefs) || h.n;
  const share = p ? ` · in your first messages: the goal ${pct(p.goal / b)}%, a limit ${pct(p.limit / b)}%, done when ${pct(p.done / b)}%` : "";
  return { html: `<div class="msgs">
  <figure class="msg"><figcaption><b>What a short ask looks like</b><span>1 of 3 parts</span></figcaption>
   <div class="bubble"><mark class="m1">Fix the login page.</mark></div>
   <ul class="parts"><li class="ok m1">The goal</li><li class="no">A limit</li><li class="no">Done when</li></ul></figure>
  <figure class="msg good"><figcaption><b>What the whole job looks like</b><span>3 of 3 parts</span></figcaption>
   <div class="bubble"><mark class="m1">Fix the login button on phones.</mark> <mark class="m2">Don't change the design.</mark> <mark class="m3">Done when I can log in on my iPhone.</mark></div>
   <ul class="parts"><li class="ok m1">The goal</li><li class="ok m2">A limit</li><li class="ok m3">Done when</li></ul></figure>
 </div>`, fine: "Examples are made up" + share };
};
const BUBBLE = '<svg viewBox="0 0 24 24"><path d="M4 4h16a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2h-8l-5 4v-4H4a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2z"/></svg>';
// Ten bubbles. A rate under 1 in 10 lights part of the first bubble instead of a whole one.
const bubbles = (r, cls) => {
  const on = r >= 0.095 ? tens(r) : 0;
  const part = !on && r > 0;
  return `<div class="bs${cls ? " " + cls : ""}" role="img" aria-label="${inTen(r)}">${Array.from({ length: 10 }, (_, i) => `<span class="${i < on ? "on" : part && i === 0 ? "part" : ""}">${BUBBLE}</span>`).join("")}</div>`;
};
CH.bubbles = (h) => {
  let rows = `<div class="br"><span>You</span>${bubbles(h.rate || 0)}<b>${inTen(h.rate)}</b></div>`;
  if (h.goal != null) rows += `<div class="br"><span>Level ${h.goal_level}</span>${bubbles(h.goal, "goal")}<b>${inTen(h.goal)}</b></div>`;
  return { html: `<div class="bub">${rows}</div>`, fine: "" };
};
CH.bars = (h) => {
  let rows = `<div><div class="bl"><span>You</span><b>${pct(h.rate)}%<small>${h.x} of ${h.n}</small></b></div><div class="bt"><i style="width:${pct(h.rate)}%"></i></div></div>`;
  if (h.goal != null) rows += `<div><div class="bl"><span>Level ${h.goal_level} goal</span><b>${pct(h.goal)}%</b></div><div class="bt"><i class="lo" style="width:${pct(h.goal)}%"></i></div></div>`;
  return { html: `<div class="bars">${rows}</div>`, fine: "" };
};
const CHART_FOR = { exact_fixes: "ring", plan_first: "fork", check_last_change: "squares", say_what_you_need: "msgs", check_before_sharing: "bubbles", check_handoffs: "bars", rules: "bars", saved_steps: "bars" };

/* ---------- screens ---------- */
const sec = (o) => `<section class="ch${o.cls ? " " + o.cls : ""}" id="${o.id}">
 <div class="n">${o.n}</div>
 ${o.h1 ? `<h1>${o.h1}</h1>` : `<h2>${o.title}</h2>`}
 ${o.lead ? `<p class="tell">${o.lead}</p>` : ""}
 ${o.viz ? `<div class="viz">${o.viz}</div>` : ""}
 ${o.tell ? `<p class="tell">${o.tell}</p>` : ""}
 ${o.extra || ""}
 ${o.fine ? `<p class="fine">${esc(o.fine)}</p>` : ""}
</section>`;
const SHARE_BTN = D.example ? `<a class="ui-btn glass" href="${SITE_URL}#start">Make my report ↗</a>` : `<button class="ui-btn glass sh-open" type="button"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M12 3v12M7 8l5-5 5 5M5 13v6a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-6"/></svg>Share my report</button>`;

if (!D.data.sessions) {
  app.innerHTML = '<section class="ch hero"><h1>No sessions found.</h1><p class="tell">Choose a folder containing conversations from a supported AI tool and run the report again.</p></section>';
  return;
}
const S = [];
// 0. level
{
  const L = D.level || { value: 1, names: ["Starting", "Developing", "Proficient", "Advanced", "Expert"] };
  const names = L.names || ["Starting", "Developing", "Proficient", "Advanced", "Expert"];
  const v = L.value || 1, nx = L.next;
  const stairs = names.map((nm, i) => {
    const lv = i + 1, cls = lv < v ? "done" : lv === v ? "me" : nx && lv === nx.value ? "next" : "";
    return `<div class="st ${cls}" style="height:${20 * lv}%">${lv === v ? '<span class="you">You</span>' : ""}${lv}</div>`;
  }).join("");
  const best = strengths[0], gap = nextMissing[0]?.habit;
  let lead = best ? T[best].good : "Your logs show how you work with AI.";
  if (best === "exact_fixes" && gap === "say_what_you_need") {
    lead = `You gave specific feedback in <b>${H[best].x} of ${H[best].n}</b> corrections. Bring that detail to your opening requests.`;
  } else if (gap) lead += " Next step. " + T[gap].grow;
  else if (nx) lead += " We need more examples to place you higher.";
  else lead += " You’ve reached the highest level.";
  const need = nx && nextMissing.length ? `<ul class="need">${nextMissing.map((m) => `<li><b>${esc(name(m.habit))}</b><span>${percent(m.have)} → ${m.need ? percent(m.need) : "Once"}</span></li>`).join("")}</ul>` : "";
  S.push(`<section class="ch hero" id="c0">
 <div class="n">${D.example ? "Example · Synthetic data" : "Your AI report"} · ${fmt(D.data.sessions)} ${plural(D.data.sessions, "session")} · ${(D.data.tools || []).length} ${plural((D.data.tools || []).length, "tool")}</div>
 <h1>${!ready.length ? "Your first AI report." : L.at_least ? `You're at <em>Level ${v}</em> or higher.` : `You're at <em>Level ${v}</em> of 5.`}</h1>
 <p class="tell">${lead}</p>
 ${ready.length ? `<div class="viz"><div class="stairs" aria-label="Five levels. You are on level ${v}.">${stairs}</div>
  <div class="stl">${names.map((n) => `<span>${esc(n)}</span>`).join("")}</div></div>` : ""}
 ${need}
 <p class="fine">Levels are experimental. They reflect recorded habits, including actions your AI took. <a href="#foot">How levels work</a></p>
 <p class="shr">${SHARE_BTN}</p>
</section>`);
}
// U. what you use AI for
const U = D.uses || {};
const FAM = { software: ["#00463c", "#fff", "to build software"], research: ["#d4f57a", "#142510", "for research"], ideas_design: ["#9fd8c7", "#0f2a24", "to design and find ideas"], learning: ["#f1e3bd", "#2b2410", "to learn"], operations: ["#b9defc", "#0d2333", "to automate work"], customers: ["#ffc2b0", "#3a1408", "for customer work"] };
if (U.show && U.families && U.families.length) {
  const fams = U.families.filter((f) => f.uses && f.uses.some((u) => u.n > 0));
  const allUses = fams.flatMap((f) => f.uses).filter((u) => u.n > 0).sort((a, b) => b.n - a.n);
  const tied = allUses[0].n === allUses[1]?.n;
  const topUse = esc(allUses[0].short || allUses[0].name);
  S.push(sec({ id: "cu", n: "What you use AI for", title: tied ? "Here’s your mix of work." : `Your top use is ${esc(allUses[0].name.toLowerCase())}.`,
    viz: `<div class="tmap" id="tmap" role="img" aria-label="Your conversations by use case. ${esc(allUses.map((u) => u.name + " " + u.n).join(", "))}."></div><div class="leg" id="tleg"></div>`,
    tell: tied ? "Several uses share the lead. Bigger boxes mean more conversations." : `<b>${topUse}</b> came up in <b>${allUses[0].n} of ${U.classified}</b> classified conversations.`,
    extra: `<details class="use-list"><summary>All uses and counts</summary>${allUses.map(u=>`<p>${esc(u.name)} <b>${u.n}</b></p>`).join("")}</details>`,
    fine: `${fmt(U.classified)} of your ${fmt(U.total)} conversations had a clear use · the other ${fmt(U.total - U.classified)} aren't shown · beta` }));
  post.push(() => {
    drawTreemap(fams);
    if (window.ResizeObserver) new ResizeObserver(()=>drawTreemap(fams)).observe($("tmap"));
  });
}
// Each tool opens its own breakdown. Model rows use only that tool's conversations.
const leader = group => group.show && group.uses[0]?.n > (group.uses[1]?.n || 0) ? group.uses[0] : null;
const toolGroups = U.by_tool || [];
const knownModels = (U.by_model || []).filter(g => g.kind === "model");
if (toolGroups.length) {
  const featured = toolGroups.filter(leader).slice(0, 2);
  const unique = featured.length === 2 && leader(featured[0]).key !== leader(featured[1]).key;
  const title = unique ? "Different tools, different jobs." : "What you ask each tool to do.";
  S.push(sec({id:"team", cls:"team", n:"Your AI team", title,
    viz:`<div class="switch" id="switch"><button aria-pressed="true">Tools</button>${knownModels.length ? '<button aria-pressed="false">Models</button>' : ""}</div>
      <div id="lineup"></div><div id="breakdown" aria-live="polite"></div>`,
    fine:`Percentages use classified conversations. A top use needs 10 conversations, 60% classified and a clear leader. ${fmt(U.models_recorded.model)} of ${fmt(U.total)} conversations identify one known model.`}));
  post.push(() => {
    const tabs = [...$("switch").children];
    function render(groups) {
      $("lineup").innerHTML = groups.map((g,i) => {
        const top = leader(g);
        const share = top ? pct(top.n/g.classified) : 0;
        return `<button class="player" aria-expanded="false" aria-controls="breakdown">
          <strong>${esc(g.name)}</strong>
          <span class="orbit" style="--share:${share}%;--paint:${["#d4f57a","#9fd8c7","#b9defc","#ffd2a6","#ffc2b0"][i%5]}">
           <b>${top ? percent(top.n / g.classified) : "—"}</b></span>
          <b>${top ? esc(top.name) : g.show ? "Shared lead" : "No clear lead"}</b>
          <small>${top ? `${top.n} of ${g.classified} classified` : `${g.classified} of ${g.total} classified`}</small>
          <span class="more-label">See uses +</span></button>`;
      }).join("");
      const buttons = [...$("lineup").children];
      $("breakdown").innerHTML = "";
      buttons.forEach((button,i) => button.onclick = () => {
        const opening = button.getAttribute("aria-expanded") !== "true";
        buttons.forEach((b,j) => {
          b.setAttribute("aria-expanded", opening && i === j);
          b.querySelector(".more-label").textContent = opening && i === j ? "Close −" : "See uses +";
        });
        const group = groups[i];
        if (!opening) { $("breakdown").innerHTML = ""; return; }
        const modelRows = (group.models || []).map(m => {
          const top = leader(m);
          return `<p><strong>${esc(m.name)}</strong> · ${top ? esc(top.name)+" · "+top.n+" of "+m.classified+" classified" : fmt(m.total)+" conversations"}</p>`;
        }).join("");
        $("breakdown").innerHTML = `<h3>${esc(group.name)} · ${fmt(group.total)} conversations</h3>
          ${group.uses.map(u=>`<div class="use-row"><span>${esc(u.name)}</span><i style="--share:${100*u.n/group.total}%"></i><b>${fmt(u.n)}</b></div>`).join("")}
          <p>${fmt(group.total-group.classified)} unclear</p>${modelRows}`;
        $("breakdown").scrollIntoView({block:"nearest"});
      });
    }
    tabs.forEach((tab,i) => tab.onclick = () => {
      tabs.forEach(t=>t.setAttribute("aria-pressed",t===tab));
      render(i ? knownModels : toolGroups);
    });
    render(toolGroups);
  });
}

// habits: strengths, then where to grow
const habitScreen = (k, i, kind) => {
  const h = H[k], t = T[k], chart = CHART_FOR[k], id = "h-" + k;
  const c = CH[chart](h, id + "-v");
  const html = typeof c === "string" ? c : c.html, cf = typeof c === "string" ? "" : c.fine;
  return sec({ id, n: kind === "good" ? `What you do well · ${i + 1}` : `Where you can grow · ${i + 1}`,
    title: kind === "good" ? t.good : t.grow, viz: html, tell: kind === "good" ? t.goodTell(h) : t.growTell(h),
    fine: joinFine(h.d4, cf, kind === "grow" ? `${h.x} of ${h.n}` : "", range(h), kind === "grow" ? goalNote(h) : "") });
};
strengths.forEach((k, i) => S.push(habitScreen(k, i, "good")));
grows.forEach((k, i) => S.push(habitScreen(k, i, "grow")));
if (!ready.length) {
  S.push(sec({ id: "few", n: "Not enough yet", title: "We need a few more tasks to judge your habits.",
    tell: "Each habit needs at least 20 examples before it counts. Keep working with your AI tools and run this again in a week or two." }));
}
// runs
const R = D.runs;
if (R && R.longest) {
  const uc = R.unattended_checked || 0, un = R.unattended || 0;
  let tell = `Typically, AI took <b>${fmt(R.usual)} steps</b> between requests.`;
  if (un >= 5) tell += ` Of ${fmt(un)} background runs, ${fmt(uc)} ended with a recorded check.`;
  S.push(sec({ id: "c5", n: "How you work", title: `Your longest run took ${fmt(R.longest)} steps.`,
    viz: `<svg class="trail" id="trail" role="img" aria-label="How many steps the AI takes before you step in: usually ${R.usual}. One run in 10 goes past ${R.p90}. Your longest run was ${R.longest} steps."></svg>`,
    tell, fine: "A step is one action, like running a command or editing a file." }));
  post.push(drawTrail);
}
// do this next
const KIND = { rule: "A standing instruction", automatic_check: "An automatic check", saved_steps: "A reusable skill", project_note: "A note every AI tool reads" };
const FALLBACK = {
  check_last_change: { kind: "automatic_check", title: "Make your AI run your tests after every change.", where: "This project", evidence: "", why: "", prompt: "Set this project up so that after your last change you always run the tests and show me the result. Add it to this project's notes for every AI tool (CLAUDE.md and AGENTS.md) and add a hook that runs the tests when you finish." },
  say_what_you_need: { kind: "saved_steps", title: "A /brief command that asks for the whole job.", where: "All projects", evidence: "", why: "", prompt: "Create a reusable /brief skill I can run in any project. It asks me three questions before any work starts: what I want, what must not change, and how we'll know it's done. Then it writes those three lines at the top of the task. Save it in my user skills folder and show me how to run it." },
};
const setup = (D.setup || []).slice();
if (!setup.length) { const g = grows.find((k) => FALLBACK[k]); if (g) setup.push(Object.assign({ why: T[g].growTell(H[g]).replace(/<[^>]+>/g, "") }, FALLBACK[g])); }
if (setup.length) {
  const lead = setup[0];
  const more = setup.slice(1).map((m, i) => `<details class="mi"><summary><span><b>${esc(m.title)}</b><em>${esc(KIND[m.kind] || m.where)}</em></span><span class="ev">${esc(m.evidence)}</span></summary><div class="mb"><p>${esc(m.why)}</p><div class="ask"><span>Copy this to your AI</span><div>${esc(m.prompt)}</div><button class="cp cpm" type="button" data-i="${i + 1}">Copy</button></div></div></details>`).join("");
  S.push(`<section class="ch" id="setup">
 <div class="n">Repeated patterns</div>
 <h2>What could you set up once?</h2>
 <div class="viz">
  <div class="act">
   <h3>${esc(lead.title)}</h3>
   <div class="scope"><span>${esc(KIND[lead.kind] || "Set-up")}</span><span>Saved in: ${esc(lead.where)}</span></div>
   <div class="why">${esc(lead.why)}${lead.evidence ? ` <b>${esc(lead.evidence)}</b>` : ""}</div>
   <div class="ask"><span>Copy this to your AI</span><div>${esc(lead.prompt)}</div><button class="cp cpm" type="button" data-i="0">Copy</button></div>
  </div>
  ${more ? `<div class="more"><h3>Also worth setting up, once</h3>${more}</div>` : ""}
 </div>
 <p class="fine">Read each prompt before copying it. It can include details from your work. Ask your assistant to show the changes before saving.</p>
</section>`);
}
// summary flower
S.push(sec({ id: "c7", n: "Summary", title: "All 8 habits at a glance.",
  viz: `<div class="rose" id="rose" role="img" aria-label="${esc(ORDER.map((k) => name(k) + (enough(k) ? " " + pct(H[k].rate) + " percent" : " not enough yet")).join(", "))}"></div>
  <div class="leg"><span><i class="y" style="border-radius:4px"></i>you</span><span><i style="width:16px;height:4px;border-radius:2px;background:var(--goal)"></i>next level goal</span><span><i style="border:1.5px dashed var(--mute);background:transparent"></i>not enough yet</span></div>`,
  tell: "A longer petal means you do it more often." }));
post.push(()=>{ drawRose(); if (window.ResizeObserver) new ResizeObserver(drawRose).observe($("rose")); });
// change over time (from the dated summaries kept on this computer)
const HIST = (D.history || []).filter((h) => h && h.date && h.habits && h.scoring_version === D.scoring_version);
if (HIST.length >= 2) {
  const first = HIST[HIST.length - 2], last = HIST[HIST.length - 1];
  const MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const day = (d) => { const [y, m, dd] = String(d).split("-").map(Number); return m ? `${MON[m - 1]} ${dd}${y !== +String(last.date).slice(0, 4) ? ", " + y : ""}` : esc(d); };
  const rate = (e, k) => e.habits[k] && e.habits[k].rate != null ? e.habits[k].rate : null;
  const rows = ORDER.filter((k) => rate(first, k) != null && rate(last, k) != null)
    .map((k) => ({ k, a: rate(first, k), b: rate(last, k), d: rate(last, k) - rate(first, k) }));
  const up = rows.filter((r) => r.d >= 0.05).sort((x, y) => y.d - x.d), down = rows.filter((r) => r.d <= -0.05).sort((x, y) => x.d - y.d);
  const since = day(first.date);
  const lv0 = first.level, lv1 = last.level;
  const title = lv0 && lv1 && lv1 > lv0 ? `You went up from Level ${lv0} to Level ${lv1} since ${since}.`
    : lv0 && lv1 && lv1 < lv0 ? `You moved from Level ${lv0} to Level ${lv1} since ${since}.`
    : `Here's how you've changed since ${since}.`;
  let tell = up.length ? `Your biggest step: <b>${esc(name(up[0].k).toLowerCase())}</b>, from ${pct(up[0].a)}% to ${pct(up[0].b)}%.` : rows.length ? "Your habits look about the same as before." : "";
  if (down.length) tell += ` Watch <b>${esc(name(down[0].k).toLowerCase())}</b>: it went from ${pct(down[0].a)}% to ${pct(down[0].b)}%.`;
  const W = 680, L0 = 200, R0 = 640, RH = 44, x = (r) => L0 + (R0 - L0) * r;
  const svg = rows.length ? `<svg class="change" viewBox="0 0 ${W} ${rows.length * RH + 34}" role="img" aria-label="${esc(rows.map((r) => `${name(r.k)}: ${pct(r.a)}% then, ${pct(r.b)}% now`).join(". "))}.">
 ${rows.map((r, i) => { const y = 24 + i * RH + RH / 2; return `<text x="${L0 - 16}" y="${y + 5}" text-anchor="end" style="fill:var(--ink, currentColor)" font-family="Inter, system-ui, -apple-system, Segoe UI, sans-serif" font-size="15">${esc(name(r.k))}</text>
 <line x1="${L0}" y1="${y}" x2="${R0}" y2="${y}" style="stroke:var(--empty)" stroke-width="6" stroke-linecap="round"/>
 <line x1="${x(r.a)}" y1="${y}" x2="${x(r.b)}" y2="${y}" style="stroke:var(--you)" stroke-width="6" stroke-linecap="round" opacity=".45"/>
 <circle cx="${x(r.a)}" cy="${y}" r="7" style="fill:var(--bg, #fff);stroke:var(--mute)" stroke-width="2.5"/>
 <circle cx="${x(r.b)}" cy="${y}" r="9" style="fill:var(--you)"/>`; }).join("\n ")}
 <text x="${L0}" y="14" style="fill:var(--mute)" font-family="Inter, system-ui, -apple-system, Segoe UI, sans-serif" font-size="13">0%</text>
 <text x="${R0}" y="14" text-anchor="end" style="fill:var(--mute)" font-family="Inter, system-ui, -apple-system, Segoe UI, sans-serif" font-size="13">100%</text></svg>
 <div class="leg"><span><i style="background:transparent;border:2.5px solid var(--mute);border-radius:50%"></i>${since}</span><span><i class="y" style="border-radius:50%"></i>now</span></div>` : "";
  S.push(sec({ id: "hist", n: "Over time", title, viz: svg, tell: tell || "Keep running your report. Habits show up here once each has enough examples on two different days.",
    fine: `Compared with the previous report · sessions can overlap · saved only on this computer, never sent` }));
}
// Do not compare a missing check with a failed one. Only known results enter the two rates.
const comparisons = (D.comparisons || []).filter(row=>row.show);
if (comparisons.length) {
  const comparisonView = row => {
    const brief = row.habit === "say_what_you_need";
    const labels = brief ? ["All three parts", "Missing a part"] : ["Plan recorded", "No plan recorded"];
    const groups = [row.with, row.without];
    const n = g => g.passed + g.failed;
    const rates = groups.map(g=>g.passed/n(g));
    const title = brief ? "How often did final checks pass?" : "How often did big changes pass checks?";
    const excluded = key => groups.reduce((sum,g)=>sum+g[key],0);
    const delta = pct(rates[0])-pct(rates[1]);
    const result = delta ? `The pass rate was <b>${Math.abs(delta)} percentage ${plural(Math.abs(delta),"point")} ${delta>0?"higher":"lower"}</b> ${brief?"when the opening request included a goal, a limit and a finish line":"when a plan came before a large edit"}.` : "The two pass rates were the same after rounding.";
    return `<h2>${title}</h2><div class="compare-bars">${groups.map((g,i)=>`
       <div><strong>${percent(rates[i])}</strong><div class="pillar"><i style="height:${rates[i]*100}%"></i></div>
       <b>${labels[i]}</b><small>${g.passed} of ${n(g)} passed</small></div>`).join("")}</div>
       <p class="tell">${result}</p>
       <p class="fine">${excluded("unchecked")} tasks without a final check and ${excluded("unknown")} with unclear results are excluded. Task difficulty and check types may differ. This comparison can’t tell us why.</p>`;
  };
  S.push(`<section class="ch outcome" id="personal"><div class="n">Your own results</div>
    ${comparisons.length>1?'<div class="switch"><button aria-pressed="true">Opening request</button><button aria-pressed="false">Planning</button></div>':""}
    <div id="comparison" aria-live="polite">${comparisonView(comparisons[0])}</div></section>`);
  post.push(()=>{
    const tabs = [...$("personal").querySelectorAll("button")];
    tabs.forEach((t,i)=>t.onclick=()=>{
      tabs.forEach(b=>b.setAttribute("aria-pressed",b===t));
      $("comparison").innerHTML=comparisonView(comparisons[i]);
    });
  });
} else if (ready.length) {
  const best = strengths[0], next = nextMissing[0]?.habit;
  const keys = [...new Set([best,next,...ready].filter(Boolean))].slice(0,3);
  S.push(sec({id:"personal",n:"Your starting point", title:"Here’s what you can track today.",
    viz:`<div class="rc">${keys.map(k=>`<div class="rr"><span>${esc(name(k))}</span><div class="rt"><i style="width:${H[k].rate*100}%"></i></div><b>${percent(H[k].rate)}</b></div>`).join("")}</div>`,
    fine:"To compare pass rates with and without a complete opening request or plan, each group needs 10 known results across at least three sessions."}));
}
const challenge = nextMissing[0]?.habit || grows[0];
if (challenge) {
  const prompts = {
    say_what_you_need:"My goal is ___. Keep ___ unchanged. We’re done when ___. Show how you verified it.",
    plan_first:"Before editing, list the files involved, the risks and how to test the change. Wait for my review.",
    check_last_change:"After the last edit, run the project’s existing lint and test commands. Rerun them if anything changes. Show what passed, failed or couldn’t run.",
    exact_fixes:"The problem is ___. Change ___ to ___. Check it by ___.",
    rules:"Draft a project rule for this repeated correction. Show one good and one bad example before saving.",
    saved_steps:"Turn this task into a reusable skill with inputs, steps, expected output and a test case.",
    check_handoffs:"Review the returned work against my brief. Show evidence for each requirement and flag gaps.",
    check_before_sharing:"Run the project checks on the final version before publishing. Stop if any fail and show the results."
  };
  const h=H[challenge], recent=h.recent;
  const previous = HIST[HIST.length-2]?.recent?.[challenge];
  const lastFive = recent?.n===5 ? `<b>${recent.x} of your last 5</b> clear cases showed this habit.` : "";
  const followup = Number.isInteger(previous) && lastFive
    ? ` At your previous report it was ${previous} of 5. These groups may overlap.`
    : " Run the report again after five more examples.";
  const bridge=challenge==="say_what_you_need" && strengths.includes("exact_fixes");
  S.push(sec({id:"challenge", n:"Your next five tasks",title:bridge?"Bring your best feedback to the start.":T[challenge].grow,
    lead:bridge?`You named the fix in <b>${H.exact_fixes.x} of ${H.exact_fixes.n}</b> corrections. Try giving that much detail before the work begins.`:"Try this prompt on the next five tasks where it applies.",
    viz:`<div class="ask practice"><span>Copy this to your AI</span><div>${esc(prompts[challenge])}</div><button class="cp" id="practice-copy">Copy prompt</button></div>`,
    tell:lastFive+followup,
    fine:joinFine(name(challenge),percent(h.rate)+" overall",goalNote(h))}));
  post.push(()=>$("practice-copy").onclick=e=>copy(prompts[challenge],e.currentTarget));
}

// compare
S.push(`<section class="ch cta" id="c8">
 <div class="n">Next</div>
 <h2>How do your habits compare?</h2>
 <div class="viz"><svg class="world" viewBox="0 0 420 120" aria-hidden="true" id="crowd"></svg></div>
 <p class="tell">See your own patterns first. Community counts appear after a month closes with at least 25 contributors using the same rules. Small groups stay hidden.</p>
 <p class="shr">${D.example ? '<a class="btn" href="../compare/">Preview Compare</a>' : ready.length ? '<button class="btn" id="cmpBtn" type="button">Compare with others</button>' : ""}${SHARE_BTN}</p>
</section>`);

app.innerHTML = S.join("\n");

/* ---------- footer: how we counted ---------- */
{
  const d = D.data || {}, few = ORDER.filter((k) => H[k] && !H[k].enough);
  const toolRows = (D.tools || []).map((t) => `<tr><td>${esc(t.name)}</td><td>${fmt(t.messages)}</td><td>${(t.habits || []).length} of 8</td></tr>`).join("");
  const crit = ((D.level && D.level.criteria) || []).map((c) => `<li><b>${c.level}</b><span>${esc(c.text)}</span></li>`).join("");
  $("foot").innerHTML = `<details><summary>How we counted</summary><ul>
  <li>${fmt(d.messages)} messages you typed · ${fmt(d.sessions)} sessions · ${fmt(d.episodes)} tasks · ${(d.tools || []).length} AI ${plural((d.tools || []).length, "tool")}${d.first_day ? ` · ${esc(d.first_day)} to ${esc(d.last_day)}` : ""}.</li>
  <li>The level uses task evidence, including linked briefs and assistant actions. “Likely range” is a 90% statistical interval. Missing logs and detection errors can affect it.</li>
  <li>A habit counts toward your level once it has 20 examples and we could judge at least 8 in 10 of them.${few.length ? " Not there yet: " + few.map((k) => `${esc(name(k))} (${H[k].x} of ${H[k].n})`).join(", ") + "." : ""}</li>
  <li>Re-reading code never counts as a check. Running tests, a build, the app or the page does.</li>
  <li>Nothing in this report left your computer. It was made on ${esc(D.generated)} with scoring version ${esc(D.scoring_version)}.</li>
 </ul>
 ${crit ? `<h3 class="rg">How levels work (beta)</h3><ul class="crit"><li><b>1</b><span>Everyone starts here</span></li>${crit}</ul>` : ""}
 ${toolRows ? `<h3 class="rg">Where this comes from</h3><table class="tt"><thead><tr><th>Tool</th><th>Messages</th><th>Habits its logs can show</th></tr></thead><tbody>${toolRows}</tbody></table>` : ""}
 </details><p>AI Fluency is open source · <a href="${SITE_URL}" target="_blank" rel="noopener">feloguarin.github.io/ai-fluency</a></p>`;
}

/* ---------- drawings that need sizes ---------- */
function drawTreemap(F) {
  const box = $("tmap"); if (!box) return;
  const W = box.clientWidth, Hh = box.clientHeight;
  const worst = (row, w) => { const s = row.reduce((a, b) => a + b.a, 0), mx = Math.max(...row.map((r) => r.a)), mn = Math.min(...row.map((r) => r.a)); return Math.max(w * w * mx / (s * s), s * s / (w * w * mn)); };
  const squarify = (items, x, y, w, h) => {
    const out = []; let rest = items.slice();
    while (rest.length) {
      const side = Math.min(w, h); let row = [rest[0]], i = 1;
      while (i < rest.length && worst(row.concat(rest[i]), side) <= worst(row, side)) { row.push(rest[i]); i++; }
      const s = row.reduce((a, b) => a + b.a, 0);
      if (w >= h) { const cw = s / h; let cy = y; row.forEach((r) => { const rh = r.a / cw; out.push(Object.assign({}, r, { x, y: cy, w: cw, h: rh })); cy += rh; }); x += cw; w -= cw; }
      else { const rh = s / w; let cx = x; row.forEach((r) => { const cw2 = r.a / rh; out.push(Object.assign({}, r, { x: cx, y, w: cw2, h: rh })); cx += cw2; }); y += rh; h -= rh; }
      rest = rest.slice(i);
    }
    return out;
  };
  const sum = (f) => f.uses.reduce((b, u) => b + u.n, 0);
  const tot = F.reduce((a, f) => a + sum(f), 0) || 1, k = W * Hh / tot;
  const fams = squarify(F.map((f) => ({ f, a: sum(f) * k })).filter((x) => x.a > 0).sort((a, b) => b.a - a.a), 0, 0, W, Hh);
  const fit = (txt, w, px) => txt.length * px * .52 + 16 <= w;
  const lab = (t) => { const big = t.w > 118 && t.h > 64, px = big ? 14 : 12; if (big && (fit(t.u.name, t.w, px) || t.h > 90)) return `<b>${esc(t.u.name)}</b>`; return fit(t.u.short || t.u.name, t.w, 12) ? `<b>${esc(t.u.short || t.u.name)}</b>` : "<b></b>"; };
  let html = "", d = 0;
  fams.forEach((fr) => {
    const c = FAM[fr.f.key] || ["#9fd8c7", "#0f2a24"];
    squarify(fr.f.uses.filter((u) => u.n > 0).map((u) => ({ u, a: u.n * k })).sort((a, b) => b.a - a.a), fr.x, fr.y, fr.w, fr.h).forEach((t) => {
      const big = t.w > 118 && t.h > 64, mid = t.w > 50 && t.h > 40;
      html += `<div class="t${big ? "" : mid ? " s" : " xs"}" title="${esc(t.u.name)}: ${t.u.n}" style="--d:${d++};left:${t.x}px;top:${t.y}px;width:${t.w}px;height:${t.h}px;background:${c[0]};color:${c[1]}">${lab(t)}<span>${t.u.n}</span></div>`;
    });
  });
  box.innerHTML = html;
  $("tleg").innerHTML = F.map((f) => `<span><i class="fm" style="background:${(FAM[f.key] || ["#9fd8c7"])[0]}"></i>${esc(f.name)}</span>`).join("");
}
function drawTrail() {
  const el = $("trail"); if (!el) return;
  const sm = el.clientWidth < 520, W = sm ? 360 : 720, r = sm ? 20 : 26, xa = sm ? 34 : 60, xb = W - xa, y0 = sm ? 64 : 104, rows = sm ? 3 : 4, Hh = y0 + (rows - 1) * 2 * r + (sm ? 70 : 112);
  el.setAttribute("viewBox", `0 0 ${W} ${Hh}`);
  let d = `M${xa},${y0}`;
  for (let i = 0; i < rows; i++) { const y = y0 + i * 2 * r, ltr = i % 2 === 0; d += ` H${ltr ? xb : xa}`; if (i < rows - 1) d += ` A${r} ${r} 0 0 ${ltr ? 1 : 0} ${ltr ? xb : xa},${y + 2 * r}`; }
  const sw = sm ? 11 : 14;
  el.innerHTML = `<path d="${d}" fill="none" style="stroke:var(--empty)" stroke-width="${sw}" stroke-linecap="round" stroke-linejoin="round"/><path class="run" id="run" d="${d}" fill="none" style="stroke:var(--you)" stroke-width="${sw}" stroke-linecap="round"/>`;
  const run = $("run"), L = run.getTotalLength(), top = Math.max(1, R.longest), at = (n) => run.getPointAtLength(L * Math.min(1, n / top));
  run.style.setProperty("--L", L.toFixed(0)); run.setAttribute("stroke-dasharray", L.toFixed(0));
  const fs = sm ? 28 : 40;
  const mk = (n, t, cap, anchor, dy, big) => { const p = at(n), x = anchor === "end" ? p.x + (sm ? 12 : 20) : anchor === "start" ? p.x - (sm ? 12 : 20) : p.x;
    return `<g class="mk" style="--t:${t}s"><circle cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="${(big ? 15 : 11) * (sm ? .8 : 1)}" style="fill:var(--bg);stroke:var(${big ? "--goal" : "--ink"})" stroke-width="${sm ? 4 : 5}"/>
  <text x="${x.toFixed(1)}" y="${(p.y + dy).toFixed(1)}" text-anchor="${anchor}" style="fill:var(${big ? "--goal" : "--ink"})" font-family="Inter Tight, Inter, system-ui, -apple-system, Segoe UI, sans-serif" font-weight="800" font-size="${fs}">${n}</text>` + (sm ? "" : `
  <text x="${x.toFixed(1)}" y="${(p.y + dy + 26).toFixed(1)}" text-anchor="${anchor}" style="fill:var(--mute)" font-family="Inter, system-ui, -apple-system, Segoe UI, sans-serif" font-weight="600" font-size="20">${cap}</text>`) + `</g>`; };
  let marks = "", keys = [];
  if (R.usual && R.usual < R.longest) { marks += mk(R.usual, .5, "steps on a usual run", "start", sm ? -22 : -60); keys.push(`<li><b>${R.usual}</b> steps on a usual run</li>`); }
  if (R.p90 && R.p90 > R.usual && R.p90 < R.longest * 0.85) { marks += mk(R.p90, 1, "1 run in 10 goes this far", "end", sm ? -22 : -60); keys.push(`<li><b>${R.p90}</b> 1 run in 10 goes this far</li>`); }
  marks += mk(R.longest, 2.6, "steps: your longest run", "start", sm ? 46 : 66, true); keys.push(`<li class="lo"><b>${R.longest}</b> your longest run</li>`);
  el.innerHTML += marks;
  if (sm) el.insertAdjacentHTML("afterend", `<ul class="tkey">${keys.join("")}</ul>`);
}
function drawRose() {
  const box = $("rose"); if (!box) return;
  const sm = box.clientWidth < 520; box.classList.toggle("sm", sm);
  const Rr = sm ? 18 : 29, ri = sm ? 2 : 3, step = Math.PI * 2 / 8, gap = .05, P = (r, a) => `${(r * Math.sin(a)).toFixed(2)},${(-r * Math.cos(a)).toFixed(2)}`;
  const wedge = (r, a0, a1) => `M${P(ri, a0)} L${P(r, a0)} A${r} ${r} 0 0 1 ${P(r, a1)} L${P(ri, a1)} A${ri} ${ri} 0 0 0 ${P(ri, a0)}Z`;
  let svg = "", lab = "";
  ORDER.forEach((k, i) => {
    const h = H[k] || {}, ok = enough(k), a0 = i * step + gap, a1 = (i + 1) * step - gap, am = (a0 + a1) / 2;
    svg += `<path d="${wedge(Rr, a0, a1)}" style="fill:${ok ? "var(--soft)" : "none"};stroke:${ok ? "none" : "var(--mute)"}" stroke-width=".35" stroke-dasharray="1.2 1"/>`;
    if (ok && h.rate > 0) { const r = ri + (Rr - ri) * Math.sqrt(h.rate); svg += `<path class="pet" style="--d:${i};fill:var(--you)" d="${wedge(r, a0, a1)}"/>`; }
    if (ok && h.goal != null) { const rg = ri + (Rr - ri) * Math.sqrt(h.goal); svg += `<path d="M${P(rg, a0)} A${rg} ${rg} 0 0 1 ${P(rg, a1)}" fill="none" style="stroke:var(--goal)" stroke-width="1" stroke-linecap="round"/>`; }
    const lr = Rr + 4, lx = 50 + lr * Math.sin(am), ly = sm ? 50 - lr * 1.5 * Math.cos(am) / 1.3 : 50 - lr * Math.cos(am), side = Math.sin(am) >= 0 ? "r" : "l";
    lab += `<div class="lab ${side}${ok ? "" : " few"}" style="left:${lx.toFixed(1)}%;top:${ly.toFixed(1)}%">${esc(name(k))}<b>${ok ? pct(h.rate) + "%" : "not enough yet" + (sm ? "" : ` · ${h.x || 0} of ${h.n || 0}`)}</b></div>`;
  });
  box.innerHTML = `<svg viewBox="-50 -50 100 100" aria-hidden="true">${svg}</svg>` + lab;
}
post.forEach((f) => { try { f(); } catch (e) { console.error(e); } });

/* crowd of dots, you in lime (decoration) */
{ let c = ""; for (let y = 0; y < 4; y++) for (let x = 0; x < 14; x++) { const me = y === 2 && x === 5; c += `<circle cx="${18 + x * 29.5}" cy="${18 + y * 28}" r="${me ? 11 : 8}" fill="${me ? "#d4f57a" : "#2f7a6b"}"/>`; } $("crowd").innerHTML = c; }

/* copy buttons */
const copy = async (t, b) => {
  try {
    await navigator.clipboard.writeText(t);
    b.textContent = "Copied";
  } catch (_) {
    window.getSelection()?.selectAllChildren(b.previousElementSibling);
    b.textContent = "Text selected. Press Ctrl+C or ⌘C.";
  }
};
app.addEventListener("click", (e) => { const b = e.target.closest(".cpm"); if (b) copy(setup[+b.dataset.i].prompt, b); });

/* progress + reveal */
const P = $("prog");
addEventListener("scroll", () => { const h = document.documentElement; P.style.width = (100 * h.scrollTop / Math.max(1, h.scrollHeight - h.clientHeight)) + "%"; }, { passive: true });
if (document.documentElement.classList.contains("anim")) {
  const io = new IntersectionObserver((es) => es.forEach((e) => { if (e.isIntersecting) { e.target.classList.add("in"); io.unobserve(e.target); } }), { threshold: .01 });
  document.querySelectorAll(".ch").forEach((s) => io.observe(s));
}

document.querySelector('a[href="#foot"]').onclick=()=>{ $("foot").querySelector("details").open=true; };

/* share: pick a headline, edit the post, then share, post or copy */
{
  const heads = [], stats = [], bullets = [];
  strengths.concat(ready.filter((k) => !strengths.includes(k) && isGood(k))).slice(0, 3).forEach((k) => { heads.push(T[k].head(H[k])); stats.push(T[k].stat(H[k])); bullets.push(T[k].head(H[k])[1].replace(/\. Here's my report\.$/, ".")); });
  if (R && R.longest >= 50) { heads.push(["Solo runs", `My AI ran ${R.longest} steps on its own. Here's how I work with it.`, `My AI ran <em>${R.longest} steps</em> on its own. Here's how I work with it.`]); stats.push([String(R.longest), "steps my AI ran on its own"]); bullets.push(`My AI ran ${R.longest} steps on its own in one go`); }
  if (!heads.length) heads.push(["My report", "I measured how I actually work with AI. Here's my report.", "I measured how I <em>actually</em> work with AI."]);
  if (!stats.length) stats.push([fmt(D.data.messages), "messages measured"], [String((D.data.tools || []).length), "AI tools"]);
  const Sx = { eyebrow: "My AI report", tag: "From my own logs", url: SITE_URL, heads, stats: stats.slice(0, 3),
    body: "I measured how I actually work with AI, straight from my own logs:\n" + bullets.slice(0, 4).map((b) => "• " + b).join("\n"),
    cta: "Find your level in 2 minutes. Free, private, runs on your computer:", xTail: "Measured from my own AI logs. Find your level:" };
  const dlg = $("shDlg"), card = $("shCard"), pick = $("shPick"), txt = $("shText"), st = $("shSt"), prev = $("shPrev"); let cur = 0;
  const postText = (i) => `${Sx.heads[i][1]}\n\n${Sx.body}\n\n${Sx.cta} ${Sx.url}`;
  const links = () => { const head = Sx.heads[cur][1]; $("shX1").href = "https://twitter.com/intent/tweet?text=" + encodeURIComponent(head + " " + Sx.xTail) + "&url=" + encodeURIComponent(Sx.url); $("shLi").href = "https://www.linkedin.com/sharing/share-offsite/?url=" + encodeURIComponent(Sx.url); };
  const draw = (i) => { cur = i; card.innerHTML = `<div class="ey"><span>${Sx.eyebrow}</span><span>${Sx.tag}</span></div><div class="hl">${Sx.heads[i][2]}</div><div class="sts">${Sx.stats.map((x) => `<div><b>${esc(x[0])}</b><span>${esc(x[1])}</span></div>`).join("")}</div><div class="ft"><span>Find your level, free and private →</span><b>${Sx.url.replace(/^https?:\/\//, "").replace(/\/$/, "")}</b></div>`;
    [...pick.children].forEach((b, j) => b.setAttribute("aria-pressed", j === i)); txt.value = postText(i); links(); };
  pick.innerHTML = Sx.heads.map((h, i) => `<button type="button" data-i="${i}">${esc(h[0])}</button>`).join("");
  pick.addEventListener("click", (e) => { const b = e.target.closest("button"); if (b) draw(+b.dataset.i); });
  const say = (m) => { st.textContent = m; };
  const copyTxt = async () => { try { await navigator.clipboard.writeText(txt.value); return true; } catch (_) { txt.select(); return false; } };
  $("shCopy").addEventListener("click", async () => say(await copyTxt() ? "Copied. Paste it anywhere." : "Press Ctrl+C or Cmd+C to copy the selected text."));
  $("shLi").addEventListener("click", async () => { await copyTxt(); say("Your post is copied. Paste it into LinkedIn."); });
  if (navigator.share) { $("shNative").hidden = false; $("shNative").addEventListener("click", async () => { try { await navigator.share({ title: Sx.heads[cur][1], text: txt.value }); } catch (_) {} }); }
  const open = () => { say(""); draw(cur); dlg.showModal ? dlg.showModal() : dlg.setAttribute("open", ""); };
  document.querySelectorAll(".sh-open").forEach((b) => b.addEventListener("click", open));
  $("shX").addEventListener("click", () => dlg.close());
  dlg.addEventListener("click", (e) => { if (e.target === dlg) dlg.close(); });
  const fine = matchMedia("(hover: hover) and (pointer: fine) and (prefers-reduced-motion: no-preference)");
  prev.addEventListener("pointermove", (e) => { if (!fine.matches) return; prev.classList.remove("idle"); const r = prev.getBoundingClientRect(), u = (e.clientX - r.left) / r.width, v = (e.clientY - r.top) / r.height;
    card.style.setProperty("--ry", ((u - .5) * 14).toFixed(2) + "deg"); card.style.setProperty("--rx", ((.5 - v) * 12).toFixed(2) + "deg"); card.style.setProperty("--mx", (u * 100).toFixed(0) + "%"); card.style.setProperty("--my", (v * 100).toFixed(0) + "%"); }, { passive: true });
  prev.addEventListener("pointerleave", () => { ["--rx", "--ry", "--mx", "--my"].forEach((p) => card.style.removeProperty(p)); prev.classList.add("idle"); });
  draw(0);
}

/* compare: show plain terms (what's shared, what isn't, what happens), then open the comparison page */
{
  const dlg = $("dlg"), agree = $("agree"), send = $("send");
  const rec = D.bench || null;
  $("cmpBtn")?.addEventListener("click", () => { dlg.showModal ? dlg.showModal() : dlg.setAttribute("open", ""); });
  agree.addEventListener("change", () => { send.disabled = !agree.checked || !rec; });
  send.addEventListener("click", () => {
    const b64 = btoa(unescape(encodeURIComponent(JSON.stringify(rec)))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
    dlg.close();
    window.open(COMPARE_URL + "#r=" + b64, "_blank", "noopener");
  });
}
})();
