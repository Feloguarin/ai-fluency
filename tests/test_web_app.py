"""The zero-download web app (docs/app) runs a copy of insight.py in the browser.
These tests keep that copy in sync and pin down exactly what the share payload holds."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
ENGINE = os.path.join(ROOT, "docs", "app", "engine")
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_insight import TestClaudeCodeGolden  # noqa: E402

ALLOWED_KEYS = {"schema", "score", "dimensions"}


class TestWebApp(unittest.TestCase):
    def test_engine_copy_matches_insight(self):
        with open(os.path.join(ROOT, "insight.py"), "rb") as a, open(os.path.join(ENGINE, "insight.py"), "rb") as b:
            self.assertEqual(a.read(), b.read(),
                             "docs/app/engine/insight.py is stale: cp insight.py docs/app/engine/insight.py")

    def test_scripts_carry_a_fresh_fingerprint(self):
        # A browser may keep an old script for a while; a fingerprint in its address means a
        # changed script is always fetched fresh, so a new page never runs with an old script.
        import hashlib
        import re
        with open(os.path.join(ROOT, "docs", "app", "index.html"), encoding="utf-8") as f:
            html = f.read()
        local = re.findall(r'<script src="([^":/]+\.js)[^"]*"', html)
        self.assertTrue(local, "index.html loads no local scripts?")
        for name in local:
            with open(os.path.join(ROOT, "docs", "app", name), "rb") as f:
                want = '<script src="%s?v=%s"></script>' % (name, hashlib.sha256(f.read()).hexdigest()[:10])
            self.assertIn(want, html, "%s changed: in docs/app/index.html use  %s" % (name, want))

    def test_runner_report_and_share_payload(self):
        with tempfile.TemporaryDirectory() as home:
            projects = os.path.join(home, ".claude", "projects")
            TestClaudeCodeGolden.build_fixture(projects)
            with mock.patch.dict(os.environ, {"HOME": home, "USERPROFILE": home}):
                sys.path.insert(0, ENGINE)
                try:
                    import runner
                    out = json.loads(runner.run())
                finally:
                    sys.path.remove(ENGINE)
        self.assertTrue(out["ok"], out.get("log"))
        self.assertIn("<html", out["html"].lower())
        share = out["share"]
        self.assertEqual(set(share), ALLOWED_KEYS)
        self.assertTrue(0 <= share["score"] <= 100)
        text = json.dumps(share)
        # Nothing from the person's files: no paths, project names or prompt text.
        for leak in ("projA", "projB", "auth.py", home, "login", "/"):
            if leak == "/":
                # The schema id is the only place a slash may appear.
                self.assertEqual(text.count("/"), 1)
            else:
                self.assertNotIn(leak, text)


    def test_share_payload_sends_all_five_habits_or_none(self):
        sys.path.insert(0, ENGINE)
        try:
            import runner
        finally:
            sys.path.remove(ENGINE)
        shrunk = {"Direction": 70.4, "Verification": 55.0, "Context": 60.2, "Iteration": 58.0, "Toolcraft": 49.6}
        runner._captured["result"] = {"overall": 61.2, "shrunk": shrunk, "measurable": list(shrunk)}
        self.assertEqual(set(runner.share_payload()["dimensions"]), set(shrunk))
        # Codex can't show Context; a partial set would hint at the tool, so none are sent.
        runner._captured["result"] = {"overall": 61.2, "shrunk": shrunk,
                                      "measurable": [k for k in shrunk if k != "Context"]}
        out = runner.share_payload()
        self.assertEqual(out["dimensions"], {})
        self.assertEqual(out["score"], 61)


NODE = shutil.which("node")


@unittest.skipUnless(NODE, "node is not installed")
class TestWebAppPaths(unittest.TestCase):
    """docs/app/paths.js decides which picked files the browser keeps."""

    def _js(self, expr):
        script = ("const p = require(%s); process.stdout.write(JSON.stringify(%s));"
                  % (json.dumps(os.path.join(ROOT, "docs", "app", "paths.js")), expr))
        return json.loads(subprocess.check_output([NODE, "-e", script]))

    def test_dropped_antigravity_folder_reaches_the_transcript(self):
        # Walking a dropped ~/.gemini folder must go into .system_generated/logs ...
        self.assertFalse(self._js('p.skipDir(".gemini/antigravity/brain/c1/.system_generated/logs")'))
        # ... and keep the transcript, while other logs folders stay skipped.
        self.assertEqual(
            self._js('p.mapPath(".gemini/antigravity/brain/c1/.system_generated/logs/transcript.jsonl")'),
            "antigravity/brain/c1/.system_generated/logs/transcript.jsonl".join([".gemini/", ""]))
        self.assertTrue(self._js('p.skipDir("Cursor/logs")'))
        self.assertIsNone(self._js('p.mapPath(".gemini/antigravity/logs/main.json")'))
        # Other files next to the transcript are not read.
        self.assertIsNone(self._js('p.mapPath(".gemini/antigravity/brain/c1/.system_generated/logs/diagnostics.json")'))
        self.assertIsNone(self._js('p.mapPath(".gemini/settings.json")'))
        self.assertEqual(self._js('p.mapPath("antigravity/conversation_summaries.db")'),
                         ".gemini/antigravity/conversation_summaries.db")

    def test_fx_keeps_only_session_files(self):
        self.assertEqual(self._js('p.mapPath(".fx/sessions/s1/checkpoint.json")'), ".fx/sessions/s1/checkpoint.json")
        self.assertEqual(self._js('p.mapPath(".fx/sessions/s1/events.jsonl")'), ".fx/sessions/s1/events.jsonl")
        self.assertIsNone(self._js('p.mapPath(".fx/config.json")'))
        self.assertIsNone(self._js('p.mapPath(".fx/credentials.json")'))
        self.assertIsNone(self._js('p.mapPath(".fx/sessions/s1/notes/anything.json")'))

    def test_report_rates_in_words(self):
        # Rates under 1 in 10 must not round up to "1 in 10" (5% is about 1 in 20).
        src = open(os.path.join(ROOT, "report", "report.js")).read()
        start = src.index("const tens = ")
        end = src.index("\n};\n", src.index("const inTen = ")) + 4
        script = src[start:end] + ("process.stdout.write(JSON.stringify("
                                   "[0, 0.004, 0.053, 0.09, 0.12, 0.5, 0.96, 1].map(inTen)));")
        self.assertEqual(json.loads(subprocess.check_output([NODE, "-e", script])),
                         ["none", "under 1 in 100", "1 in 20", "1 in 11", "1 in 10", "5 in 10",
                          "over 9 in 10", "10 in 10"])

    def test_codex_never_reads_auth(self):
        self.assertIsNone(self._js('p.mapPath(".codex/auth.json")'))

    def test_delete_lives_on_its_own_page_not_in_the_comparison(self):
        def read(*parts):
            with open(os.path.join(ROOT, "docs", "compare", *parts), encoding="utf-8") as f:
                return f.read()
        compare, data = read("index.html"), read("data", "index.html")
        self.assertNotIn("Delete my data", compare)
        self.assertNotIn("Download my data", compare)
        self.assertIn('href="data/"', compare)
        self.assertIn("Delete my data", data)
        self.assertIn('src="../join.js"', data)

    def test_report_frame_stays_sandboxed_but_compare_tab_does_not(self):
        # The report runs sandboxed, with no same-origin access. Its Compare button opens a new
        # tab, which would inherit the sandbox and lose the storage sign-in needs, unless popups
        # may leave the sandbox.
        import re
        with open(os.path.join(ROOT, "docs", "app", "index.html"), encoding="utf-8") as f:
            frame = re.search(r'<iframe[^>]*id="report"[^>]*>', f.read()).group(0)
        flags = set(re.search(r'sandbox="([^"]*)"', frame).group(1).split())
        self.assertEqual(flags, {"allow-scripts", "allow-popups", "allow-popups-to-escape-sandbox"})


if __name__ == "__main__":
    unittest.main()
