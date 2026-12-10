/* AI Fluency, zero-download private report.
   Reads the folders the person picks, keeps only session logs, and hands them to a Web
   Worker that runs the open-source engine (insight.py) in Pyodide. Nothing is sent over
   the network until the person presses the share button, and then only share_payload(). */
(function () {
  "use strict";
  const CFG = window.AIF_CONFIG;
  const $ = (id) => document.getElementById(id);

  // Which files to keep, and where the engine expects them, live in paths.js.
  const { KEEP_EXT, MAX_FILE, mapPath, toolOf, skipDir } = window.AIF_PATHS;

  const collected = new Map(); // dest path -> File
  const groups = new Map();    // picked folder label -> {files, bytes, tools:Set}

  function addFile(rel, file, label) {
    if (file.size > MAX_FILE) return;
    const dest = mapPath(rel);
    if (!dest) return;
    collected.set(dest, file);
    const g = groups.get(label) || { files: 0, bytes: 0, tools: new Set() };
    g.files++; g.bytes += file.size; g.tools.add(toolOf(dest));
    groups.set(label, g);
  }

  function fmtBytes(n) {
    if (n > 1e9) return (n / 1e9).toFixed(1) + " GB";
    if (n > 1e6) return (n / 1e6).toFixed(0) + " MB";
    return Math.max(1, Math.round(n / 1e3)) + " KB";
  }

  function renderAdded(emptyLabel) {
    const ul = $("added");
    ul.innerHTML = "";
    for (const [label, g] of groups) {
      const li = document.createElement("li");
      const a = document.createElement("span");
      a.textContent = label + "  ·  " + [...g.tools].join(", ");
      const b = document.createElement("span");
      b.className = "mono-label";
      b.textContent = g.files + " log files · " + fmtBytes(g.bytes);
      li.append(a, b);
      ul.append(li);
    }
    if (emptyLabel) {
      const li = document.createElement("li");
      li.textContent = "Nothing usable found in “" + emptyLabel + "”. Check it's one of the folders listed above.";
      li.style.color = "var(--warn)";
      ul.append(li);
    }
    $("run").disabled = building || collected.size === 0;
    let total = 0; for (const f of collected.values()) total += f.size;
    $("status").className = "status";
    $("status").textContent = collected.size
      ? collected.size + " files ready" + (total > 1.5e9 ? " · large history, building may take a few minutes" : "")
      : "";
  }

  // Folder picker
  $("pick").addEventListener("click", () => $("picker").click());
  $("picker").addEventListener("change", (e) => {
    const files = [...e.target.files];
    if (!files.length) return;
    const label = (files[0].webkitRelativePath || files[0].name).split("/")[0];
    const before = collected.size;
    for (const f of files) addFile(f.webkitRelativePath || f.name, f, label);
    renderAdded(collected.size === before ? label : null);
    e.target.value = "";
  });

  // Drag and drop (folders included)
  const drop = $("drop");
  drop.addEventListener("dragover", (e) => { e.preventDefault(); drop.classList.add("over"); });
  drop.addEventListener("dragleave", () => drop.classList.remove("over"));
  drop.addEventListener("drop", async (e) => {
    e.preventDefault(); drop.classList.remove("over");
    const entries = [...e.dataTransfer.items].map((it) => it.webkitGetAsEntry && it.webkitGetAsEntry()).filter(Boolean);
    for (const entry of entries) {
      const before = collected.size;
      $("status").textContent = "Looking through " + entry.name + "…";
      await walk(entry, "", entry.name);
      renderAdded(collected.size === before ? entry.name : null);
    }
  });

  function walk(entry, prefix, label) {
    const path = prefix ? prefix + "/" + entry.name : entry.name;
    if (entry.isFile) {
      if (!KEEP_EXT.test(entry.name)) return Promise.resolve();
      return new Promise((res) => entry.file((f) => { addFile(path, f, label); res(); }, () => res()));
    }
    if (skipDir(path)) return Promise.resolve();
    const reader = entry.createReader();
    return new Promise((res) => {
      const all = [];
      const read = () => reader.readEntries(async (batch) => {
        if (!batch.length) { for (const c of all) await walk(c, path, label); res(); return; }
        all.push(...batch); read();
      }, () => res());
      read();
    });
  }

  // Copy buttons
  document.querySelectorAll("[data-copy]").forEach((b) => b.addEventListener("click", async () => {
    try { await navigator.clipboard.writeText(b.dataset.copy); b.textContent = "copied"; }
    catch (e) { b.textContent = "select it"; }
    setTimeout(() => (b.textContent = "copy"), 1500);
  }));

  // ---- Build the report -------------------------------------------------------------------
  let worker = null, reportHtml = null, share = null, building = false;

  $("run").addEventListener("click", () => {
    if (building) return;
    building = true;
    $("run").disabled = true;
    const status = $("status");
    status.className = "status";
    status.textContent = "Starting…";
    if (!worker) worker = new Worker("engine/worker.js");
    worker.onmessage = (ev) => {
      const m = ev.data;
      if (m.type === "progress") { status.textContent = m.text; return; }
      building = false;
      $("run").disabled = collected.size === 0;
      if (!m.result.ok) {
        status.className = "status err";
        status.textContent = "Couldn't build a report. " + (m.result.log || "").split("\n").filter(Boolean).slice(-3).join("\n");
        return;
      }
      status.textContent = "Done. Your report is below.";
      reportHtml = m.result.html; share = m.result.share;
      $("report").srcdoc = reportHtml;
      $("payload").textContent = JSON.stringify(share, null, 2);
      $("report-block").hidden = false;
      $("compare-block").hidden = false;
      $("report-block").scrollIntoView({ behavior: "smooth" });
    };
    const files = [...collected].map(([path, file]) => ({ path, file }));
    worker.postMessage({ type: "run", files });
  });

  function reportBlobUrl() { return URL.createObjectURL(new Blob([reportHtml], { type: "text/html" })); }
  $("open-full").addEventListener("click", () => window.open(reportBlobUrl(), "_blank", "noopener"));
  $("save").addEventListener("click", () => {
    const a = document.createElement("a");
    a.href = reportBlobUrl(); a.download = "my-ai-fluency-report.html"; a.click();
  });

  // ---- Compare (the only network call that carries anything about you) ---------------------
  $("toggle-payload").addEventListener("click", () => {
    const p = $("payload"); p.hidden = !p.hidden;
    $("toggle-payload").textContent = p.hidden ? "Show the exact data" : "Hide the data";
  });

  // The service publishes frozen weekly releases of merged score bins ({lo, hi, count}),
  // never individual scores. Your rank is worked out here, in your browser.
  function pctFromBins(bins, v) {
    if (!bins || !bins.length) return null;
    const n = bins.reduce((a, b) => a + b.count, 0);
    let below = 0;
    for (const b of bins) {
      if (v > b.hi) below += b.count;
      else if (v >= b.lo) { below += b.count / 2; break; }
    }
    return Math.round((below / n) * 100);
  }

  function ordinal(n) {
    const t = n % 100, o = n % 10;
    return n + (t >= 11 && t <= 13 ? "th" : o === 1 ? "st" : o === 2 ? "nd" : o === 3 ? "rd" : "th");
  }

  function renderRank(rel) {
    const el = $("rank"); el.hidden = false; el.innerHTML = "";
    const head = document.createElement("div"); head.className = "rank-head";
    if (!rel.ready) {
      head.innerHTML = '<div class="mono-label">You\'re counted</div><div class="rank-big"></div><p style="margin-top:8px;font-size:14px;color:var(--ink-2)"></p>';
      head.querySelector(".rank-big").textContent = roughCount(rel.n) + " of " + rel.min_n;
      head.querySelector("p").textContent = "Rankings start once " + rel.min_n + " people have shared, and then update once a week. Your scores are in the next update. Check back then.";
      el.append(head); return;
    }
    const p = pctFromBins(rel.score, share.score);
    head.innerHTML = '<div class="mono-label">Your overall score</div><div class="rank-big"></div><p style="margin-top:8px;font-size:14px;color:var(--ink-2)"></p>';
    head.querySelector(".rank-big").textContent = "About the " + ordinal(p) + " percentile";
    head.querySelector("p").textContent = "Compared with " + rel.n + " people in the " + rel.week + " release. Your own scores join a later update. Ranges are grouped, so this is approximate.";
    el.append(head);
    for (const [dim, v] of Object.entries(share.dimensions)) {
      const dp = pctFromBins((rel.dimensions || {})[dim], v);
      if (dp === null) continue;
      const row = document.createElement("div"); row.className = "rank-row";
      row.innerHTML = '<span></span><span class="bar"><i></i></span><span class="mono-label"></span>';
      row.children[0].textContent = dim;
      row.querySelector("i").style.width = dp + "%";
      row.children[2].textContent = "~" + ordinal(dp);
      el.append(row);
    }
  }

  $("share").addEventListener("click", async () => {
    const st = $("share-status");
    if (!share) return;
    if (!CFG.COMPARE_URL) {
      st.textContent = "Comparisons aren't switched on yet. Nothing was sent.";
      return;
    }
    $("share").disabled = true; st.textContent = "Sending your scores…";
    try {
      const res = await fetch(CFG.COMPARE_URL.replace(/\/$/, "") + "/submit", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(share), credentials: "omit", referrerPolicy: "no-referrer",
      });
      if (!res.ok) throw new Error("The benchmark answered " + res.status);
      const out = await res.json();
      st.textContent = "Shared. Thank you for adding to the benchmark.";
      renderRank(out.release); loadSnapshot(out.release);
    } catch (e) {
      $("share").disabled = false;
      st.textContent = "Couldn't reach the benchmark. Nothing else was sent. " + e.message;
    }
  });

  // ---- Hero snapshot (public aggregate, sends nothing about you) -------------------------
  // Before the first release the service only gives a count rounded down to 10.
  function roughCount(n) { return n >= 10 ? n + "+" : "Under 10"; }
  // The published range that holds the top 10%, or null if the bins are too coarse to say.
  function topTenRange(bins) {
    const n = bins.reduce((a, b) => a + b.count, 0);
    let acc = 0;
    for (let i = bins.length - 1; i >= 0; i--) {
      acc += bins[i].count;
      if (acc >= n * 0.1) return bins[i].lo > 0 ? bins[i].lo + "–100" : null;
    }
    return null;
  }
  function binMedian(bins) {
    const n = bins.reduce((a, b) => a + b.count, 0);
    let acc = 0;
    for (const b of bins) { acc += b.count; if (acc >= n / 2) return b.lo + "–" + b.hi; }
    return null;
  }
  function loadSnapshot(rel) {
    const n = rel.n || 0, need = rel.min_n || CFG.MIN_BUILDERS_FOR_RANKING;
    $("snap-n").textContent = rel.ready ? n : roughCount(n);
    $("snap-need").textContent = rel.ready ? "Live" : need;
    $("snap-meter").style.width = Math.min(100, (n / need) * 100) + "%";
    if (rel.ready) {
      $("snap-median").textContent = binMedian(rel.score);
      $("snap-top").textContent = topTenRange(rel.score) || "—";
      $("snap-note").textContent = "From the " + rel.week + " release. Updates weekly, once " + need + " new people have shared.";
    } else {
      $("snap-note").textContent = roughCount(n) + " of " + need + " so far. Rankings start once " + need + " people have shared.";
    }
  }
  if (CFG.COMPARE_URL) {
    fetch(CFG.COMPARE_URL.replace(/\/$/, "") + "/stats", { credentials: "omit", referrerPolicy: "no-referrer" })
      .then((r) => (r.ok ? r.json() : null)).then((s) => s && loadSnapshot(s)).catch(() => {});
  }
})();
