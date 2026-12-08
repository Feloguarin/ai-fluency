"""Browser runner for AI Fluency (runs inside Pyodide, in the user's own browser tab).

The page writes the folders the person picked into Pyodide's in-memory filesystem under a
fake home directory, then calls run(). Nothing here touches the network: the report and
the share payload are both returned to the page, which decides what (if anything) leaves.
"""
import io
import json
import os
import sys
import contextlib

import insight

HOME = os.path.expanduser("~")
_captured = {}

_orig_build_html = insight.build_html


def _capturing_build_html(corpus, result, *a, **kw):
    _captured["corpus"] = corpus
    _captured["result"] = result
    _captured["source"] = kw.get("source")
    return _orig_build_html(corpus, result, *a, **kw)


insight.build_html = _capturing_build_html


def _bucket(n, edges):
    """Coarse range label, so a contribution never carries an exact count."""
    lo = 0
    for e in edges:
        if n < e:
            return f"{lo}-{e - 1}"
        lo = e
    return f"{lo}+"


def _sources_present():
    found = []
    for name, adapter in insight.ADAPTERS.items():
        try:
            if adapter.detect() and adapter.discover(None):
                found.append(name)
        except Exception:
            pass
    return found


def share_payload():
    """The exact anonymous record the 'compare' button would send. Scores and coarse
    ranges only: no prompts, no file or project names, no paths, no dates, no ids."""
    r, c = _captured["result"], _captured["corpus"]
    dims = {k: round(v) for k, v in r["shrunk"].items() if k in r.get("measurable", r["shrunk"])}
    return {
        "schema": "ai-fluency-share/1",
        "score": round(r["overall"]),
        "band": r["band"],
        "archetype": r["archetype"]["primary"],
        "dimensions": dims,
        "tools": sorted(_sources_present()),
        "prompts_range": _bucket(len(c.real_prompts), [50, 200, 500, 1000, 2500, 5000]),
        "active_hours_range": _bucket(int(c.active_seconds // 3600), [5, 20, 50, 100, 250, 500]),
        "projects_range": _bucket(len(c.projects), [2, 5, 10, 25, 50]),
        "engine_version": getattr(insight, "__version__", "main"),
    }


def run():
    """Returns {"ok", "html", "share", "log"}."""
    _captured.clear()
    out_path = "/tmp/ai_fluency_report.html"
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        try:
            rc = insight.main(["--source", "all", "--no-open", "--no-archive", "--quiet", "-o", out_path])
        except SystemExit as e:
            rc = e.code
    log = buf.getvalue()
    if rc != 0 or not os.path.exists(out_path) or "result" not in _captured:
        return json.dumps({"ok": False, "log": log or "No transcripts with real prompts were found."})
    with open(out_path, encoding="utf-8") as f:
        html_doc = f.read()
    return json.dumps({"ok": True, "html": html_doc, "share": share_payload(), "log": log})
