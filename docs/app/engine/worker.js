/* Runs the AI Fluency engine (insight.py) inside Pyodide, in a Web Worker in the
   person's own browser tab. Files are written to Pyodide's in-memory filesystem only.
   This worker makes no network requests except loading Pyodide and the engine code. */
let pyodide = null;

async function boot(pyodideBase) {
  if (pyodide) return pyodide;
  importScripts(pyodideBase + "pyodide.js");
  pyodide = await loadPyodide({ indexURL: pyodideBase });
  await pyodide.loadPackage("sqlite3");
  for (const name of ["insight.py", "runner.py"]) {
    const res = await fetch(name, { cache: "no-cache" });
    if (!res.ok) throw new Error("Could not load " + name);
    pyodide.FS.writeFile("/home/pyodide/" + name, await res.text());
  }
  pyodide.runPython("import sys; sys.path.insert(0, '/home/pyodide')");
  return pyodide;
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
  const { type, pyodideBase, files } = ev.data;
  if (type !== "run") return;
  try {
    self.postMessage({ type: "progress", step: "boot", text: "Loading the analysis engine in your browser…" });
    const py = await boot(pyodideBase);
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
    self.postMessage({ type: "result", result: { ok: false, log: String(err && err.stack || err) } });
  }
};
