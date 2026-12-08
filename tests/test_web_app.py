"""The zero-download web app (docs/app) runs a copy of insight.py in the browser.
These tests keep that copy in sync and pin down exactly what the share payload holds."""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
ENGINE = os.path.join(ROOT, "docs", "app", "engine")
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_insight import TestClaudeCodeGolden  # noqa: E402

ALLOWED_KEYS = {"schema", "score", "band", "archetype", "dimensions", "tools",
                "prompts_range", "active_hours_range", "projects_range", "engine_version"}


class TestWebApp(unittest.TestCase):
    def test_engine_copy_matches_insight(self):
        with open(os.path.join(ROOT, "insight.py"), "rb") as a, open(os.path.join(ENGINE, "insight.py"), "rb") as b:
            self.assertEqual(a.read(), b.read(),
                             "docs/app/engine/insight.py is stale: cp insight.py docs/app/engine/insight.py")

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
                # Ranges like "0-49" and the schema id are the only places a slash may appear.
                self.assertEqual(text.count("/"), 1)
            else:
                self.assertNotIn(leak, text)


if __name__ == "__main__":
    unittest.main()
