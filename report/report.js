(function () {
  "use strict";
  const D = window.AIF_DATA;
  const $ = (id) => document.getElementById(id);
  const app = $("app");
  if (!D || D.schema !== "af.report.v2") {
    app.innerHTML =
      '<section class="ch"><h2>No report data yet.</h2><p class="tell">Run the AI Fluency engine to fill this page.</p></section>';
    return;
  }
  const COMPARE_URL = "https://feloguarin.github.io/ai-fluency/compare/";
  const SITE_URL = "https://feloguarin.github.io/ai-fluency/";
  const ORDER = [
    "say_what_you_need",
    "plan_first",
    "check_last_change",
    "exact_fixes",
    "rules",
    "saved_steps",
    "check_handoffs",
    "check_before_sharing",
  ];
  const H = D.habits || {};
  const esc = (s) =>
    String(s == null ? "" : s).replace(
      /[&<>"']/g,
      (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c],
    );
  const pct = (r) => Math.round((r || 0) * 100);
  const fmt = (n) => Number(n || 0).toLocaleString("en-US");
  const sample = !!D.example;
  const { level, data, runs, uses } = D;
  if (!data.sessions) {
    app.innerHTML = `<section class="wrap"><small>AI Fluency · Private report</small>
      <h1>No sessions found.</h1><p>Check which folders you selected. Run the report again with a folder containing conversations from a supported AI tool.</p></section>`;
    return;
  }
  const ready = ORDER.filter((k) => H[k]?.enough).sort((a, b) => H[b].rate - H[a].rate);
  // Start with the least frequent measurable habit required by the next level.
  const gaps = [...(level.next?.missing || [])].sort(
    (a, b) => (H[a.habit].enough ? H[a.habit].rate : 2) - (H[b.habit].enough ? H[b.habit].rate : 2),
  );
  const focus = gaps.find((m) => H[m.habit].enough)?.habit;
  const strong = ready.find((k) => H[k].rate >= 0.5 && !gaps.some((m) => m.habit === k));
  const colors = ["#d6fa72", "#68ebbc", "#70c5ff", "#c2a0ff", "#ff937c", "#ffcd71", "#60dbe4", "#ffa8cf"];
  const habits = {
    exact_fixes: [
      "Precise feedback",
      "You give precise feedback.",
      "corrections named a specific change",
      "Point to the exact problem, describe the change and give one example of the result you want.",
    ],
    plan_first: [
      "Planning",
      "You start with a plan.",
      "large changes had a plan before editing",
      "Before editing, list the files involved, the main risk and how you’ll test the change. Wait for my review.",
    ],
    check_last_change: [
      "Final checks",
      "Final checks are a habit.",
      "coding tasks had a check after the last edit",
      "After the last edit, run the project’s existing lint and test commands. If you edit again, rerun them. Show what passed, failed or couldn’t run.",
    ],
    say_what_you_need: [
      "Clear requests",
      "You set the brief early.",
      "opening requests included a goal, a limit and a way to tell when the work is done",
      "My goal is ___. Keep ___ unchanged. We’re done when ___. Show how you verified it.",
    ],
    check_before_sharing: [
      "Pre-release checks",
      "You check before sharing.",
      "releases had a recorded check first",
      "Before publishing, run the project checks on the final version. Stop if any fail and show me the result.",
    ],
    check_handoffs: [
      "Handoff reviews",
      "You close the loop.",
      "delegated tasks had a recorded review",
      "Review the returned changes against my original requirements. Show evidence for each one and flag gaps.",
    ],
    rules: [
      "Saved rules",
      "You save repeat feedback.",
      "repeated preferences became rules",
      "Draft a project rule for this repeated correction. Show a good and bad example before saving it.",
    ],
    saved_steps: [
      "Reusable skills",
      "You reuse what works.",
      "repeated tasks used saved steps",
      "Turn this recurring task into a reusable skill. Include inputs, ordered steps, expected output and one test case. Show me a dry run.",
    ],
  };
  const label = (k) => habits[k][0];
  const evidence = (k) => `<b>${fmt(H[k].x)} of ${fmt(H[k].n)}</b> ${habits[k][2]}.`;
  const day = (d) =>
    new Date(d + "T00:00:00Z").toLocaleDateString("en-US", {
      month: "short",
      day: "numeric",
      year: "numeric",
      timeZone: "UTC",
    });
  const dates =
    data.first_day && data.last_day ? [...new Set([data.first_day, data.last_day])].map(day).join(" – ") : "";
  const goal = (m) => (m.need ? pct(m.need) + "%" : "At least once");
  const levelText = ready.length
    ? `${level.at_least ? "At least " : ""}Level ${level.value} of 5`
    : "Gathering evidence";
  const dot = (i) => `<i class="dot" style="background:${colors[i]}"></i>`;
  // prettier-ignore
  const percent = (r) => r > 0 && r < .01 ? "<1%" : r > .99 && r < 1 ? ">99%" : pct(r) + "%";
  const rate = (k) => percent(H[k].rate);
  const copyButton = (text) =>
    `<div class="prompt"><p>${esc(text)}</p><button class="copy">Copy prompt</button><span role="status"></span></div>`;

  // One ring per measurable habit. The same order and colors appear in the key.
  function dial() {
    const rings = ready
      .map((k, i) => {
        const r = 202 - i * Math.min(23, 122 / ready.length);
        return `<circle r="${r}" stroke="#ffffff15"/><circle class="arc" r="${r}" pathLength="100"
      stroke="${colors[i]}" stroke-dasharray="${100 * H[k].rate} 100" transform="rotate(-90)"/>`;
      })
      .join("");
    return `<div class="dial"><svg viewBox="-230 -230 460 460" aria-hidden="true" fill="none" stroke-width="${ready.length > 6 ? 11 : 16}">
    <circle r="223" stroke="#ffffff70" stroke-width="6" pathLength="120" stroke-dasharray=".12 .88"/>
    ${rings}</svg><div>${ready.length ? `<small>${level.at_least ? "At least level" : "Level"}</small><b>${level.value}</b>${esc(level.name)}` : "More data needed"}</div></div>`;
  }

  function change() {
    const prior = (D.history || [])
      .filter((h) => h.date < D.generated && h.scoring_version === D.scoring_version)
      .pop();
    const both = ready.filter((k) => prior?.habits[k]?.rate != null);
    if (!both.length)
      return `<p class="fine">Run the command again on another day with the same tools and local history enabled to compare reports.</p>`;
    return `<h3>Since ${day(prior.date)}</h3>${both
      .map((k) => {
        const before = pct(prior.habits[k].rate),
          now = pct(H[k].rate);
        return `<div class="delta"><span>${label(k)}</span><span>${before}% → ${now}%</span><b>${now > before ? "+" : ""}${now - before} pts</b></div>`;
      })
      .join(
        "",
      )}<p class="fine">These reports can include some of the same sessions. Changes are in percentage points.</p>`;
  }

  function comparison() {
    const checks = H.check_last_change.detail;
    const targets = gaps
      .map((m) => {
        const h = H[m.habit];
        return `<div class="target"><div><b>${label(m.habit)}</b><span>${h.enough ? rate(m.habit) : "More data needed"} → ${goal(m)}</span></div>
      ${h.enough && m.need ? `<div class="meter"><i style="width:${h.rate * 100}%"></i><em style="left:${100 * m.need}%"></em></div>` : ""}
      <p>${h.enough ? evidence(m.habit) : `${h.n} clear cases so far. This habit needs at least 20 clear cases and 80% coverage.`}</p>${m.habit === "check_last_change" && h.x ? `<p>Of those checks, ${checks.passed} passed, ${checks.failed} failed and ${checks.unknown} had no clear result.</p>` : ""}</div>`;
      })
      .join("");
    return `<section id="compare" class="wrap split"><div><small>01 / Personal comparison</small>
    <h2>${level.next ? `Your path to <em>Level ${level.next.value}.</em>` : "You’ve reached Level 5."}</h2>
    <p>${focus ? `${focus === "say_what_you_need" ? "Try this opening for your next five tasks. Fill in the three blanks." : esc(H[focus].name) + ". Try it on five tasks."}` : level.next ? "Keep working as usual. Some habits still need more examples." : "Keep the habits that got you here. Review your evidence below."}</p>
    ${focus ? copyButton(habits[focus][3]) : ""}</div>
    <div>${targets}
    ${change()}<details><summary>How the five levels work</summary><p>These experimental levels describe patterns in your logs. An assistant may plan or run checks on its own. Work outside these logs is invisible.</p>
    <p>Level 1 is the starting point. Each level builds on the last.</p>${level.criteria.map((c) => `<p><b>Level ${c.level}</b> · ${esc(c.text)}</p>`).join("")}</details></div></section>`;
  }

  function evidenceList() {
    return ORDER.map((k) => {
      const h = H[k];
      return `<details id="habit-${k}"><summary>${label(k)} <span>${h.enough ? rate(k) : "Too few clear cases"}</span></summary>
      <p><b>${esc(h.d4)}</b> · ${h.n ? evidence(k) : "No clear cases in these logs."} ${h.u} unclear.</p>
      ${k === "check_last_change" && h.x ? `<p>Last check results · ${h.detail.passed} passed, ${h.detail.failed} failed, ${h.detail.unknown} unknown.</p>` : ""}
      <p>Try this next time</p>${copyButton(habits[k][3])}</details>`;
    }).join("");
  }

  function patterns() {
    const kinds = {
      rule: "Rule",
      saved_steps: "Reusable skill",
      automatic_check: "Automatic check",
      project_note: "Project note",
    };
    return (
      (D.setup || [])
        .map(
          (
            s,
            i,
          ) => `<details ${i === 0 ? "open" : ""}><summary><span class="kind">${kinds[s.kind] || "Suggestion"}</span>${esc(s.title)}</summary>
    <p>${esc(s.evidence)} · ${esc(s.where)}</p>${copyButton(s.prompt)}</details>`,
        )
        .join("") ||
      "<p>No repeated requests stand out yet. When you repeat a task, ask your assistant to save the steps and a test case as a skill.</p>"
    );
  }

  // Ribbon thickness is proportional to the number of classified conversations.
  // The labels carry exact counts even when the smallest ribbons are hard to see.
  const palette = [
    "#006554",
    "#5085ef",
    "#9258df",
    "#ed765e",
    "#ebb53a",
    "#31bfa4",
    "#c45a91",
    "#84984c",
    "#598fa7",
    "#987058",
    "#89868d",
    "#3884a3",
  ];
  const allUses = uses.families.flatMap((f) => f.uses).sort((a, b) => b.n - a.n);
  function mix(items, total) {
    const classified = items.reduce((n, u) => n + u.n, 0);
    if (!classified) return "<p>No clear use cases in these conversations.</p>";
    const scale = Math.min(180 / classified, 90 / items[0].n);
    const heights = items.map((u) => Math.max(40, u.n * scale + 10));
    const h = heights.reduce((a, b) => a + b, 0);
    let offset = 0;
    let start = (h - classified * scale) / 2;
    const paths = items.map((u, i) => {
      const w = u.n * scale,
        end = offset + (heights[i] - w) / 2,
        y = start;
      start += w;
      offset += heights[i];
      const color = palette[allUses.findIndex((x) => x.key === u.key) % palette.length];
      return `<path fill="${color}" d="M0 ${y} H36 C205 ${y} 174 ${end} 340 ${end} H360 v${w} H340 C174 ${end + w} 205 ${y + w} 36 ${y + w} H0Z"/>`;
    });
    return `<div class="flow"><div class="ribbons"><svg viewBox="0 0 360 ${h}" preserveAspectRatio="none" aria-hidden="true">${paths.join("")}</svg></div>
    <div>${items.map((u, i) => `<div class="use" style="height:${heights[i]}px"><span>${esc(u.name)}</span><b>${fmt(u.n)}</b></div>`).join("")}</div></div>
    <p class="fine">${fmt(classified)} of ${fmt(total)} conversations classified · ${fmt(total - classified)} unclear. Each conversation counts once, by its most likely use.</p>`;
  }

  function usage() {
    if (!uses.total) return "<p>No conversations with a clear request yet.</p>";
    return `<div id="filters"></div><div id="mix" aria-live="polite">${mix(allUses, uses.total)}</div><div id="tools"></div>`;
  }

  function useTitle(group, items) {
    const top = group.show && items[0]?.n > (items[1]?.n || 0) && items[0];
    const subject = group === uses ? "Your top use" : `Top use for ${esc(group.name)}`;
    return top ? `${subject} <em>· ${esc(top.name)}</em>` : "Your mix of work.";
  }
  const headline = strong
    ? habits[strong][1]
    : ready.length
      ? "Your habits are taking shape."
      : "Your first few sessions.";
  app.innerHTML = `<div class="dark"><header class="wrap"><b><i aria-hidden="true">✳</i> AI Fluency</b>
  <span>${sample ? "Example · Synthetic data" : "Private report"}${dates ? " · " + esc(dates) : ""}</span>
  ${sample ? `<a href="${SITE_URL}#start">Get my report ↗</a>` : '<button class="sh-open">Share recap ↗</button>'}</header>
  <div class="wrap hero"><div><small>${levelText} · ${fmt(data.sessions)} session${data.sessions===1?"":"s"} · ${data.tools.length} tool${data.tools.length===1?"":"s"}</small>
    <h1>${headline}</h1>
    <p>${strong ? evidence(strong) : "Your report looks for eight habits in your AI sessions."}
    ${focus ? `<br>${strong === "exact_fixes" && focus === "say_what_you_need" ? "Try bringing that detail to your first request." : evidence(focus)}` : ready.length ? "Explore what your logs captured." : "Each habit needs 20 clear examples before it counts."}</p>
    <a class="cta" href="#compare">${focus ? "See what to try next" : "See how levels work"} ↓</a><a class="secondary" href="#uses">Explore uses</a>
  </div>${dial()}</div>
  <div class="wrap key">${ready.map((k, i) => `<a href="#habit-${k}">${dot(i)} ${label(k)} <b>${rate(k)}</b></a>`).join("")}</div></div>
  ${comparison()}
  <div class="mint"><section id="uses" class="wrap"><small>02 / Your work with AI</small>
    <h2 id="useTitle">${useTitle(uses, allUses)}</h2>
    ${usage()}</section></div>
  <section class="wrap split"><div><small>03 / Repeated patterns</small><h2>What you can <em>save.</em></h2>
    <p>Review these suggestions before sharing them with an assistant. They can include details from your work.</p></div><div>${patterns()}</div></section>
  <section class="wrap split" id="evidence"><div><small>04 / Behind the numbers</small><h2>All eight habits.</h2>
    <p>These habits draw on the 4D framework. Rates use clear cases only. We leave a habit out of your level if fewer than 20 cases are clear or more than 20% are unclear.</p>
    ${runs ? `<p>In a typical run, AI took ${fmt(runs.usual)} steps between requests. The longest run took ${fmt(runs.longest)}.</p>` : ""}
    <p class="fine">${fmt(data.messages)} messages · ${fmt(data.projects)} projects · Scoring rules ${esc(D.scoring_version)}</p></div>
    <div>${evidenceList()}</div></section>
  <div class="dark"><section class="wrap split"><div><small>05 / Community comparison</small><h2>Where do you stand?</h2></div>
    <div><p>Compare your habits with people who chose to share. Small groups stay hidden. Until there’s enough data, you’ll see a personal comparison.</p>
    ${sample ? `<a class="cta" href="../compare/">Preview Compare ↗</a>` : ready.length ? '<button class="cta" id="cmpBtn">Compare with others ↗</button>' : "Gather more examples to compare."}</div></section></div>`;

  function renderGroups() {
    const tools = uses.by_tool || [],
      models = uses.by_model || [];
    if (!tools.length || !$("filters")) return;
    const groups = [...tools, ...models];
    const options = (list, offset) =>
      list.map((g, i) => `<option value="${offset + i}">${esc(g.name)} (${g.total})</option>`).join("");
    $("filters").innerHTML =
      `<select id="view" aria-label="Filter conversations by tool or model"><option value="">All conversations (${uses.total})</option>
      <optgroup label="Tools">${options(tools, 0)}</optgroup><optgroup label="Models">${options(models, tools.length)}</optgroup></select>`;
    $("view").onchange = () => {
      const g = groups[$("view").value];
      $("useTitle").innerHTML = useTitle(g || uses, g?.uses || allUses);
      $("mix").innerHTML = g ? mix(g.uses, g.total) : mix(allUses, uses.total);
    };
    const summary = (g) => {
      const leaders = g.uses.filter((u) => u.n === g.uses[0].n);
      const text =
        g.show && leaders.length === 1
          ? `${esc(leaders[0].name)} · ${leaders[0].n} of ${g.classified} classified`
          : g.show
            ? "Tied for first"
            : "Too little evidence for a top use";
      const strip = g.uses
        .map(
          (u) =>
            `<i style="background:${palette[allUses.findIndex((x) => x.key === u.key) % palette.length]};width:${(u.n / g.total) * 100}%"></i>`,
        )
        .join("");
      return `<button class="group" data-group="${groups.indexOf(g)}"><b>${esc(g.name)}</b><span class="strip" aria-hidden="true">${strip}</span><span>${text} ↗</span></button>`;
    };
    $("tools").onclick = (e) => {
      const button = e.target.closest("[data-group]");
      if (!button) return;
      $("view").value = button.dataset.group;
      $("view").onchange();
      $("view").focus({ preventScroll: true });
      $("useTitle").scrollIntoView();
    };
    const named = models.filter((g) => g.kind === "model");
    $("tools").innerHTML = `<h3>What you use each tool for</h3>${tools.map(summary).join("")}
    ${named.length ? `<h3>By model</h3>${named.map(summary).join("")}` : ""}
    <p class="fine">The gray portion is unclassified. A tool or model needs 10 conversations with at least 60% classified to show a top use. ${uses.models_recorded?.model || 0} of ${uses.total} conversations identified a single known model. The rest are grouped separately in the filter.</p>`;
  }
  renderGroups();

  app.addEventListener("click", async (e) => {
    const link = e.target.closest(".key a");
    if (link) $(link.hash.slice(1)).open = true;
    const b = e.target.closest(".copy");
    if (!b) return;
    const p = b.previousElementSibling;
    try {
      await navigator.clipboard.writeText(p.textContent);
      b.nextElementSibling.textContent = "Copied";
    } catch {
      const selection = window.getSelection();
      selection.selectAllChildren(p);
      b.nextElementSibling.textContent = "Text selected. Press Ctrl+C or ⌘C.";
    }
  });

  if (!sample) {
    const heads = [],
      stats = [],
      bullets = [];
    ready.slice(0, 3).forEach((k) => {
      const line = `${H[k].x} of ${H[k].n} ${habits[k][2]}.`;
      heads.push([label(k), line, line]);
      stats.push([rate(k), label(k)]);
      bullets.push(line);
    });
    if (!heads.length) heads.push(["My report", "I reviewed my AI sessions.", "I reviewed my AI sessions."]);
    if (!stats.length)
      stats.push(
        [fmt(D.data.messages), "messages measured"],
        [String((D.data.tools || []).length), "AI tools"],
      );
    const Sx = {
      eyebrow: "My AI report",
      tag: "From my own logs",
      url: SITE_URL,
      heads,
      stats: stats.slice(0, 3),
      body: () =>
        bullets
          .filter((_, i) => i !== cur)
          .map((b) => "• " + b)
          .join("\n"),
      cta: "Find your level in 2 minutes. Free, private, runs on your computer:",
      xTail: "Measured from my own AI logs. Find your level:",
    };
    const dlg = $("shDlg"),
      card = $("shCard"),
      pick = $("shPick"),
      txt = $("shText"),
      st = $("shSt"),
      prev = $("shPrev");
    let cur = 0;
    const postText = (i) => `${Sx.heads[i][1]}\n\n${Sx.body()}\n\n${Sx.cta} ${Sx.url}`;
    const links = () => {
      const head = Sx.heads[cur][1];
      $("shX1").href =
        "https://twitter.com/intent/tweet?text=" +
        encodeURIComponent(head + " " + Sx.xTail) +
        "&url=" +
        encodeURIComponent(Sx.url);
      $("shLi").href = "https://www.linkedin.com/sharing/share-offsite/?url=" + encodeURIComponent(Sx.url);
    };
    const draw = (i) => {
      cur = i;
      card.innerHTML = `<div class="ey"><span>${Sx.eyebrow}</span><span>${Sx.tag}</span></div><div class="hl">${Sx.heads[i][2]}</div><div class="sts">${Sx.stats.map((x) => `<div><b>${esc(x[0])}</b><span>${esc(x[1])}</span></div>`).join("")}</div><div class="ft"><span>Find your level, free and private →</span><b>${Sx.url.replace(/^https?:\/\//, "").replace(/\/$/, "")}</b></div>`;
      [...pick.children].forEach((b, j) => b.setAttribute("aria-pressed", j === i));
      txt.value = postText(i);
      links();
    };
    pick.innerHTML = Sx.heads
      .map((h, i) => `<button type="button" data-i="${i}">${esc(h[0])}</button>`)
      .join("");
    pick.addEventListener("click", (e) => {
      const b = e.target.closest("button");
      if (b) draw(+b.dataset.i);
    });
    const say = (m) => {
      st.textContent = m;
    };
    const copyTxt = async () => {
      try {
        await navigator.clipboard.writeText(txt.value);
        return true;
      } catch (_) {
        txt.select();
        return false;
      }
    };
    $("shCopy").addEventListener("click", async () =>
      say(
        (await copyTxt()) ? "Copied. Paste it anywhere." : "Press Ctrl+C or Cmd+C to copy the selected text.",
      ),
    );
    $("shLi").addEventListener("click", async () => {
      await copyTxt();
      say("Your post is copied. Paste it into LinkedIn.");
    });
    if (navigator.share) {
      $("shNative").hidden = false;
      $("shNative").addEventListener("click", async () => {
        try {
          await navigator.share({ title: Sx.heads[cur][1], text: txt.value });
        } catch (_) {}
      });
    }
    const open = () => {
      say("");
      draw(cur);
      dlg.showModal ? dlg.showModal() : dlg.setAttribute("open", "");
    };
    document.querySelectorAll(".sh-open").forEach((b) => b.addEventListener("click", open));
    $("shX").addEventListener("click", () => dlg.close());
    dlg.addEventListener("click", (e) => {
      if (e.target === dlg) dlg.close();
    });
    const fine = matchMedia("(hover: hover) and (pointer: fine) and (prefers-reduced-motion: no-preference)");
    prev.addEventListener(
      "pointermove",
      (e) => {
        if (!fine.matches) return;
        prev.classList.remove("idle");
        const r = prev.getBoundingClientRect(),
          u = (e.clientX - r.left) / r.width,
          v = (e.clientY - r.top) / r.height;
        card.style.setProperty("--ry", ((u - 0.5) * 14).toFixed(2) + "deg");
        card.style.setProperty("--rx", ((0.5 - v) * 12).toFixed(2) + "deg");
        card.style.setProperty("--mx", (u * 100).toFixed(0) + "%");
        card.style.setProperty("--my", (v * 100).toFixed(0) + "%");
      },
      { passive: true },
    );
    prev.addEventListener("pointerleave", () => {
      ["--rx", "--ry", "--mx", "--my"].forEach((p) => card.style.removeProperty(p));
      prev.classList.add("idle");
    });
    draw(0);
  }

  /* compare: show plain terms (what's shared, what isn't, what happens), then open the comparison page */
  if ($("cmpBtn")) {
    const dlg = $("dlg"),
      agree = $("agree"),
      send = $("send");
    const rec = D.bench || null;
    $("cmpBtn").addEventListener("click", () => {
      dlg.showModal ? dlg.showModal() : dlg.setAttribute("open", "");
    });
    agree.addEventListener("change", () => {
      send.disabled = !agree.checked || !rec;
    });
    send.addEventListener("click", () => {
      const b64 = btoa(unescape(encodeURIComponent(JSON.stringify(rec))))
        .replace(/\+/g, "-")
        .replace(/\//g, "_")
        .replace(/=+$/, "");
      dlg.close();
      window.open(COMPARE_URL + "#r=" + b64, "_blank", "noopener");
    });
  }
})();
