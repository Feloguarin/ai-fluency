"""Browser runner for AI Fluency (runs inside Pyodide, in the user's own browser tab).

The page writes the folders the person picked into Pyodide's in-memory filesystem under a
fake home directory, then calls run(). Nothing here touches the network: the report and
the share payload are both returned to the page, which decides what (if anything) leaves.
"""
import io
import json
import contextlib

import insight

_captured = {}


def _capture_report(data, result, html):
    _captured.update(data=data, result=result, html=html)


def share_payload():
    """The exact anonymous record the 'compare' button would send: the overall score and
    the habit scores, nothing else. No builder type, tool list or usage ranges either:
    combined, those few extra fields could single a person out of a small benchmark.
    Habit scores go as all five or none: a partial set (say, no Context score) would hint at
    which tools someone uses, so if any habit can't be measured only the overall score goes."""
    r = _captured["result"]
    measurable = set(r.get("measurable", r["shrunk"]))
    dims = {}
    if all(k in measurable for k in insight.WEIGHTS):
        dims = {k: round(r["shrunk"][k]) for k in insight.WEIGHTS}
    return {
        "schema": "ai-fluency-share/2",
        "score": round(r["overall"]),
        "dimensions": dims,
    }


def run():
    """Return the local report and both versions of its comparison record."""
    _captured.clear()
    out_path = "/tmp/ai_fluency_report.html"
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        try:
            rc = insight.main(["--source", "all", "--no-open", "--no-archive", "--quiet", "-o", out_path],
                              on_report=_capture_report)
        except SystemExit as e:
            rc = e.code
    log = buf.getvalue()
    if rc != 0 or "result" not in _captured:
        return json.dumps({"ok": False, "log": log or "No transcripts with real prompts were found."})
    data = _captured["data"]
    return json.dumps({"ok": True, "html": _captured["html"], "share": share_payload(), "log": log,
                       "bench": data["bench"], "data": data})
