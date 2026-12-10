/* Which picked files the web app keeps, and where the engine expects them.
   Loaded by index.html before app.js, and by tests/test_web_app.py through Node. */
(function (root) {
  "use strict";
  const KEEP_EXT = /\.(jsonl|json|db|db-wal|db-shm|vscdb|vscdb-wal|vscdb-shm)$/i;
  const SKIP_DIR = /(^|\/)(node_modules|\.git|debug|file-history|shell-snapshots|plugins|todos|statsig|cache|Cache|CachedData|History|extensions|Crashpad|GPUCache|blob_storage|IndexedDB|Local Storage|Session Storage|Service Worker)(\/|$)/;
  const MAX_FILE = 600 * 1024 * 1024;
  // Vercel fx keeps one folder per session; only these files are read from it.
  const FX_FILE = /^sessions\/[^/]+\/(session\.json|checkpoint\.json|events\.jsonl|authority\.json|subagent\/children\.json)$/;

  // Antigravity: only the transcripts, the history list and the summaries database.
  const AG_FILE = /^antigravity[^/]*\/(history\.jsonl|conversation_summaries\.db(-wal|-shm)?|brain\/[^/]+\/\.system_generated\/logs\/transcript\.jsonl)$/;

  // App "logs" folders hold app logs, not sessions. The one exception is Antigravity, which
  // keeps its transcript at .../.system_generated/logs/transcript.jsonl.
  const LOGS_DIR = /(^|\/)logs\//;
  const SESSION_LOGS_DIR = /(^|\/)\.system_generated\/logs\//;

  // True when a folder (path without a trailing slash) can't hold a file worth keeping.
  // Used both while walking a dropped folder and for each picked file's folder.
  function skipDir(path) {
    const p = path ? path + "/" : "";
    if (SKIP_DIR.test(p)) return true;
    return LOGS_DIR.test(p) && !SESSION_LOGS_DIR.test(p);
  }

  // Maps a picked path ("<picked folder>/rest/of/path") to a path under the engine's home
  // directory, using each tool's standard (Linux-style) location. Returns null to skip.
  function mapPath(rel) {
    rel = rel.replace(/\\/g, "/").replace(/^\/+/, "");
    const parts = rel.split("/");
    const top = parts[0];
    const rest = parts.slice(1).join("/");
    const name = parts[parts.length - 1];
    if (!KEEP_EXT.test(name) || skipDir(parts.slice(0, -1).join("/"))) return null;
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
    if (top === ".gemini") return AG_FILE.test(rest) ? ".gemini/" + rest : null;
    if (/^antigravity/.test(top)) return AG_FILE.test(rel) ? ".gemini/" + rel : null;
    if (top === ".fx") return FX_FILE.test(rest) ? ".fx/" + rest : null;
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

  const api = { KEEP_EXT, SKIP_DIR, MAX_FILE, skipDir, mapPath, toolOf };
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.AIF_PATHS = api;
})(typeof self !== "undefined" ? self : this);
