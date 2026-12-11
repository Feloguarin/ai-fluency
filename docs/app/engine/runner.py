"""Produce the private HTML report inside the browser worker."""
import contextlib
import io
import json
import tempfile
from pathlib import Path

import insight


def run():
    output = io.StringIO()
    with tempfile.TemporaryDirectory() as directory:
        report = Path(directory) / "report.html"
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            status = insight.main(["--source", "all", "--no-open", "--no-archive", "--quiet", "-o", str(report)])
        if status:
            return json.dumps({"ok": False, "log": output.getvalue() or "No supported transcripts were found."})
        return json.dumps({"ok": True, "html": report.read_text(encoding="utf-8")})
