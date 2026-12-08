/* AI Fluency, zero-download private report.
   Reads the folders the person picks, keeps only session logs, and hands them to a Web
   Worker that runs the open-source engine (insight.py) in Pyodide. Nothing is sent over
   the network until the person presses the share button, and then only share_payload(). */
(function () {
  "use strict";
  const CFG = window.AIF_CONFIG;
  const $ = (id) => document.getElementById(id);

  // ---- Which files to keep, and where the engine expects them -------------------------
  const KEEP_EXT = /\.(jsonl|json|db|db-wal|db-shm|vscdb|vscdb-wal|vscdb-shm)$/i;
  const SKIP_DIR = /(^|\/)(node_modules|\.git|debug|file-history|shell-snapshots|plugins|todos|statsig|cache|Cache|CachedData|logs\/(?!transcript)|History|extensions|Crashpad|GPUCache|blob_storage|IndexedDB|Local Storage|Session Storage|Service Worker)(\/|$)/;
  const MAX_FILE = 600 * 1024 * 1024;

  // Maps a picked path ("<picked folder>/rest/of/path") to a path under the engine's home
  // directory, using each tool's standard (Linux-style) location. Returns null to skip.
  function mapPath(rel) {
    rel = rel.replace(/\\/g, "/").replace(/^\/+/, "");
    const parts = rel.split("/");
    const top = parts[0];
    const rest = parts.slice(1).join("/");
    const name = parts[parts.length - 1];
    if (!KEEP_EXT.test(name) || SKIP_DIR.test(rel)) return null;
    if (parts.length === 1) return ".claude/projects/dropped/" + name;

    if (top === ".claude") {
      return /^(projects|sessions|insight-archive)\//.test(rest) ? ".claude/" + rest : null;
    }
    if (top === "projects" || top === "insight-archive") return ".claude/" + rel;
    if (top === ".codex") return /^(sessions|archived_sessions)\//.test(rest) ? ".codex/" + rest : null;
    if (top === "sessions" || top === "archived_sessions") {
      return /(^|\/)rollout-[^/]*\.jsonl$/.test(rest) ? ".codex/" + rel : ".claude/" + rel;
    }
    if (top === "local-agent-mode-sessions") return ".config/Claude/" + rel;
    if (top === "Claude") return /^local-agent-mode-sessions\//.test(rest) ? ".config/Claude/" + rest : null;
    if (top === "Cursor" || top === "User") {
      const sub = top === "Cursor" ? rest : "User/" + rest;
      if (/^User\/globalStorage\/state\.vscdb(-wal|-shm)?$/.test(sub)) return ".config/Cursor/" + sub;
      if (/^User\/workspaceStorage\/[^/]+\/(state\.vscdb(-wal|-shm)?|workspace\.json)$/.test(sub)) return ".config/Cursor/" + sub;
      return null;
    }
    if (top === ".gemini") return /^antigravity/.test(rest) ? ".gemini/" + rest : null;
    if (/^antigravity/.test(top)) return ".gemini/" + rel;
    if (top === ".fx") return ".fx/" + rest;
    // Anything else: treat its .jsonl files as Claude Code project logs.
    return /\.jsonl$/i.test(name) ? ".claude/projects/" + rel : null;
  }

  function toolOf(dest) {
    if (dest.startsWith(".claude/")) return "Claude Code";
    if (dest.startsWith(".config/Claude/")) return "Claude desktop";
    if (dest.startsWith(".codex/")) return "Codex";
    if (dest.startsWith(".config/Cursor/")) return "Cursor";
    if (dest.startsWith(".gemini/")) return "Antigravity";
    if (dest.startsWith(".fx/")) return "Vercel fx";
    return "Other";
  }

  // ---- Collected files ------------------------------------------------------------------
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
    $("run").disabled = collected.size === 0;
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
    if (SKIP_DIR.test(path + "/")) return Promise.resolve();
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
  let worker = null, reportHtml = null, share = null;

  $("run").addEventListener("click", () => {
    $("run").disabled = true;
    const status = $("status");
    status.className = "status";
    status.textContent = "Starting…";
    if (!worker) worker = new Worker("engine/worker.js");
    worker.onmessage = (ev) => {
      const m = ev.data;
      if (m.type === "progress") { status.textContent = m.text; return; }
      $("run").disabled = false;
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
    worker.postMessage({ type: "run", pyodideBase: CFG.PYODIDE_BASE, files });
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

  function pct(values, v) {
    if (!values || !values.length) return null;
    const below = values.filter((x) => x < v).length, equal = values.filter((x) => x === v).length;
    return Math.round(((below + equal / 2) / values.length) * 100);
  }

  function ordinal(n) {
    const t = n % 100, o = n % 10;
    return n + (t >= 11 && t <= 13 ? "th" : o === 1 ? "st" : o === 2 ? "nd" : o === 3 ? "rd" : "th");
  }

  function renderRank(stats) {
    const el = $("rank"); el.hidden = false; el.innerHTML = "";
    const n = stats.n || 0, need = CFG.MIN_BUILDERS_FOR_RANKING;
    const head = document.createElement("div"); head.className = "rank-head";
    if (n < need) {
      head.innerHTML = '<div class="mono-label">You\'re in</div><div class="rank-big"></div><p style="margin-top:8px;font-size:14px;color:var(--ink-2)"></p>';
      head.querySelector(".rank-big").textContent = "Builder #" + n;
      head.querySelector("p").textContent = "Rankings switch on at " + need + " builders, so they mean something. " + (need - n) + " to go. Share this page with someone who uses AI every day, and check back soon.";
      el.append(head); return;
    }
    const p = pct(stats.scores, share.score);
    head.innerHTML = '<div class="mono-label">Your overall score</div><div class="rank-big"></div><p style="margin-top:8px;font-size:14px;color:var(--ink-2)"></p>';
    head.querySelector(".rank-big").textContent = p >= 50 ? "Top " + Math.max(1, 100 - p) + "%" : ordinal(p) + " percentile";
    head.querySelector("p").textContent = "You scored " + share.score + ", higher than " + p + "% of " + n + " builders.";
    el.append(head);
    for (const [dim, v] of Object.entries(share.dimensions)) {
      const dp = pct((stats.dimensions || {})[dim], v);
      if (dp === null) continue;
      const row = document.createElement("div"); row.className = "rank-row";
      row.innerHTML = '<span></span><span class="bar"><i></i></span><span class="mono-label"></span>';
      row.children[0].textContent = dim;
      row.querySelector("i").style.width = dp + "%";
      row.children[2].textContent = ordinal(dp);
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
      const stats = await res.json();
      st.textContent = "Shared. Thank you for adding to the benchmark.";
      renderRank(stats); loadSnapshot(stats);
    } catch (e) {
      $("share").disabled = false;
      st.textContent = "Couldn't reach the benchmark. Nothing else was sent. " + e.message;
    }
  });

  // ---- Hero snapshot (public aggregate, sends nothing about you) -------------------------
  function median(a) { if (!a || !a.length) return null; const s = [...a].sort((x, y) => x - y); return s[Math.floor(s.length / 2)]; }
  function loadSnapshot(stats) {
    const n = stats.n || 0, need = CFG.MIN_BUILDERS_FOR_RANKING;
    $("snap-n").textContent = n;
    $("snap-need").textContent = n >= need ? "✓" : need - n;
    $("snap-meter").style.width = Math.min(100, (n / need) * 100) + "%";
    if (n >= need) {
      const s = [...stats.scores].sort((x, y) => x - y);
      $("snap-median").textContent = median(s);
      $("snap-top").textContent = s[Math.floor(s.length * 0.9)] + "+";
      $("snap-note").textContent = "Live numbers from everyone who has shared so far.";
    } else {
      $("snap-note").textContent = n + " of " + need + " builders so far. Rankings switch on at " + need + ".";
    }
  }
  if (CFG.COMPARE_URL) {
    fetch(CFG.COMPARE_URL.replace(/\/$/, "") + "/stats", { credentials: "omit", referrerPolicy: "no-referrer" })
      .then((r) => (r.ok ? r.json() : null)).then((s) => s && loadSnapshot(s)).catch(() => {});
  }
})();
