/* AI Fluency, zero-download private report.
   Reads the folders the person picks, keeps only session logs, and hands them to a Web
   Worker that runs the open-source engine (insight.py) in Pyodide. Building the report sends
   nothing about you. Only if the person chooses to share: a GitHub or Google sign-in, Cloudflare's
   person check, and then the scores from share_payload(). */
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

  // ---- Compare: sign-in, person check and share, only if you choose to --------------------
  $("toggle-payload").addEventListener("click", () => {
    const p = $("payload"); p.hidden = !p.hidden;
    $("toggle-payload").textContent = p.hidden ? "Show the exact scores sent" : "Hide the scores";
  });

  // ---- Sign in with GitHub or Google, share once, see your rank -------------------------------------
  // The session token lives in this tab's memory only. Nothing is saved on your computer.
  const API = (CFG.COMPARE_URL || "").replace(/\/$/, "");
  const { percentile } = window.AIF_RANK;
  let session = null, humanToken = null, humanWidget = null;
  const st = (t) => { $("share-status").textContent = t; };

  function b64url(bytes) {
    let s = ""; for (const b of new Uint8Array(bytes)) s += String.fromCharCode(b);
    return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  }
  async function sha256b64(text) { return b64url(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text))); }
  function api(path, init = {}) {
    const headers = { ...(init.headers || {}) };
    if (session) headers.Authorization = "Bearer " + session.token;
    if (init.body) headers["Content-Type"] = "application/json";
    return fetch(API + path, { ...init, headers, credentials: "omit", referrerPolicy: "no-referrer", cache: "no-store" });
  }

  // Sign-in in a popup (provider: "github" or "google"). The popup's last page hands back a
  // one-use ticket, which only this tab can redeem, because only this tab knows the secret
  // behind `challenge`.
  async function signIn(provider) {
    const verifier = b64url(crypto.getRandomValues(new Uint8Array(32)));
    const challenge = await sha256b64(verifier);
    const popup = window.open(API + "/auth/start?provider=" + provider + "&challenge=" + challenge + "&origin=" + encodeURIComponent(location.origin),
      "aif-signin", "width=520,height=700");
    if (!popup) throw new Error("Allow pop-ups for this page, then try again.");
    const apiOrigin = new URL(API).origin;
    const ticket = await new Promise((resolve, reject) => {
      const done = () => { removeEventListener("message", onMsg); clearInterval(timer); };
      const onMsg = (e) => {
        if (e.origin !== apiOrigin || e.source !== popup || !e.data || e.data.type !== "aif-signin") return;
        done(); e.data.ticket ? resolve(e.data.ticket) : reject(new Error(e.data.error || "Sign-in failed."));
      };
      const timer = setInterval(() => { if (popup.closed) { done(); reject(new Error("The sign-in window was closed.")); } }, 400);
      addEventListener("message", onMsg);
    });
    const res = await api("/auth/redeem", { method: "POST", body: JSON.stringify({ ticket, verifier }) });
    if (!res.ok) throw new Error("Sign-in didn't finish (" + res.status + ").");
    session = await res.json();
    return session.account;
  }

  // Cloudflare's "are you a person" check, loaded only when you're about to share.
  function loadHumanCheck() {
    if (!CFG.TURNSTILE_SITEKEY) return Promise.resolve("not-configured");
    return new Promise((resolve, reject) => {
      // Only one check may live in #human: drop an old one before drawing a new one.
      const render = () => { dropHumanCheck(); humanWidget = window.turnstile.render("#human", { sitekey: CFG.TURNSTILE_SITEKEY, action: "share",
        callback: (t) => { humanToken = t; $("share").disabled = false; resolve(t); }, "error-callback": () => reject(new Error("The person check failed. Try again.")) }); };
      if (window.turnstile) return render();
      const s = document.createElement("script");
      s.src = "https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit";
      s.async = true; s.onload = render; s.onerror = () => reject(new Error("Couldn't load the person check."));
      document.head.append(s);
    });
  }

  // The two sign-in buttons move together. `again` relabels them (e.g. "Check again").
  const SIGNIN = { github: "Sign in with GitHub", google: "Sign in with Google" };
  function signinButtons(show, again) {
    for (const p of Object.keys(SIGNIN)) {
      const b = $("signin-" + p);
      b.hidden = !show; b.disabled = false;
      b.textContent = again ? again + " (" + (p === "github" ? "GitHub" : "Google") + ")" : SIGNIN[p];
    }
  }

  function showAccount(acc) {
    const who = "Signed in as " + acc.login + ". ";
    const waitAgain = (text) => { signinButtons(true, "Check again"); st(who + text); };
    signinButtons(false);
    if (acc.status === "blocked") return st(who + "This account can't share.");
    // Already counted (even if the account rejoined and waits for approval): show the rank.
    if (acc.shared) { st(who + "Your scores are counted. Your rank stays unlocked."); return loadRank(); }
    if (acc.status === "pending") return waitAgain("Your account is on the waiting list. You'll be able to share once it's approved.");
    if (acc.status === "too_new") return waitAgain("GitHub accounts need to be at least 180 days old to share." + (acc.oldEnoughFrom ? " Yours can from the week of " + acc.oldEnoughFrom + "." : ""));
    st(who + "Confirm you're a person, then share.");
    $("human").hidden = false; $("share").hidden = false; $("share").disabled = true;
    loadHumanCheck().then((t) => { if (t === "not-configured") $("share").disabled = false; }).catch((e) => st(e.message));
  }

  function dropHumanCheck() {
    if (humanWidget !== null && window.turnstile) { try { window.turnstile.remove(humanWidget); } catch (e) { /* already gone */ } }
    humanWidget = null; humanToken = null;
  }

  // Sessions last an hour. When one runs out, bring the sign-in button back.
  function signedOut() {
    session = null; dropHumanCheck();
    $("share").hidden = true; $("human").hidden = true;
    signinButtons(true, "Sign in again");
    st("Your sign-in ran out. Sign in again to continue.");
  }

  async function loadRank() {
    const res = await api("/rank-data");
    if (res.status === 401) return signedOut();
    if (!res.ok) return st("Couldn't load the rankings (" + res.status + ").");
    renderRank(await res.json());
  }

  function ordinal(n) {
    const t = n % 100, o = n % 10;
    return n + (t >= 11 && t <= 13 ? "th" : o === 1 ? "st" : o === 2 ? "nd" : o === 3 ? "rd" : "th");
  }

  // The rank is worked out here, in your browser, from the release's noisy score bands.
  function renderRank(d) {
    const el = $("rank"); el.hidden = false; el.innerHTML = "";
    const head = document.createElement("div"); head.className = "rank-head";
    head.innerHTML = '<div class="mono-label"></div><div class="rank-big"></div><p style="margin-top:8px;font-size:14px;color:var(--ink-2)"></p>';
    const [label, big, note] = [head.querySelector(".mono-label"), head.querySelector(".rank-big"), head.querySelector("p")];
    el.append(head);
    if (!d.overall) {
      label.textContent = "You're in";
      big.textContent = "Ranking soon";
      note.textContent = "A ranking is made once " + d.min_n + " accounts are waiting (shares wait up to 12 full weeks after the week they're made). Next check: " + d.next_check + ". Sign in again then to see your rank.";
      signinButtons(true, "Sign in again");
      return;
    }
    const p = percentile(d.overall.bands, d.overall.n, share.score);
    label.textContent = "Your overall score";
    big.textContent = "Ahead of about " + p + " in 100";
    note.textContent = "Compared with " + d.overall.n + " accounts (ranking of " + d.overall.week + "). Each share goes into one ranking at most: the first that fills while it waits (up to 12 full weeks after the week it was made), or none. Random noise is added to the counts, so this is approximate.";
    if (!d.habits) {
      const row = document.createElement("p"); row.className = "rank-row"; row.style.display = "block";
      row.textContent = "Habit-by-habit ranks unlock at " + d.habit_min + " accounts.";
      el.append(row); return;
    }
    for (const [dim, v] of Object.entries(share.dimensions)) {
      const bands = d.habits.dims[dim];
      if (!bands) continue;
      const dp = percentile(bands, d.habits.n, v);
      const row = document.createElement("div"); row.className = "rank-row";
      row.innerHTML = '<span></span><span class="bar"><i></i></span><span class="mono-label"></span>';
      row.children[0].textContent = dim;
      row.querySelector("i").style.width = dp + "%";
      row.children[2].textContent = "~" + ordinal(dp);
      el.append(row);
    }
  }

  for (const provider of Object.keys(SIGNIN)) {
    $("signin-" + provider).addEventListener("click", async () => {
      if (!share) return;
      if (!API) return st("Comparisons aren't switched on yet. Nothing was sent.");
      for (const p of Object.keys(SIGNIN)) $("signin-" + p).disabled = true;
      st("Opening " + (provider === "github" ? "GitHub" : "Google") + "…");
      try { showAccount(await signIn(provider)); }
      catch (e) { st(e.message); for (const p of Object.keys(SIGNIN)) $("signin-" + p).disabled = false; }
    });
  }

  // Sends your scores, with your sign-in pass and the person check.
  $("share").addEventListener("click", async () => {
    if (!share || !session) return;
    $("share").disabled = true; st("Sending your scores…");
    try {
      const res = await api("/submit", { method: "POST", body: JSON.stringify({ record: share, turnstile: humanToken }) });
      const out = await res.json().catch(() => ({}));
      if (res.status === 401) return signedOut();
      if (!res.ok) throw new Error(out.error || "The benchmark answered " + res.status);
      $("share").hidden = true; $("human").hidden = true;
      st(out.already ? "Your scores were already counted, so nothing new was added." : "Shared. Thank you for adding to the benchmark.");
      loadRank();
    } catch (e) {
      st("Not shared: " + e.message);
      humanToken = null; $("share").disabled = true; if (window.turnstile && humanWidget !== null) window.turnstile.reset(humanWidget);
    }
  });

  // ---- Hero box: public facts only (size of the last ranking, next update) ---------------
  function loadSnapshot(s) {
    $("snap-n").textContent = s.last_release ? s.last_release.n : "…";
    $("snap-need").textContent = s.min_n;
    $("snap-next").textContent = s.next_check ? s.next_check.slice(5) : "…";
  }
  if (API) {
    fetch(API + "/stats", { credentials: "omit", referrerPolicy: "no-referrer" })
      .then((r) => (r.ok ? r.json() : null)).then((s) => s && loadSnapshot(s)).catch(() => {});
  }
})();
