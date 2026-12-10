"""Regression tests for the v2 engine fixes found on real logs (Dec 2026):
Codex AGENTS.md injection leak, Codex interrupts, Antigravity browser checks,
and the re-read-counts-as-verification bug."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
sys.path.insert(0, os.path.dirname(__file__))
import insight  # noqa: E402
from test_insight import (  # noqa: E402
    assistant_tool, codex_rec, user_text, write_codex_rollout, write_session,
)


def _codex_session(td, extra):
    return write_codex_rollout(td, records=[
        codex_rec("session_meta", ts="2026-11-01T10:00:00.000Z", id="sess-v2",
                  cwd="/Users/someone/Work/repo"),
        codex_rec("response_item", ts="2026-11-01T10:00:05.000Z", type="message", role="user",
                  content=[{"type": "input_text", "text": "add retries to fetch.py and keep the API the same"}]),
    ] + extra)


class TestCodexInjectedAgentsMd(unittest.TestCase):
    def test_new_agents_md_header_is_not_a_prompt(self):
        # Newer Codex writes "# AGENTS.md instructions" with no "for <path>" suffix.
        self.assertTrue(insight._codex_is_injected(
            "# AGENTS.md instructions\n\n<INSTRUCTIONS>\n## house rules\n</INSTRUCTIONS>"))
        # The older header is still caught.
        self.assertTrue(insight._codex_is_injected("# AGENTS.md instructions for /repo\n\nbe nice"))
        # A person who merely mentions AGENTS.md is still a prompt.
        self.assertFalse(insight._codex_is_injected("please update AGENTS.md with the test command"))
        # A person who uses the same heading but writes their own request is still a prompt.
        self.assertFalse(insight._codex_is_injected(
            "# AGENTS.md instructions\nplease add the test command to it"))

    def test_parse_drops_injected_block(self):
        with tempfile.TemporaryDirectory() as td:
            _codex_session(td, [
                codex_rec("response_item", ts="2026-11-01T10:00:06.000Z", type="message", role="user",
                          content=[{"type": "input_text",
                                    "text": "# AGENTS.md instructions\n\n<INSTRUCTIONS>\nrules\n</INSTRUCTIONS>"}]),
            ])
            corpus = insight.parse(insight.CodexAdapter.discover(td), insight.CodexAdapter)
            self.assertEqual([p["text"][:11] for p in corpus.real_prompts], ["add retries"])
            self.assertEqual(corpus.filtered["injected / pasted"], 1)


class TestCodexInterrupts(unittest.TestCase):
    def test_turn_aborted_becomes_interrupt_signal(self):
        with tempfile.TemporaryDirectory() as td:
            _codex_session(td, [
                codex_rec("event_msg", ts="2026-11-01T10:00:09.000Z", type="turn_aborted",
                          reason="interrupted"),
                codex_rec("event_msg", ts="2026-11-01T10:00:10.000Z", type="token_count"),
            ])
            corpus = insight.parse(insight.CodexAdapter.discover(td), insight.CodexAdapter)
            self.assertEqual(corpus.signals["interrupts"], 1)
            self.assertEqual(len(corpus.real_prompts), 1)   # an interrupt is not a prompt

    def test_only_interrupted_turns_count(self):
        # A turn replaced by a new one, or a review ending, isn't the person stopping the agent.
        with tempfile.TemporaryDirectory() as td:
            _codex_session(td, [
                codex_rec("event_msg", ts="2026-11-01T10:00:09.000Z", type="turn_aborted", reason="replaced"),
                codex_rec("event_msg", ts="2026-11-01T10:00:10.000Z", type="turn_aborted", reason="review_ended"),
            ])
            corpus = insight.parse(insight.CodexAdapter.discover(td), insight.CodexAdapter)
            self.assertEqual(corpus.signals.get("interrupts", 0), 0)


class TestAntigravityBrowserCheck(unittest.TestCase):
    def test_browser_subagent_is_its_own_tool_and_still_delegation(self):
        ev = insight._antigravity_map_tool("browser_subagent", {})
        self.assertEqual(ev["name"], "browser_subagent")
        self.assertIn("browser_subagent", insight.DELEGATION_TOOLS)
        self.assertEqual(insight._antigravity_map_tool("invoke_subagent", {})["name"], "agent")

    def test_browser_subagent_counts_as_a_check_only_when_it_checks_the_result(self):
        check = insight._antigravity_map_tool("browser_subagent", {"Task": "Open http://localhost:3000 and verify the header"})
        research = insight._antigravity_map_tool("browser_subagent", {"Task": "Read the Stripe docs on webhooks"})
        self.assertTrue(check["meta"].get("checks_result"))
        self.assertFalse(research["meta"].get("checks_result"))


class TestVerificationNoRereadCredit(unittest.TestCase):
    def _score(self, records):
        td = tempfile.mkdtemp()
        write_session(td, "s.jsonl", records)
        corpus = insight.parse(insight.discover_files(td))
        return insight.score_verification(corpus)[1]

    def test_rereading_the_edited_file_is_not_a_check(self):
        d = self._score([
            user_text("fix the off-by-one in pager.py"),
            assistant_tool("Edit", file_path="/x/pager.py"),
            assistant_tool("Read", file_path="/x/pager.py"),
        ])
        self.assertEqual(d["episodes"], 1)
        self.assertEqual(d["verified"], 0)

    def test_running_tests_after_the_edit_is_a_check(self):
        d = self._score([
            user_text("fix the off-by-one in pager.py"),
            assistant_tool("Edit", file_path="/x/pager.py"),
            assistant_tool("Bash", command="python3 -m pytest -q"),
        ])
        self.assertEqual(d["verified"], 1)

    def test_browser_screenshot_after_the_edit_is_a_check(self):
        d = self._score([
            user_text("make the header sticky in app.css"),
            assistant_tool("Edit", file_path="/x/app.css"),
            assistant_tool("mcp__playwright__browser_take_screenshot"),
        ])
        self.assertEqual(d["verified"], 1)

    def test_browser_subagent_checks_only_when_it_looks_at_the_result(self):
        def corpus(step):
            c = insight.parse([])
            c.sessions = {"s1": {"project": "p", "timeline": [
                {"kind": "tool", "name": "edit", "file": "/x/app.css", "cmd": None}, step]}}
            return c
        research = {"kind": "tool", "name": "browser_subagent", "file": None, "cmd": None}
        checking = dict(research, checks_result=True)
        self.assertEqual(insight.score_verification(corpus(research))[1]["verified"], 0)
        self.assertEqual(insight.score_verification(corpus(checking))[1]["verified"], 1)

    def test_a_generic_screenshot_tool_is_not_a_check(self):
        # A tool just called "screenshot" could be capturing anything, not the running change.
        d = self._score([
            user_text("make the header sticky in app.css"),
            assistant_tool("Edit", file_path="/x/app.css"),
            assistant_tool("mcp__desktop__screenshot"),
        ])
        self.assertEqual(d["verified"], 0)


if __name__ == "__main__":
    unittest.main()
