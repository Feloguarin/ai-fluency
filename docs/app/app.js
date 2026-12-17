/* AI Fluency, zero-download private report.
   Reads the folders the person picks, keeps only session logs, and hands them to a Web
   Worker that runs the open-source engine (insight.py) in Pyodide. Building the report sends
   nothing about you. Comparing with others starts from the report's own Compare me button. */
(function () {
  "use strict";
  const CFG = window.AIF_CONFIG;
  const $ = (id) => document.getElementById(id);

  // Which files to keep, and where the engine expects them, live in paths.js.
  const { KEEP_EXT, MAX_FILE, mapPath, toolOf, skipDir } = window.AIF_PATHS;

  const collected = new Map(); // dest path -> File
  const labels = new Map(); // dest path -> most recent folder label
  let accepted = 0;

  function addFile(rel, file, label) {
    if (file.size > MAX_FILE) return;
    const dest = mapPath(rel);
    if (!dest) return;
    collected.set(dest, file);
    labels.set(dest, label);
    accepted++;
  }

  function fmtBytes(n) {
    if (n > 1e9) return (n / 1e9).toFixed(1) + " GB";
    if (n > 1e6) return (n / 1e6).toFixed(0) + " MB";
    return Math.max(1, Math.round(n / 1e3)) + " KB";
  }

  function renderAdded(emptyLabel) {
    const ul = $("added");
    ul.innerHTML = "";
    const groups = new Map();
    for (const [dest, file] of collected) {
      const label = labels.get(dest);
      const g = groups.get(label) || { files: 0, bytes: 0, tools: new Set() };
      g.files++; g.bytes += file.size; g.tools.add(toolOf(dest));
      groups.set(label, g);
    }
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
    const before = accepted;
    for (const f of files) addFile(f.webkitRelativePath || f.name, f, label);
    renderAdded(accepted === before ? label : null);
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
      const before = accepted;
      $("status").textContent = "Looking through " + entry.name + "…";
      await walk(entry, "", entry.name);
      renderAdded(accepted === before ? entry.name : null);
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
  let reportHtml = null, building = false;

  $("run").addEventListener("click", () => {
    if (building) return;
    building = true;
    $("run").disabled = true;
    const status = $("status");
    status.className = "status";
    status.textContent = "Starting…";
    // Revalidate the engine and isolate log data on every run.
    const worker = new Worker("engine/worker.js");
    worker.onmessage = (ev) => {
      const m = ev.data;
      if (m.type === "progress") { status.textContent = m.text; return; }
      worker.terminate();
      building = false;
      $("run").disabled = collected.size === 0;
      if (!m.result.ok) {
        status.className = "status err";
        status.textContent = "Couldn't build a report. " + (m.result.log || "").split("\n").filter(Boolean).slice(-3).join("\n");
        return;
      }
      status.textContent = "Done. Your report is below.";
      reportHtml = m.result.html;
      $("report").srcdoc = reportHtml;
      $("report-block").hidden = false;
      $("report-block").scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth" });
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
})();
