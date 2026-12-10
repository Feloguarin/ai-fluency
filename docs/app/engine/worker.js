/* Runs the AI Fluency engine (insight.py) inside Pyodide, in a Web Worker in the
   person's own browser tab. Files are written to Pyodide's in-memory filesystem only.

   Network: this worker can fetch only (1) the Pyodide files below, from one pinned version,
   each checked against a SHA-256 hash written here, and (2) insight.py and runner.py from
   this site. Any other request is refused. If a CDN file has been changed, it is refused too,
   so a tampered copy of Pyodide can never run next to your logs. */
const PYODIDE_BASE = "https://cdn.jsdelivr.net/pyodide/v0.27.7/full/";
const PINNED = {
  "pyodide.js": "b4cb23a53aba19c221659b9fb40a2f18281d685691dc06647fb0afd0681baf98",
  "pyodide.asm.js": "6b4c90de5b7172873f04f21884d0e9d2274e305fe32116558fe3e4fbe3618d51",
  "pyodide.asm.wasm": "a50dd1843f805a0b7c45b61037ee0d7b26dfe85efe0e18ef95a34ad24e401f5f",
  "python_stdlib.zip": "16611534726e5d8ac2bd8f926410b2dcb8d6f49aa24913463533b457a2115c16",
  // The lock file lists a SHA-256 for every package, so pinning it pins sqlite3 as well.
  "pyodide-lock.json": "9c45b916001a750f4102fc287494f3eab215909c7535c626a20db80fd6333e2c",
};
const ENGINE_FILES = ["insight.py", "runner.py"];

const realFetch = self.fetch.bind(self);
const realImportScripts = self.importScripts.bind(self);
const verifiedScripts = {};   // CDN url -> blob: url of the checked copy
const checked = {};           // pinned file name -> {buf, headers}, filled before Pyodide starts
let lockHashes = {};          // package file name -> sha256, read from the checked lock file

async function sha256(buf) {
  const d = new Uint8Array(await crypto.subtle.digest("SHA-256", buf));
  return Array.from(d, (b) => b.toString(16).padStart(2, "0")).join("");
}

async function guardedFetch(input) {
  // Pyodide passes strings, URL objects or Requests.
  const url = new URL(input instanceof Request ? input.url : String(input), self.location.href);
  if (url.origin === self.location.origin && ENGINE_FILES.some((f) => url.pathname.endsWith("/engine/" + f))) {
    return realFetch(url.href, { cache: "no-cache", credentials: "omit" });
  }
  if (!url.href.startsWith(PYODIDE_BASE)) throw new Error("Blocked a network request to " + url.origin);
  const name = url.href.slice(PYODIDE_BASE.length);
  if (checked[name]) return new Response(checked[name].buf.slice(0), { headers: checked[name].headers });
  const want = PINNED[name] || lockHashes[name];
  if (!want) throw new Error("Blocked an unexpected file: " + name);
  const { buf, headers } = await fetchChecked(name, want);
  return new Response(buf, { headers });
}

async function fetchChecked(name, want) {
  const res = await realFetch(PYODIDE_BASE + name, { credentials: "omit", referrerPolicy: "no-referrer" });
  if (!res.ok) throw new Error("Could not load " + name + " (" + res.status + ")");
  const buf = await res.arrayBuffer();
  if ((await sha256(buf)) !== want) throw new Error("Refused " + name + ": it doesn't match the pinned version");
  return { buf, headers: res.headers };
}

// Check every pinned file before Pyodide starts, so a changed file stops everything here
// with a clear message instead of failing somewhere inside Pyodide.
async function checkPinned() {
  await Promise.all(Object.entries(PINNED).map(async ([name, want]) => {
    if (!checked[name]) checked[name] = await fetchChecked(name, want);
  }));
  const lock = JSON.parse(new TextDecoder().decode(checked["pyodide-lock.json"].buf));
  lockHashes = Object.fromEntries(Object.values(lock.packages || {}).map((p) => [p.file_name, p.sha256]));
  for (const name of ["pyodide.js", "pyodide.asm.js"]) {
    const blob = new Blob([checked[name].buf], { type: "text/javascript" });
    verifiedScripts[PYODIDE_BASE + name] = URL.createObjectURL(blob);
  }
}
self.fetch = guardedFetch;

// Pyodide loads its two scripts with importScripts, which can't be checked on the way in.
// So importScripts only ever runs the copies checkPinned() already checked.
self.importScripts = (...urls) => realImportScripts(...urls.map((u) => {
  const href = new URL(u, self.location.href).href;
  if (!verifiedScripts[href]) throw new Error("Blocked an unchecked script: " + href);
  return verifiedScripts[href];
}));

let ready = null;   // set only after every step below succeeded

async function boot() {
  if (ready) return ready;
  await checkPinned();
  self.importScripts(PYODIDE_BASE + "pyodide.js");
  const py = await loadPyodide({ indexURL: PYODIDE_BASE });
  await py.loadPackage("sqlite3", { checkIntegrity: true });
  for (const name of ENGINE_FILES) {
    const res = await guardedFetch(name);
    if (!res.ok) throw new Error("Could not load " + name);
    py.FS.writeFile("/home/pyodide/" + name, await res.text());
  }
  py.runPython("import sys; sys.path.insert(0, '/home/pyodide')");
  ready = py;
  return ready;
}

function mkdirs(FS, path) {
  const parts = path.split("/").filter(Boolean);
  let cur = "";
  for (const p of parts.slice(0, -1)) {
    cur += "/" + p;
    try { FS.mkdir(cur); } catch (e) { /* exists */ }
  }
}

self.onmessage = async (ev) => {
  const { type, files } = ev.data;
  if (type !== "run") return;
  try {
    self.postMessage({ type: "progress", step: "boot", text: "Loading the analysis engine in your browser…" });
    const py = await boot();
    const FS = py.FS;
    // Fresh fake home for every run, so a second run never mixes in the first one's files.
    py.runPython("import shutil, os\nfor d in ('.claude', '.codex', '.config', '.gemini', '.fx'):\n    shutil.rmtree(os.path.join('/home/pyodide', d), ignore_errors=True)");
    let done = 0;
    for (const f of files) {
      const dest = "/home/pyodide/" + f.path;
      mkdirs(FS, dest);
      FS.writeFile(dest, new Uint8Array(await f.file.arrayBuffer()));
      done++;
      if (done % 50 === 0 || done === files.length) {
        self.postMessage({ type: "progress", step: "read", text: `Reading your logs locally… ${done} of ${files.length} files` });
      }
    }
    self.postMessage({ type: "progress", step: "analyze", text: "Scoring your habits… this can take a minute for large histories." });
    const raw = py.runPython("import runner; runner.run()");
    self.postMessage({ type: "result", result: JSON.parse(raw) });
  } catch (err) {
    self.postMessage({ type: "result", result: { ok: false, log: String((err && err.message) || err) } });
  }
};
