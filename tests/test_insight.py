"""
Tests for the v2 single-file engine (insight.py).

Focus: the accuracy guarantees that v1 violated — prompt de-contamination,
rate-based scoring that can't be inflated by volume, gap-capped active time,
and confidence shrinkage of thin signals. Pure stdlib unittest.
"""
import base64
import contextlib
import glob
import io
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
import insight  # noqa: E402


class TestMissingChats(unittest.TestCase):
    def test_all_sources_suggests_a_next_step(self):
        from unittest.mock import patch

        err = io.StringIO()
        with patch.dict(insight.ADAPTERS, clear=True), contextlib.redirect_stderr(err):
            self.assertEqual(insight.main(["--source", "all"]), 1)
        self.assertIn("Claude Code", err.getvalue())
        self.assertIn("run the report again", err.getvalue())

    def test_empty_folder_names_the_folder_and_suggests_all_sources(self):
        err = io.StringIO()
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stderr(err):
            self.assertEqual(insight.main([folder]), 1)
        self.assertIn(folder, err.getvalue())
        self.assertIn("--source all", err.getvalue())


def _rec(**kw):
    return json.dumps(kw)


def write_session(dirpath, name, records):
    path = os.path.join(dirpath, name)
    with open(path, "w", encoding="utf-8") as f:
        for r in records:
            f.write(r + "\n")
    return path


def user_text(text, **extra):
    e = {"type": "user", "timestamp": extra.pop("ts", "2026-01-01T00:00:00Z"),
         "message": {"role": "user", "content": text}}
    e.update(extra)
    return _rec(**e)


def user_tool_result(ts="2026-01-01T00:00:01Z"):
    return _rec(type="user", timestamp=ts,
                message={"role": "user", "content": [{"type": "tool_result", "content": "ok"}]})


def assistant_tool(name, ts="2026-01-01T00:00:02Z", **inp):
    return _rec(type="assistant", timestamp=ts,
                message={"role": "assistant",
                         "content": [{"type": "tool_use", "name": name, "input": inp}]})


class TestDecontamination(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def test_filters_noise_keeps_real_prompts(self):
        recs = [
            user_text("add a login endpoint to api.py, only touch that file"),  # real
            user_tool_result(),                                                 # tool result
            user_text("<task-notification>\n<task-id>abc</task-id>"),           # injection marker
            user_text("You are a senior engineer wiring a trading bot. " + "x" * 50),  # subagent leak
            _rec(type="user", isSidechain=True, timestamp="2026-01-01T00:00:03Z",
                 message={"role": "user", "content": "subagent internal prompt"}),  # sidechain
            _rec(type="user", isMeta=True, timestamp="2026-01-01T00:00:04Z",
                 message={"role": "user", "content": "meta injected"}),             # meta
            user_text("y" * 7000),                                              # > 6KB paste
            user_text("run the tests"),                                         # real
        ]
        write_session(self.tmp, "s1.jsonl", recs)
        corpus = insight.parse(insight.discover_files(self.tmp))
        texts = [p["text"] for p in corpus.real_prompts]
        self.assertEqual(len(texts), 2)
        self.assertIn("add a login endpoint to api.py, only touch that file", texts)
        self.assertIn("run the tests", texts)
        # everything else was filtered, and the breakdown is recorded
        self.assertGreaterEqual(corpus.filtered["tool results"], 1)
        self.assertGreaterEqual(corpus.filtered["subagent turns"], 1)
        self.assertGreaterEqual(corpus.filtered["meta-injected"], 1)
        self.assertGreaterEqual(corpus.filtered["injected / pasted"], 2)


class TestNoVolumeInflation(unittest.TestCase):
    """Doing MORE of the same must not raise the score (rate-based)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def test_repeating_a_weak_prompt_does_not_help(self):
        few = [user_text("do it")] * 3
        many = [user_text("do it")] * 60
        write_session(self.tmp, "few.jsonl", few)
        c1 = insight.parse(insight.discover_files(self.tmp))
        d1, _, _ = insight.score_direction(c1)

        tmp2 = tempfile.mkdtemp()
        write_session(tmp2, "many.jsonl", many)
        c2 = insight.parse(insight.discover_files(tmp2))
        d2, _, _ = insight.score_direction(c2)
        # 20x the volume of the same weak prompt -> not a higher score
        self.assertLessEqual(d2, d1 + 1.0)


class TestActiveTimeCapsIdle(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def test_idle_gap_is_capped(self):
        recs = [
            user_text("start", ts="2026-01-01T00:00:00Z"),
            user_text("end after a week of idle", ts="2026-01-08T00:00:00Z"),
        ]
        write_session(self.tmp, "s.jsonl", recs)
        corpus = insight.parse(insight.discover_files(self.tmp))
        # one ~7-day gap must be capped at GAP_CAP_SECONDS, not counted as a week
        self.assertLessEqual(corpus.active_seconds, insight.GAP_CAP_SECONDS + 1)


class TestConfidenceShrinkage(unittest.TestCase):
    def test_thin_signal_pulled_toward_50(self):
        # a high raw score on tiny n must shrink toward 50
        shrunk, c = insight.shrink(90.0, n=3, target_n=12)
        self.assertLess(shrunk, 90.0)
        self.assertGreater(shrunk, 50.0)
        self.assertAlmostEqual(c, 0.25, places=3)
        # full data -> no shrink
        shrunk2, c2 = insight.shrink(90.0, n=60, target_n=12)
        self.assertEqual(round(shrunk2), 90)
        self.assertEqual(c2, 1.0)


class TestContextGrounding(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def test_blind_edit_scores_lower_than_grounded(self):
        grounded = [
            user_text("fix the bug"),
            assistant_tool("Read", file_path="/x/a.py"),
            assistant_tool("Edit", file_path="/x/a.py"),
        ]
        blind = [
            user_text("fix the bug"),
            assistant_tool("Edit", file_path="/x/a.py"),  # edited without reading
        ]
        write_session(self.tmp, "g.jsonl", grounded)
        cg = insight.parse(insight.discover_files(self.tmp))
        sg, dg, _ = insight.score_context(cg)

        tmp2 = tempfile.mkdtemp()
        write_session(tmp2, "b.jsonl", blind)
        cb = insight.parse(insight.discover_files(tmp2))
        sb, db, _ = insight.score_context(cb)
        self.assertGreater(sg, sb)
        self.assertEqual(dg["rate"], 1.0)
        self.assertEqual(db["rate"], 0.0)


class TestEndToEnd(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def test_full_run_and_html(self):
        recs = [
            user_text("add a /health endpoint to server.py, only that file, so the LB can probe it"),
            assistant_tool("Read", file_path="/x/server.py"),
            assistant_tool("Edit", file_path="/x/server.py"),
            assistant_tool("Bash", command="python -m pytest -q"),
            user_text("run it"),
        ]
        write_session(self.tmp, "s.jsonl", recs)
        corpus = insight.parse(insight.discover_files(self.tmp))
        result = insight.analyze(corpus)
        self.assertIn(result["band"], [b[0] for b in insight.BANDS])
        self.assertTrue(0 <= result["overall"] <= 100)
        cards, strength = insight.build_action_plan(corpus, result)
        html = insight.build_html(corpus, result, cards, strength)
        self.assertIn("AI Fluency", html)
        self.assertIn("How much data this is based on", html)
        self.assertIn(result["band"], html)


class TestEdgeCases(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def test_real_prompts_but_zero_tool_calls_renders(self):
        # regression: zero tool calls used to crash build_html with KeyError: 'evenness'
        write_session(self.tmp, "chat.jsonl", [user_text("hi"), user_text("what can you do?")])
        rc = insight.main([self.tmp, "--html-v1", "-o", os.path.join(self.tmp, "r.html"), "--no-open"])
        self.assertEqual(rc, 0)
        html = open(os.path.join(self.tmp, "r.html"), encoding="utf-8").read()
        self.assertIn("AI Fluency", html)
        self.assertNotIn("{", html.split("<style>")[0])  # no template leaks before CSS

    def test_self_authored_file_edit_is_grounded(self):
        # regression: editing a file the agent WROTE this session must count as grounded
        recs = [
            user_text("make a config"),
            assistant_tool("Write", file_path="/x/conf.py"),
            assistant_tool("Edit", file_path="/x/conf.py"),   # never Read — but we wrote it
            assistant_tool("Edit", file_path="/x/conf.py"),
        ]
        write_session(self.tmp, "s.jsonl", recs)
        corpus = insight.parse(insight.discover_files(self.tmp))
        _, detail, blind = insight.score_context(corpus)
        self.assertEqual(detail["rate"], 1.0)
        self.assertEqual(blind, [])

    def test_injected_head_allows_casual_youre(self):
        self.assertFalse(insight._looks_injected("you're right, fix the login bug in auth.py"))
        self.assertTrue(insight._looks_injected("You are a senior engineer. Your task is ..."))

    def test_archetype_reflects_user_not_claude(self):
        # A heavy delegator with terse prompts must read as the Autonomous Agent even when
        # Claude's read-before-edit / verify habits are maxed — those Claude-driven
        # dimensions are agency-discounted.
        dims = {"Direction": 48, "Verification": 100, "Context": 100, "Iteration": 62, "Toolcraft": 84}
        a = insight.classify_archetype(dims, delegation_score=100)
        self.assertEqual(a["primary"], "Autonomous Agent")
        # the same profile with NO delegation should NOT read as the Autonomous Agent
        b = insight.classify_archetype(dims, delegation_score=0)
        self.assertNotEqual(b["primary"], "Autonomous Agent")


class TestArchive(unittest.TestCase):
    """The archive is what lets analysis exceed Claude Code's 30-day on-disk retention."""

    def setUp(self):
        self.live = tempfile.mkdtemp()
        self.arch = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.live, "proj"), exist_ok=True)
        self.f = write_session(os.path.join(self.live, "proj"), "sess.jsonl",
                               [user_text("first prompt")])

    def test_copies_new_then_skips_unchanged_then_updates_on_growth(self):
        new, updated = insight.archive_transcripts([self.f], self.arch)
        self.assertEqual((new, updated), (1, 0))
        dest = os.path.join(self.arch, "proj", "sess.jsonl")
        self.assertTrue(os.path.exists(dest))
        # second run, unchanged -> no copy
        new, updated = insight.archive_transcripts([self.f], self.arch)
        self.assertEqual((new, updated), (0, 0))
        # the live file grows (a new turn) -> archive copy is refreshed
        with open(self.f, "a", encoding="utf-8") as fh:
            fh.write(user_text("second prompt") + "\n")
        new, updated = insight.archive_transcripts([self.f], self.arch)
        self.assertEqual((new, updated), (0, 1))
        self.assertEqual(os.path.getsize(dest), os.path.getsize(self.f))

    def test_archive_never_truncates_on_smaller_live(self):
        # if a fresh (smaller) file ever shadows an older richer archive copy, we keep the big one
        insight.archive_transcripts([self.f], self.arch)
        dest = os.path.join(self.arch, "proj", "sess.jsonl")
        big = os.path.getsize(dest)
        # archive holds the full history; a truncated live copy must NOT shrink it via dedupe
        merged = insight._dedupe_sessions([self.f, dest])
        self.assertEqual(len(merged), 1)

    def test_dedupe_prefers_largest_and_keeps_distinct_sessions(self):
        # same session in two roots, different sizes -> the larger (more complete) wins
        d2 = os.path.join(self.arch, "proj")
        os.makedirs(d2, exist_ok=True)
        small = write_session(d2, "sess.jsonl", [user_text("x")])  # smaller copy of same session
        merged = insight._dedupe_sessions([self.f, small])
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0], self.f)  # the bigger live file, not the small archive copy
        # a genuinely different session is preserved
        other = write_session(os.path.join(self.live, "proj"), "other.jsonl", [user_text("y")])
        merged2 = insight._dedupe_sessions([self.f, small, other])
        self.assertEqual(len(merged2), 2)

    def test_main_merges_archive_so_old_sessions_still_count(self):
        # An "old" session that exists ONLY in the archive (Claude Code already deleted the live
        # copy) must still be analyzed. Live dir is empty; the archive supplies the history.
        empty_live = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.arch, "oldproj"), exist_ok=True)
        write_session(os.path.join(self.arch, "oldproj"), "old.jsonl",
                      [user_text("add a /health endpoint to server.py, only that file, so the LB can probe it"),
                       user_text("now run the tests to confirm it works")])
        out = os.path.join(empty_live, "r.html")
        os.environ["CLAUDE_PROJECTS_DIR"] = empty_live  # discover_files reads the empty live dir
        try:
            # no positional path -> archive logic engages; --archive supplies the old session
            rc = insight.main(["--archive", self.arch, "--html-v1", "-o", out, "--no-open"])
        finally:
            del os.environ["CLAUDE_PROJECTS_DIR"]
        self.assertEqual(rc, 0)
        with open(out, encoding="utf-8") as fh:
            html = fh.read()
        self.assertIn("AI Fluency", html)
        # the archive-only prompts were actually analyzed (live had none)
        self.assertIn("sessions in your archive", html)

    def test_smaller_live_never_truncates_larger_archive(self):
        # If the live file is SMALLER than the archive (corruption / truncation), the archive
        # must NOT be overwritten — the bigger copy is the more complete history.
        insight.archive_transcripts([self.f], self.arch)
        dest = os.path.join(self.arch, "proj", "sess.jsonl")
        with open(dest, "a", encoding="utf-8") as fh:        # grow the ARCHIVE past live
            fh.write(user_text("extra archived turn that live no longer has") + "\n")
        big = os.path.getsize(dest)
        new, updated = insight.archive_transcripts([self.f], self.arch)
        self.assertEqual((new, updated), (0, 0))             # skipped — archive already bigger
        self.assertEqual(os.path.getsize(dest), big)         # archive untouched

    def test_dedupe_survives_project_folder_rename(self):
        # Same session (same UUID filename) under two DIFFERENT project folders must dedupe to one.
        a = write_session(os.path.join(self.live, "proj"), "uuid-1.jsonl", [user_text("one"), user_text("two")])
        d2 = os.path.join(self.arch, "renamed-proj")
        os.makedirs(d2, exist_ok=True)
        b = write_session(d2, "uuid-1.jsonl", [user_text("one")])   # smaller copy, different folder
        merged = insight._dedupe_sessions([a, b])
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0], a)                       # the larger one wins

    def test_no_archive_flag_does_not_write(self):
        live_dir = tempfile.mkdtemp()
        os.makedirs(os.path.join(live_dir, "proj"), exist_ok=True)
        write_session(os.path.join(live_dir, "proj"), "s.jsonl",
                      [user_text("add a /health route to server.py and run the tests")])
        out = os.path.join(live_dir, "r.html")
        os.environ["CLAUDE_PROJECTS_DIR"] = live_dir
        try:
            rc = insight.main(["--no-archive", "--archive", self.arch, "-o", out, "--no-open"])
        finally:
            del os.environ["CLAUDE_PROJECTS_DIR"]
        self.assertEqual(rc, 0)
        self.assertEqual(glob.glob(os.path.join(self.arch, "**", "*.jsonl"), recursive=True), [])

    def test_explicit_path_does_not_touch_archive(self):
        # Seed an archive, then analyze an explicit dir: the archive must be neither written nor merged.
        os.makedirs(os.path.join(self.arch, "old"), exist_ok=True)
        write_session(os.path.join(self.arch, "old"), "old.jsonl", [user_text("archived only")])
        before = sorted(glob.glob(os.path.join(self.arch, "**", "*.jsonl"), recursive=True))
        explicit = tempfile.mkdtemp()
        write_session(explicit, "live.jsonl",
                      [user_text("add a /health route to server.py and run the tests")])
        out = os.path.join(explicit, "r.html")
        rc = insight.main([explicit, "--archive", self.arch, "-o", out, "--no-open"])
        self.assertEqual(rc, 0)
        after = sorted(glob.glob(os.path.join(self.arch, "**", "*.jsonl"), recursive=True))
        self.assertEqual(before, after)                      # archive untouched
        with open(out, encoding="utf-8") as fh:
            html = fh.read()
        self.assertNotIn("sessions in your archive", html)   # archive not merged into analysis


class TestDiscovery(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def test_subagent_transcripts_are_excluded(self):
        # Agent-to-agent transcripts under .../subagents/... are NOT the user's prompts and
        # must not be discovered — otherwise running workflows would inflate the analysis.
        proj = os.path.join(self.tmp, "proj")
        sub = os.path.join(proj, "uuid", "subagents")
        os.makedirs(sub, exist_ok=True)
        main_f = write_session(proj, "main.jsonl", [user_text("a real user prompt about server.py")])
        sub_f = write_session(sub, "agent-x.jsonl", [user_text("do the assigned subtask")])
        found = insight.discover_files(self.tmp)
        self.assertIn(main_f, found)
        self.assertNotIn(sub_f, found)

    def test_explicit_single_subagent_file_is_still_honored(self):
        sub = os.path.join(self.tmp, "uuid", "subagents")
        os.makedirs(sub, exist_ok=True)
        sub_f = write_session(sub, "agent-x.jsonl", [user_text("explicitly requested file")])
        self.assertEqual(insight.discover_files(sub_f), [sub_f])


class TestPipelineModes(unittest.TestCase):
    """The --evidence (pipeline input) and --analysis (Opus output → report) hooks."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        write_session(self.tmp, "s.jsonl", [
            user_text("add a /health endpoint to server.py, only that file, so the LB can probe it"),
            assistant_tool("Read", file_path="/x/server.py"),
            assistant_tool("Edit", file_path="/x/server.py"),
            assistant_tool("Bash", command="python -m pytest -q"),
            user_text("run it and tell me if it passes"),
        ])

    def test_evidence_bundle_is_valid_and_self_contained(self):
        ev = os.path.join(self.tmp, "ev.json")
        rc = insight.main([self.tmp, "--evidence", ev, "--no-open", "-o", os.path.join(self.tmp, "r.html")])
        self.assertEqual(rc, 0)
        with open(ev, encoding="utf-8") as fh:
            d = json.load(fh)
        self.assertEqual(d["schema"], "claude-insight-evidence/1")
        for k in ("meta", "scores", "dimension_detail", "behavior", "archetype"):
            self.assertIn(k, d)
        self.assertGreaterEqual(len(d["behavior"]["sample_prompts"]), 1)
        self.assertIn("Direction", d["behavior"]["weak_examples"])
        # evidence must carry file basenames, never absolute paths
        for items in d["behavior"]["weak_examples"].values():
            for e in items:
                self.assertNotIn("/", e.get("file", ""))

    def test_analysis_json_merges_into_report(self):
        analysis = {
            "overall_read": "You hand off whole jobs well; sharpen your briefs next.",
            "skill_map": [
                {"competency": "Delegation", "level": 4, "level_label": "Advanced",
                 "summary": "Hands off end to end.", "evidence": ["one scoped hand-off"],
                 "next_move": "add one sentence of intent per hand-off"},
                {"competency": "Description", "level": 2, "level_label": "Developing",
                 "summary": "Often terse.", "evidence": ["'run it'"],
                 "next_move": "name a file + a constraint"},
            ],
            "top_growth": [{"title": "Brief better", "why": "fewer rounds", "how": "front-load intent",
                            "example_before": "run it", "example_after": "run the server.py tests; report failures"}],
            "strengths": ["clear delegation"],
        }
        ap = os.path.join(self.tmp, "an.json")
        with open(ap, "w", encoding="utf-8") as fh:
            json.dump(analysis, fh)
        out = os.path.join(self.tmp, "r.html")
        rc = insight.main([self.tmp, "--analysis", ap, "--no-open", "-o", out])
        self.assertEqual(rc, 0)
        with open(out, encoding="utf-8") as fh:
            html = fh.read()
        self.assertIn("analyzed against the AI Fluency framework", html)
        self.assertIn("Delegation", html)
        self.assertIn("Advanced", html)
        self.assertIn("name a file + a constraint", html)

    def test_report_without_analysis_has_no_ai_section(self):
        out = os.path.join(self.tmp, "r.html")
        rc = insight.main([self.tmp, "--html-v1", "--no-open", "-o", out])
        self.assertEqual(rc, 0)
        with open(out, encoding="utf-8") as fh:
            html = fh.read()
        self.assertNotIn("analyzed against the AI Fluency framework", html)
        # A plain deterministic run must NOT show the "AI stage didn't run" banner — that
        # banner is only for a run where an analysis was supplied but couldn't be used.
        self.assertNotIn("Deterministic report only", html)


class TestAnalysisProvenance(unittest.TestCase):
    """Regression guard for the leakage bug: a stale/foreign/empty analysis must never
    render in this run's report. An analysis is bound to a run by a fingerprint."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        write_session(self.tmp, "s.jsonl", [
            user_text("add a /health endpoint to server.py, only that file, so the LB can probe it"),
            assistant_tool("Read", file_path="/x/server.py"),
            assistant_tool("Edit", file_path="/x/server.py"),
            assistant_tool("Bash", command="python -m pytest -q"),
            user_text("run it and tell me if it passes"),
        ])
        self.fp = insight.analyze(insight.parse(insight.discover_files(self.tmp)))["fingerprint"]

    def _analysis(self, **over):
        a = {
            "overall_read": "UNIQUE-VERDICT-TOKEN: hands off whole jobs well.",
            "skill_map": [{"competency": "Delegation", "level": 4, "level_label": "Advanced",
                           "summary": "Hands off end to end.", "evidence": ["one scoped hand-off"],
                           "next_move": "add one sentence of intent per hand-off"}],
            "top_growth": [], "strengths": ["clear delegation"],
        }
        a.update(over)
        return a

    def _write(self, obj):
        p = os.path.join(self.tmp, "an.json")
        with open(p, "w", encoding="utf-8") as fh:
            json.dump(obj, fh)
        return p

    def _run(self, ap, evidence=None):
        out = os.path.join(self.tmp, "r.html")
        argv = [self.tmp, "--analysis", ap, "--no-open", "-o", out]
        if evidence:
            argv += ["--analysis-evidence", evidence]
        rc = insight.main(argv)
        self.assertEqual(rc, 0)
        with open(out, encoding="utf-8") as fh:
            return fh.read()

    def _evidence_for(self, src_dir):
        """Write a real evidence bundle (with its run_fingerprint) for a transcript dir."""
        evp = os.path.join(tempfile.mkdtemp(), "ev.json")
        rc = insight.main([src_dir, "--evidence", evp, "--no-open", "--no-archive",
                           "-o", os.path.join(self.tmp, "det.html")])
        self.assertEqual(rc, 0)
        return evp

    def test_matching_fingerprint_merges(self):
        html = self._run(self._write(self._analysis(run_fingerprint=self.fp)))
        self.assertIn("analyzed against the AI Fluency framework", html)
        self.assertIn("UNIQUE-VERDICT-TOKEN", html)

    def test_mismatched_fingerprint_is_rejected_and_does_not_leak(self):
        # The exact reported bug: an analysis from a DIFFERENT run/person must not render.
        html = self._run(self._write(self._analysis(run_fingerprint="deadbeefdeadbeef")))
        self.assertNotIn("UNIQUE-VERDICT-TOKEN", html)              # no foreign verdict leaked
        self.assertNotIn("analyzed against the AI Fluency framework", html)
        self.assertIn("Deterministic report only", html)           # and we say so honestly

    def test_empty_analysis_is_dropped_with_notice(self):
        html = self._run(self._write({}))
        self.assertNotIn("analyzed against the AI Fluency framework", html)
        self.assertIn("Deterministic report only", html)

    def test_fingerprintless_analysis_still_merges_for_backcompat(self):
        # No run_fingerprint (older analyses / manual use) is allowed through unchanged.
        html = self._run(self._write(self._analysis()))
        self.assertIn("analyzed against the AI Fluency framework", html)

    def test_fingerprint_changes_with_the_data(self):
        other = tempfile.mkdtemp()
        write_session(other, "s.jsonl", [user_text("totally different prompt here")])
        fp2 = insight.analyze(insight.parse(insight.discover_files(other)))["fingerprint"]
        self.assertNotEqual(self.fp, fp2)

    def test_evidence_binding_matching_merges(self):
        # The real-pipeline path: --analysis-evidence is the bundle this run produced, so its
        # fingerprint matches and the (fingerprint-less) analysis merges — no LLM copy needed.
        ev = self._evidence_for(self.tmp)
        html = self._run(self._write(self._analysis()), evidence=ev)
        self.assertIn("analyzed against the AI Fluency framework", html)
        self.assertIn("UNIQUE-VERDICT-TOKEN", html)

    def test_evidence_binding_mismatch_rejects_and_does_not_leak(self):
        # Evidence built from DIFFERENT data: the fingerprint won't match this run, so even a
        # well-formed analysis is refused — this is what stops one person's verdict leaking.
        other = tempfile.mkdtemp()
        write_session(other, "s.jsonl", [user_text("an entirely different person's session"),
                                         user_text("with different prompts entirely")])
        foreign_ev = self._evidence_for(other)
        html = self._run(self._write(self._analysis()), evidence=foreign_ev)
        self.assertNotIn("UNIQUE-VERDICT-TOKEN", html)
        self.assertNotIn("analyzed against the AI Fluency framework", html)
        self.assertIn("Deterministic report only", html)

    def test_evidence_binding_allows_active_session_append(self):
        ev = self._evidence_for(self.tmp)
        with open(os.path.join(self.tmp, "s.jsonl"), "a", encoding="utf-8") as fh:
            fh.write(user_text("now render the final report") + "\n")
            fh.write(user_text("thanks, open it for me") + "\n")
        html = self._run(self._write(self._analysis()), evidence=ev)
        self.assertIn("analyzed against the AI Fluency framework", html)
        self.assertIn("UNIQUE-VERDICT-TOKEN", html)

    def test_evidence_binding_rejects_foreign_even_when_current_has_more_prompts(self):
        other = tempfile.mkdtemp()
        write_session(other, "s.jsonl", [user_text("completely unrelated prompt from another user")])
        foreign_ev = self._evidence_for(other)
        with open(os.path.join(self.tmp, "s.jsonl"), "a", encoding="utf-8") as fh:
            fh.write(user_text("one more prompt in my session") + "\n")
        html = self._run(self._write(self._analysis()), evidence=foreign_ev)
        self.assertNotIn("UNIQUE-VERDICT-TOKEN", html)
        self.assertIn("Deterministic report only", html)

    def test_evidence_binding_rejects_excessive_drift(self):
        ev = self._evidence_for(self.tmp)
        with open(os.path.join(self.tmp, "s.jsonl"), "a", encoding="utf-8") as fh:
            for i in range(30):
                fh.write(user_text(f"much later prompt number {i}") + "\n")
        html = self._run(self._write(self._analysis()), evidence=ev)
        self.assertNotIn("UNIQUE-VERDICT-TOKEN", html)
        self.assertIn("Deterministic report only", html)

    def test_evidence_binding_rejects_cross_source_even_on_additive_growth(self):
        ev = self._evidence_for(self.tmp)
        with open(ev, encoding="utf-8") as fh:
            ev_data = json.load(fh)
        ev_data["source"] = "codex"
        with open(ev, "w", encoding="utf-8") as fh:
            json.dump(ev_data, fh)
        with open(os.path.join(self.tmp, "s.jsonl"), "a", encoding="utf-8") as fh:
            fh.write(user_text("active session follow up") + "\n")
        html = self._run(self._write(self._analysis()), evidence=ev)
        self.assertNotIn("UNIQUE-VERDICT-TOKEN", html)
        self.assertIn("Deterministic report only", html)


class TestNoTemplateMisframing(unittest.TestCase):
    """The deterministic report's generic teaching examples must be labeled as generic,
    and each user's report must carry that user's own evidence, not a shared template."""

    def _report_for(self, prompts):
        d = tempfile.mkdtemp()
        write_session(d, "s.jsonl", [user_text(p) for p in prompts])
        out = os.path.join(d, "r.html")
        rc = insight.main([d, "--html-v1", "--no-open", "-o", out])
        self.assertEqual(rc, 0)
        with open(out, encoding="utf-8") as fh:
            return fh.read()

    def test_generic_examples_are_labeled_not_personalized(self):
        html = self._report_for(["fix it", "do the thing", "make it work", "change that"])
        # the canned before/after pairs must be explicitly flagged as not-from-your-sessions
        self.assertIn("not</b> from your sessions", html)

    def test_two_different_users_get_their_own_evidence(self):
        a = self._report_for(["fix the frobnicator", "fix the frobnicator now",
                              "update the frobnicator", "redo the frobnicator"])
        b = self._report_for(["build the gizmotron", "build the gizmotron now",
                              "update the gizmotron", "redo the gizmotron"])
        # each report surfaces its OWN distinctive prompts and not the other user's
        self.assertIn("frobnicator", a)
        self.assertNotIn("gizmotron", a)
        self.assertIn("gizmotron", b)
        self.assertNotIn("frobnicator", b)


class TestPersonalizedGrowthAndQuiet(unittest.TestCase):
    """The finished report must show Opus's TAILORED growth moves (not the generic teaching
    examples), and the measure pass must be silent so the score isn't surfaced early."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        write_session(self.tmp, "s.jsonl", [
            user_text("add a /health endpoint to server.py, only that file, so the LB can probe it"),
            assistant_tool("Read", file_path="/x/server.py"),
            assistant_tool("Edit", file_path="/x/server.py"),
            user_text("run it"),
        ])

    def test_quiet_suppresses_the_score_summary(self):
        out = os.path.join(self.tmp, "r.html")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = insight.main([self.tmp, "--no-open", "--quiet", "-o", out])
        self.assertEqual(rc, 0)
        self.assertNotIn("AI Fluency Score", buf.getvalue())   # nothing surfaced to the user
        self.assertTrue(os.path.exists(out))                   # but the report was still written

    def test_opus_top_growth_replaces_generic_examples(self):
        analysis = {
            "overall_read": "Strong delegator; sharpen your briefs.",
            "skill_map": [
                {"competency": "Delegation", "level": 4, "level_label": "Advanced",
                 "summary": "Hands off whole jobs.", "evidence": ["scoped hand-off"], "next_move": "name intent"},
                {"competency": "Description", "level": 2, "level_label": "Developing",
                 "summary": "Terse.", "evidence": ["'run it'"], "next_move": "name a file + a constraint"},
                {"competency": "Discernment", "level": 3, "level_label": "Proficient",
                 "summary": "Reads first.", "evidence": ["read before edit"], "next_move": "verify after edits"},
                {"competency": "Diligence", "level": 3, "level_label": "Proficient",
                 "summary": "Owns sequencing.", "evidence": ["phase gate"], "next_move": "tear down"},
            ],
            "top_growth": [
                {"title": "Put a finish line on every hand-off", "why": "Your intent rate is low",
                 "how": "name what 'done' looks like",
                 "example_before": "run it",
                 "example_after": "TAILORED-REWRITE-TOKEN: run the server.py tests and paste the output"},
            ],
            "strengths": ["clear delegation"],
        }
        ap = os.path.join(self.tmp, "an.json")
        with open(ap, "w", encoding="utf-8") as fh:
            json.dump(analysis, fh)
        out = os.path.join(self.tmp, "r.html")
        rc = insight.main([self.tmp, "--analysis", ap, "--no-open", "-o", out])
        self.assertEqual(rc, 0)
        with open(out, encoding="utf-8") as fh:
            html = fh.read()
        # the personalized growth card is rendered, with Opus's tailored rewrite of a real prompt
        self.assertIn("TAILORED-REWRITE-TOKEN", html)
        self.assertIn("written for you", html)
        self.assertIn("How to write it instead", html)
        # and the generic stock example is NOT in the improve section anymore
        self.assertNotIn("session cookie", html)

    def test_without_analysis_generic_examples_are_present_but_labeled(self):
        out = os.path.join(self.tmp, "r.html")
        rc = insight.main([self.tmp, "--html-v1", "--no-open", "-o", out])
        self.assertEqual(rc, 0)
        with open(out, encoding="utf-8") as fh:
            html = fh.read()
        # no AI ran -> the generic teaching examples appear, explicitly flagged as generic
        self.assertIn("not</b> from your sessions", html)


def desktop_rec(**kw):
    return json.dumps(kw)


def write_desktop_session(root, session_dir, records, init_cwd="/Users/someone/Work/myproj"):
    d = os.path.join(root, "acct-1", "ws-1", session_dir)
    os.makedirs(d, exist_ok=True)
    lines = [desktop_rec(type="system", subtype="init", cwd=init_cwd,
                         session_id=session_dir, _audit_timestamp="2026-03-01T09:00:00Z")]
    lines += records
    return write_session(d, "audit.jsonl", lines)


class TestClaudeDesktopAdapter(unittest.TestCase):
    """The Cowork adapter: audit.jsonl parsing, de-contamination, and archive identity."""

    def _fixture(self, root):
        return write_desktop_session(root, "local_aaa", [
            desktop_rec(type="user", _audit_timestamp="2026-03-01T09:00:10Z",
                        message={"role": "user", "content":
                                 "<uploaded_files>x.csv</uploaded_files>refactor the export "
                                 "module in `export.py` so it must stream rows"}),
            desktop_rec(type="assistant", _audit_timestamp="2026-03-01T09:00:40Z",
                        message={"role": "assistant", "content": [
                            {"type": "tool_use", "name": "Read",
                             "input": {"file_path": "/tmp/w/export.py"}}]}),
            desktop_rec(type="assistant", _audit_timestamp="2026-03-01T09:01:00Z",
                        message={"role": "assistant", "content": [
                            {"type": "tool_use", "name": "mcp__workspace__bash",
                             "input": {"command": "python3 -m pytest -q"}}]}),
            # Nested subagent turns inlined by Cowork — never the user's own prompting.
            desktop_rec(type="user", parent_tool_use_id="tu_1",
                        _audit_timestamp="2026-03-01T09:01:10Z",
                        message={"role": "user", "content": "subagent inner prompt"}),
            desktop_rec(type="assistant", parent_tool_use_id="tu_1",
                        _audit_timestamp="2026-03-01T09:01:20Z",
                        message={"role": "assistant", "content": [
                            {"type": "tool_use", "name": "Edit",
                             "input": {"file_path": "/tmp/w/inner.py"}}]}),
            desktop_rec(type="user", isReplay=True, _audit_timestamp="2026-03-01T09:01:30Z",
                        message={"role": "user", "content": "replayed prompt"}),
            desktop_rec(type="rate_limit_event", _audit_timestamp="2026-03-01T09:01:40Z"),
            desktop_rec(type="result", _audit_timestamp="2026-03-01T09:02:00Z", num_turns=6,
                        permission_denials=[{"tool_name": "Bash"}, {"tool_name": "Write"}]),
        ])

    def test_parses_audit_fixture(self):
        with tempfile.TemporaryDirectory() as td:
            self._fixture(td)
            files = insight.ClaudeDesktopAdapter.discover(td)
            self.assertEqual(len(files), 1)
            corpus = insight.parse(files, insight.ClaudeDesktopAdapter)
            # One real prompt: uploaded-files manifest stripped, subagent/replay turns dropped.
            self.assertEqual(len(corpus.real_prompts), 1)
            self.assertTrue(corpus.real_prompts[0]["text"].startswith("refactor the export"))
            self.assertNotIn("<uploaded_files>", corpus.real_prompts[0]["text"])
            self.assertEqual(corpus.filtered["subagent turns"], 1)
            self.assertEqual(corpus.filtered["replays"], 1)
            # Project comes from the init record's cwd; session id from the local_ folder.
            self.assertEqual(corpus.projects, {"myproj"})
            self.assertIn("local_aaa", corpus.sessions)
            # mcp__workspace__bash de-namespaces to bash and carries its command; the nested
            # subagent's Edit is NOT counted.
            self.assertEqual(corpus.tool_usage.get("bash"), 1)
            self.assertNotIn("Edit", corpus.tool_usage)
            timeline = corpus.sessions["local_aaa"]["timeline"]
            self.assertIn({"kind": "tool", "name": "bash", "file": None,
                           "cmd": "python3 -m pytest -q"}, timeline)
            # Permission denials surface as a Discernment signal.
            self.assertEqual(corpus.signals["permission_denials"], 2)
            # _audit_timestamp drives active time (120s span, no gap over the cap).
            self.assertAlmostEqual(corpus.active_seconds, 120.0, places=3)

    def test_sandbox_cwd_labels_as_claude_desktop(self):
        # Cowork's managed per-session sandbox (…/local_<uuid>/outputs) carries no project
        # signal — it must not surface a misleading "outputs" project.
        with tempfile.TemporaryDirectory() as td:
            sandbox = os.path.join(
                os.path.expanduser(insight._DESKTOP_ROOT), "acct", "ws", "local_zzz", "outputs")
            p = write_desktop_session(td, "local_zzz", [
                desktop_rec(type="user", _audit_timestamp="2026-03-01T09:00:10Z",
                            message={"role": "user", "content": "hello world prompt"})],
                init_cwd=sandbox)
            self.assertEqual(insight.ClaudeDesktopAdapter._project_of(p), "claude-desktop")

    def test_archive_keeps_desktop_sessions_distinct(self):
        with tempfile.TemporaryDirectory() as td:
            live, arch = os.path.join(td, "live"), os.path.join(td, "arch")
            p1 = write_desktop_session(live, "local_aaa", [
                desktop_rec(type="user", _audit_timestamp="2026-03-01T09:00:10Z",
                            message={"role": "user", "content": "prompt one"})])
            p2 = write_desktop_session(live, "local_bbb", [
                desktop_rec(type="user", _audit_timestamp="2026-03-02T09:00:10Z",
                            message={"role": "user", "content": "prompt two"})])
            new, updated = insight.archive_transcripts([p1, p2], arch)
            self.assertEqual((new, updated), (2, 0))
            arch_files = sorted(glob.glob(os.path.join(arch, "**", "audit.jsonl"), recursive=True))
            self.assertEqual(len(arch_files), 2)   # one per local_<uuid> folder, no collision
            # Dedupe across live + archive keeps both sessions (keyed on the session folder,
            # not the shared audit.jsonl basename), preferring the larger copy.
            merged = insight._dedupe_sessions([p1, p2] + arch_files)
            self.assertEqual(len(merged), 2)
            corpus = insight.parse(merged, insight.ClaudeDesktopAdapter)
            self.assertEqual(len(corpus.sessions), 2)

    def test_sources_do_not_cross_contaminate(self):
        with tempfile.TemporaryDirectory() as td:
            # A directory holding both formats — e.g. a mixed archive.
            os.makedirs(os.path.join(td, "projA"), exist_ok=True)
            write_session(os.path.join(td, "projA"), "sess-1.jsonl",
                          [user_text("claude code prompt")])
            write_desktop_session(td, "local_ccc", [
                desktop_rec(type="user", _audit_timestamp="2026-03-01T09:00:10Z",
                            message={"role": "user", "content": "cowork prompt"})])
            cc = insight.ClaudeCodeAdapter.discover(td)
            dt = insight.ClaudeDesktopAdapter.discover(td)
            self.assertEqual([os.path.basename(p) for p in cc], ["sess-1.jsonl"])
            self.assertEqual([os.path.basename(p) for p in dt], ["audit.jsonl"])
            # An explicitly named single file is still honored, whatever its basename.
            explicit = insight.ClaudeDesktopAdapter.discover(dt[0])
            self.assertEqual(explicit, [dt[0]])

    def test_source_flag_end_to_end_json(self):
        with tempfile.TemporaryDirectory() as td:
            self._fixture(td)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = insight.main(["--source", "claude-desktop", td, "--json-v1", "--no-open"])
            self.assertEqual(rc, 0)
            payload = json.loads(buf.getvalue())
            self.assertEqual(payload["source"], "claude-desktop")
            self.assertEqual(payload["data_ingested"]["real_prompts"], 1)


def codex_rec(typ, ts="2026-04-01T10:00:00.000Z", **payload):
    return json.dumps({"timestamp": ts, "type": typ, "payload": payload})


def write_codex_rollout(root, name="rollout-2026-04-01T10-00-00-abc.jsonl", records=None):
    os.makedirs(root, exist_ok=True)
    return write_session(root, name, records or [])


class TestCodexAdapter(unittest.TestCase):
    """The Codex adapter: rollout parsing, tool mapping, and honest Context masking."""

    def _fixture(self, root):
        return write_codex_rollout(root, records=[
            codex_rec("session_meta", ts="2026-04-01T10:00:00.000Z",
                      id="sess-codex-1", cwd="/Users/someone/Work/myrepo",
                      git={"repository_url": "https://github.com/someone/myrepo.git"}),
            codex_rec("turn_context", ts="2026-04-01T10:00:01.000Z", cwd="/Users/someone/Work/myrepo"),
            codex_rec("response_item", ts="2026-04-01T10:00:05.000Z", type="message", role="user",
                      content=[{"type": "input_text",
                                "text": "add a --dry-run flag to sync.py, it must not write anything"}]),
            codex_rec("response_item", ts="2026-04-01T10:00:06.000Z", type="message", role="developer",
                      content=[{"type": "input_text", "text": "harness instructions blob"}]),
            codex_rec("response_item", ts="2026-04-01T10:00:20.000Z", type="function_call",
                      name="exec_command", arguments=json.dumps({"cmd": "python3 -m pytest -q",
                                                                 "workdir": "/Users/someone/Work/myrepo"})),
            codex_rec("response_item", ts="2026-04-01T10:00:40.000Z", type="custom_tool_call",
                      name="apply_patch", input="*** Begin Patch\n*** Add File: /Users/someone/Work/myrepo/flag.py\n+x\n*** Update File: /Users/someone/Work/myrepo/sync.py\n*** End Patch"),
            codex_rec("response_item", ts="2026-04-01T10:01:00.000Z", type="function_call",
                      name="update_plan", arguments=json.dumps({"plan": [{"step": "s"}]})),
            codex_rec("response_item", ts="2026-04-01T10:01:10.000Z", type="web_search_call",
                      action={"query": "argparse store_true"}),
            codex_rec("response_item", ts="2026-04-01T10:01:20.000Z", type="reasoning",
                      encrypted_content="opaque"),
            codex_rec("event_msg", ts="2026-04-01T10:01:30.000Z", type="token_count"),
        ])

    def test_parses_rollout_fixture(self):
        with tempfile.TemporaryDirectory() as td:
            self._fixture(td)
            files = insight.CodexAdapter.discover(td)
            self.assertEqual(len(files), 1)
            corpus = insight.parse(files, insight.CodexAdapter)
            self.assertEqual(len(corpus.real_prompts), 1)
            self.assertIn("--dry-run", corpus.real_prompts[0]["text"])
            self.assertEqual(corpus.filtered["system"], 1)          # developer prose dropped
            self.assertEqual(corpus.projects, {"myrepo"})           # from the git repo url
            self.assertIn("sess-codex-1", corpus.sessions)          # from session_meta.id
            self.assertEqual(corpus.tool_usage.get("bash"), 1)
            self.assertEqual(corpus.tool_usage.get("write"), 1)     # Add File
            self.assertEqual(corpus.tool_usage.get("edit"), 1)      # Update File
            self.assertEqual(corpus.tool_usage.get("enterplanmode"), 1)
            self.assertEqual(corpus.tool_usage.get("web_search"), 1)
            self.assertEqual(corpus.delegation_events, 1)           # update_plan
            timeline = corpus.sessions["sess-codex-1"]["timeline"]
            bash = [t for t in timeline if t["kind"] == "tool" and t["name"] == "bash"]
            self.assertEqual(bash[0]["cmd"], "python3 -m pytest -q")
            # Absolute home paths in patch targets are scrubbed at the corpus boundary.
            edits = [t for t in timeline if t["kind"] == "tool" and t["name"] in ("edit", "write")]
            for t in edits:
                self.assertFalse(str(t["file"]).startswith("/Users/"), t)
                self.assertTrue(str(t["file"]).startswith("~/"), t)
            # Active time covers the full 90s span of ticks (no gap over the cap).
            self.assertAlmostEqual(corpus.active_seconds, 90.0, places=3)

    def test_context_is_masked_and_weights_renormalize(self):
        with tempfile.TemporaryDirectory() as td:
            self._fixture(td)
            corpus = insight.parse(insight.CodexAdapter.discover(td), insight.CodexAdapter)
            result = insight.analyze(corpus, insight.CodexAdapter.capabilities)
            self.assertEqual(result["na_dims"], ["Context"])
            self.assertNotIn("Context", result["measurable"])
            measurable = result["measurable"]
            wsum = sum(insight.WEIGHTS[n] for n in measurable)
            expect = round(sum(insight.WEIGHTS[n] * result["shrunk"][n] for n in measurable) / wsum)
            self.assertEqual(result["overall"], expect)
            # The action plan never coaches an unmeasured dimension.
            cards, strength = insight.build_action_plan(corpus, result)
            self.assertNotIn("Context", [c["dim"] for c in cards])
            self.assertNotEqual(strength, "Context")

    def test_evidence_and_html_surface_masking_without_leaks(self):
        with tempfile.TemporaryDirectory() as td:
            self._fixture(td)
            corpus = insight.parse(insight.CodexAdapter.discover(td), insight.CodexAdapter)
            result = insight.analyze(corpus, insight.CodexAdapter.capabilities)
            cards, strength = insight.build_action_plan(corpus, result)
            bundle = insight.build_evidence(corpus, result, cards, None,
                                            source="codex",
                                            capabilities=insight.CodexAdapter.capabilities)
            self.assertEqual(bundle["schema"], "claude-insight-evidence/1")   # unchanged
            self.assertEqual(bundle["source"], "codex")
            self.assertEqual(bundle["not_measurable"], ["Context"])
            self.assertFalse(bundle["capabilities"]["reads"])
            self.assertNotIn("/Users/", json.dumps(bundle))
            html = insight.build_html(corpus, result, cards, strength, source="codex")
            self.assertIn("not measurable", html)
            self.assertIn("codex", html)

    def test_source_flag_end_to_end_json(self):
        with tempfile.TemporaryDirectory() as td:
            self._fixture(td)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = insight.main(["--source", "codex", td, "--json-v1", "--no-open"])
            self.assertEqual(rc, 0)
            payload = json.loads(buf.getvalue())
            self.assertEqual(payload["source"], "codex")
            self.assertEqual(payload["not_measurable"], ["Context"])
            self.assertEqual(payload["data_ingested"]["real_prompts"], 1)


def _cursor_bubble(composer, bid, **kw):
    return (f"bubbleId:{composer}:{bid}", json.dumps(kw))


def build_cursor_db(path, with_headers=True, composers=None, bubbles=None, headers=None):
    import sqlite3 as sq
    conn = sq.connect(path)
    conn.execute("CREATE TABLE cursorDiskKV (key TEXT PRIMARY KEY, value BLOB)")
    if with_headers:
        conn.execute("CREATE TABLE composerHeaders (composerId TEXT PRIMARY KEY, workspaceId TEXT,"
                     " createdAt INTEGER, lastUpdatedAt INTEGER, isArchived INTEGER,"
                     " isSubagent INTEGER, recency INTEGER, checkpointAt INTEGER, value TEXT)")
        for h in headers or []:
            conn.execute("INSERT INTO composerHeaders (composerId, createdAt, isSubagent) VALUES (?,?,?)",
                         (h["id"], h.get("createdAt", 0), h.get("isSubagent", 0)))
    for cid, data in (composers or {}).items():
        conn.execute("INSERT INTO cursorDiskKV VALUES (?,?)",
                     (f"composerData:{cid}", json.dumps(data)))
    for key, value in bubbles or []:
        conn.execute("INSERT INTO cursorDiskKV VALUES (?,?)", (key, value))
    conn.commit()
    conn.close()
    return path


class TestCursorAdapter(unittest.TestCase):
    """The Cursor adapter: composer/bubble parsing from a synthetic state.vscdb,
    subagent exclusion, chat-only masking, and no-path-leaks."""

    def _agent_db(self, td, with_headers=True):
        ws = {"workspaceIdentifier": {"uri": {"fsPath": "/Users/someone/Work/webapp"}}}
        composers = {
            "c1": dict(ws, composerId="c1", unifiedMode="agent",
                       fullConversationHeadersOnly=[
                           {"bubbleId": "b1", "type": 1}, {"bubbleId": "b2", "type": 2},
                           {"bubbleId": "b3", "type": 2}, {"bubbleId": "b4", "type": 1}],
                       subagentComposerIds=["c_sub"]),
            "c2": dict(ws, composerId="c2", unifiedMode="chat",
                       fullConversationHeadersOnly=[{"bubbleId": "b5", "type": 1}]),
            "c_sub": dict(ws, composerId="c_sub", unifiedMode="agent",
                          fullConversationHeadersOnly=[{"bubbleId": "b6", "type": 1}]),
        }
        bubbles = [
            _cursor_bubble("c1", "b1", type=1, createdAt="2026-05-01T09:00:00.000Z",
                           text="rename the export function in `api.ts`, keep the old name as an alias"),
            _cursor_bubble("c1", "b2", type=2, createdAt="2026-05-01T09:00:30.000Z",
                           toolFormerData={"name": "run_terminal_cmd", "status": "completed",
                                           "params": json.dumps({"command": "npm test"})}),
            _cursor_bubble("c1", "b3", type=2, createdAt="2026-05-01T09:01:00.000Z",
                           toolFormerData={"name": "edit_file", "status": "completed",
                                           "userDecision": "rejected",
                                           "params": json.dumps(
                                               {"target_file": "/Users/someone/Work/webapp/api.ts"})}),
            _cursor_bubble("c1", "b4", type=1, createdAt="2026-05-01T09:02:00.000Z",
                           text="no, keep the alias exported too"),
            _cursor_bubble("c2", "b5", type=1, createdAt="2026-05-02T10:00:00.000Z",
                           text="explain what a WAL file is"),
            _cursor_bubble("c_sub", "b6", type=1, createdAt="2026-05-01T09:03:00.000Z",
                           text="subagent inner prompt"),
        ]
        headers = [{"id": "c1", "createdAt": 1}, {"id": "c2", "createdAt": 2},
                   {"id": "c_sub", "createdAt": 3, "isSubagent": 1}]
        return build_cursor_db(os.path.join(td, "state.vscdb"), with_headers=with_headers,
                               composers=composers, bubbles=bubbles, headers=headers)

    def _check_agent_db(self, td, db):
        corpus = insight.parse([db], insight.CursorAdapter)
        # c1 (2 prompts) + c2 (1 prompt); the subagent composer is excluded entirely.
        self.assertEqual(len(corpus.real_prompts), 3)
        self.assertNotIn("c_sub", corpus.sessions)
        self.assertEqual(corpus.projects, {"webapp"})
        self.assertEqual(corpus.tool_usage.get("bash"), 1)
        self.assertEqual(corpus.tool_usage.get("edit"), 1)
        timeline = corpus.sessions["c1"]["timeline"]
        bash = [t for t in timeline if t["kind"] == "tool" and t["name"] == "bash"]
        self.assertEqual(bash[0]["cmd"], "npm test")
        edits = [t for t in timeline if t["kind"] == "tool" and t["name"] == "edit"]
        self.assertEqual(edits[0]["file"], "~/Work/webapp/api.ts")   # home path scrubbed
        self.assertEqual(corpus.signals["tool_rejections"], 1)       # userDecision: rejected
        self.assertGreater(corpus.active_seconds, 0)                 # bubbles carry createdAt
        # Agent data present -> full capabilities, nothing masked.
        caps = insight.CursorAdapter.capabilities_observed(corpus)
        self.assertEqual(insight.analyze(corpus, caps)["na_dims"], [])

    def test_parses_agent_db_via_composer_headers(self):
        with tempfile.TemporaryDirectory() as td:
            self._check_agent_db(td, self._agent_db(td, with_headers=True))

    def test_parses_agent_db_without_headers_table(self):
        # Pre-3.x fallback: composerData scan + subagentComposerIds exclusion.
        with tempfile.TemporaryDirectory() as td:
            self._check_agent_db(td, self._agent_db(td, with_headers=False))

    def test_chat_only_db_masks_tool_dimensions(self):
        with tempfile.TemporaryDirectory() as td:
            ws = {"workspaceIdentifier": {"uri": {"fsPath": "/Users/someone/Work/notes"}}}
            db = build_cursor_db(
                os.path.join(td, "state.vscdb"),
                composers={"c9": dict(ws, unifiedMode="chat", fullConversationHeadersOnly=[
                    {"bubbleId": "b1", "type": 1}])},
                bubbles=[_cursor_bubble("c9", "b1", type=1,
                                        createdAt="2026-05-02T10:00:00.000Z",
                                        text="how do I profile a slow query so I can fix the index")],
                headers=[{"id": "c9"}])
            corpus = insight.parse([db], insight.CursorAdapter)
            caps = insight.CursorAdapter.capabilities_observed(corpus)
            result = insight.analyze(corpus, caps)
            self.assertEqual(result["na_dims"], ["Verification", "Context", "Toolcraft"])
            self.assertEqual(result["measurable"], ["Direction", "Iteration"])
            wsum = sum(insight.WEIGHTS[n] for n in result["measurable"])
            expect = round(sum(insight.WEIGHTS[n] * result["shrunk"][n]
                               for n in result["measurable"]) / wsum)
            self.assertEqual(result["overall"], expect)

    def test_wal_sidecar_is_read(self):
        # A whole session committed only to the -wal (writer still open, like a running
        # Cursor) must be visible — the copy brings the sidecar along.
        import sqlite3 as sq
        with tempfile.TemporaryDirectory() as td:
            db = self._agent_db(td, with_headers=True)
            conn = sq.connect(db)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("INSERT INTO composerHeaders (composerId, createdAt, isSubagent) "
                         "VALUES ('c3', 9, 0)")
            conn.execute("INSERT INTO cursorDiskKV VALUES (?,?)", (
                "composerData:c3",
                json.dumps({"composerId": "c3", "unifiedMode": "agent",
                            "workspaceIdentifier": {"uri": {"fsPath": "/Users/someone/Work/webapp"}},
                            "fullConversationHeadersOnly": [{"bubbleId": "b7", "type": 1}]})))
            conn.execute("INSERT INTO cursorDiskKV VALUES (?,?)", _cursor_bubble(
                "c3", "b7", type=1, createdAt="2026-05-02T10:05:00.000Z",
                text="new session committed to the WAL only"))
            conn.commit()   # writer stays open: rows live in state.vscdb-wal, not the main file
            self.assertTrue(os.path.exists(db + "-wal"))
            corpus = insight.parse([db], insight.CursorAdapter)
            texts = " ".join(p["text"] for p in corpus.real_prompts)
            self.assertIn("committed to the WAL", texts)
            self.assertIn("c3", corpus.sessions)
            conn.close()


class TestCombinedAnalysis(unittest.TestCase):
    """--source all: one score, one profile, honestly assembled per dimension."""

    def _claude_corpus(self, td):
        d = os.path.join(td, "cc", "projA")
        os.makedirs(d, exist_ok=True)
        write_session(d, "sess-cc1.jsonl", [
            user_text("fix `login()` in auth.py so it must only accept POST",
                      ts="2026-06-01T10:00:00Z"),
            assistant_tool("Read", ts="2026-06-01T10:00:20Z", file_path="/tmp/a/auth.py"),
            assistant_tool("Edit", ts="2026-06-01T10:00:40Z", file_path="/tmp/a/auth.py"),
            assistant_tool("Bash", ts="2026-06-01T10:01:00Z", command="python3 -m pytest -q"),
            user_text("perfect, now add a test for the GET rejection",
                      ts="2026-06-01T10:02:00Z"),
            assistant_tool("Write", ts="2026-06-01T10:02:30Z", file_path="/tmp/a/test_auth.py"),
        ])
        return insight.parse(insight.discover_files(os.path.join(td, "cc")))

    def _codex_corpus(self, td):
        d = os.path.join(td, "cx")
        write_codex_rollout(d, records=[
            codex_rec("session_meta", ts="2026-06-02T10:00:00.000Z", id="sess-cx1",
                      cwd="/Users/someone/Work/tool", git={}),
            codex_rec("response_item", ts="2026-06-02T10:00:05.000Z", type="message",
                      role="user", content=[{"type": "input_text",
                                             "text": "rename the config loader, keep the old import path working"}]),
            # Edits with NO reads: honest for codex (no read tool) but would read as
            # "ungrounded" if naively pooled into a merged Context computation.
            codex_rec("response_item", ts="2026-06-02T10:00:30.000Z", type="custom_tool_call",
                      name="apply_patch",
                      input="*** Begin Patch\n*** Update File: /Users/someone/Work/tool/config.py\n*** End Patch"),
            codex_rec("response_item", ts="2026-06-02T10:01:00.000Z", type="function_call",
                      name="exec_command", arguments=json.dumps({"cmd": "python3 -m pytest -q"})),
        ])
        return insight.parse(insight.CodexAdapter.discover(d), insight.CodexAdapter)

    def _entries(self, td):
        cc = self._claude_corpus(td)
        cx = self._codex_corpus(td)
        r_cc = insight.analyze(cc, insight.ClaudeCodeAdapter.capabilities)
        r_cx = insight.analyze(cx, insight.CodexAdapter.capabilities)
        return [
            {"source": "claude-code", "corpus": cc,
             "caps": insight.ClaudeCodeAdapter.capabilities,
             "overall": r_cc["overall"], "band": r_cc["band"]},
            {"source": "codex", "corpus": cx,
             "caps": insight.CodexAdapter.capabilities,
             "overall": r_cx["overall"], "band": r_cx["band"]},
        ], cc, cx

    def test_masked_source_cannot_poison_a_dimension(self):
        with tempfile.TemporaryDirectory() as td:
            entries, cc, cx = self._entries(td)
            merged, result = insight.analyze_combined(entries)
            # Context is scored over claude-code data ONLY (codex can't observe reads) —
            # exactly the number the claude-code corpus produces on its own...
            solo = insight.analyze(cc)
            self.assertEqual(result["raw"]["Context"], solo["raw"]["Context"])
            self.assertEqual(result["dim_sources"]["Context"], ["claude-code"])
            # ...whereas a naive full-pool Context (codex's read-less edits included)
            # would come out lower. Guard that the naive number really differs.
            naive = insight.analyze(insight.merge_corpora(
                [("claude-code", cc), ("codex", cx)]))
            self.assertLess(naive["raw"]["Context"], solo["raw"]["Context"])
            # Verification, by contrast, pools BOTH sources.
            self.assertEqual(sorted(result["dim_sources"]["Verification"]),
                             ["claude-code", "codex"])

    def test_one_score_one_profile_with_renormalized_weights(self):
        with tempfile.TemporaryDirectory() as td:
            entries, _, _ = self._entries(td)
            merged, result = insight.analyze_combined(entries)
            self.assertTrue(result["combined"])
            self.assertEqual(result["na_dims"], [])   # every dim observed by someone
            wsum = sum(insight.WEIGHTS[n] for n in result["measurable"])
            expect = round(sum(insight.WEIGHTS[n] * result["shrunk"][n]
                               for n in result["measurable"]) / wsum)
            self.assertEqual(result["overall"], expect)
            self.assertIn("label", result["archetype"])      # exactly one profile
            self.assertEqual(len(result["sources"]), 2)      # per-source panel data
            names = {s["source"] for s in result["sources"]}
            self.assertEqual(names, {"claude-code", "codex"})
            codex_row = next(s for s in result["sources"] if s["source"] == "codex")
            self.assertEqual(codex_row["not_measurable"], ["Context"])

    def test_combined_evidence_tags_prompts_and_fingerprints_merged_set(self):
        with tempfile.TemporaryDirectory() as td:
            entries, cc, _ = self._entries(td)
            merged, result = insight.analyze_combined(entries)
            self.assertTrue(all(p.get("source") for p in merged.real_prompts))
            cards, _ = insight.build_action_plan(merged, result)
            bundle = insight.build_evidence(merged, result, cards, None,
                                            source="combined",
                                            capabilities={"prompts": True, "edits": True,
                                                          "verify": True, "reads": True,
                                                          "delegation": True})
            self.assertEqual(bundle["schema"], "claude-insight-evidence/1")
            self.assertEqual(bundle["source"], "combined")
            self.assertEqual({s["source"] for s in bundle["sources"]},
                             {"claude-code", "codex"})
            self.assertTrue(all(s.get("source") for s in bundle["behavior"]["sample_prompts"]))
            # The fingerprint binds to the MERGED prompt set, not any single source's.
            self.assertEqual(result["fingerprint"], insight._run_fingerprint(merged))
            self.assertNotEqual(result["fingerprint"], insight._run_fingerprint(cc))

    def test_source_all_end_to_end_writes_one_report(self):
        with tempfile.TemporaryDirectory() as td:
            ccdir = os.path.join(td, "cc")
            self._claude_corpus(td)      # writes fixture under td/cc
            desktop_root = os.path.join(td, "desktop-root")
            write_desktop_session(desktop_root, "local_e2e", [
                desktop_rec(type="user", _audit_timestamp="2026-06-03T09:00:10Z",
                            message={"role": "user", "content": "summarize the sprint board"})])
            old_env = os.environ.get("CLAUDE_PROJECTS_DIR")
            saved = (insight._DESKTOP_ROOT, insight._CODEX_ROOTS,
                     insight._CURSOR_GLOBAL, insight._CURSOR_WORKSPACES,
                     insight._ANTIGRAVITY_ROOTS, insight._FX_ROOTS)
            os.environ["CLAUDE_PROJECTS_DIR"] = ccdir
            insight._DESKTOP_ROOT = desktop_root
            insight._CODEX_ROOTS = [os.path.join(td, "no-codex")]
            insight._CURSOR_GLOBAL = os.path.join(td, "no-cursor", "state.vscdb")
            insight._CURSOR_WORKSPACES = os.path.join(td, "no-cursor-ws")
            insight._ANTIGRAVITY_ROOTS = [os.path.join(td, "no-ag")]
            insight._FX_ROOTS = [os.path.join(td, "no-fx")]
            try:
                out = os.path.join(td, "combined.html")
                ev = os.path.join(td, "ev.json")
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = insight.main(["--source", "all", "--json-v1", "--no-open",
                                       "--no-archive", "--archive", os.path.join(td, "arch")])
                self.assertEqual(rc, 0)
                payload = json.loads(buf.getvalue())
                self.assertEqual(payload["source"], "combined")
                self.assertEqual({s["source"] for s in payload["sources"]},
                                 {"claude-code", "claude-desktop"})
                self.assertEqual(payload["data_ingested"]["real_prompts"], 3)
                # HTML mode: exactly ONE report, carrying the source-mix data.
                rc = insight.main(["--source", "all", "-o", out, "--no-open", "--quiet",
                                   "--no-archive", "--archive", os.path.join(td, "arch"),
                                   "--evidence", ev])
                self.assertEqual(rc, 0)
                self.assertTrue(os.path.exists(out))
                self.assertTrue(os.path.exists(ev))
                with open(ev, encoding="utf-8") as fh:
                    self.assertEqual(json.load(fh)["source"], "combined")
            finally:
                if old_env is None:
                    os.environ.pop("CLAUDE_PROJECTS_DIR", None)
                else:
                    os.environ["CLAUDE_PROJECTS_DIR"] = old_env
                (insight._DESKTOP_ROOT, insight._CODEX_ROOTS,
                 insight._CURSOR_GLOBAL, insight._CURSOR_WORKSPACES,
                 insight._ANTIGRAVITY_ROOTS, insight._FX_ROOTS) = saved


class TestClaudeCodeGolden(unittest.TestCase):
    """Locks the claude-code pipeline's output byte-for-byte (adapter-refactor guard).

    The fixture exercises every branch of the claude-code parse path: multi-project
    discovery, subagent exclusion, every de-contamination drop reason, tool extraction
    (incl. MCP de-namespacing, background bash, delegation tools), gap-capped active
    time, and unparseable/typeless records. The golden file was generated from the
    pre-adapter-refactor engine; any behavior drift in the claude-code path fails here.
    Regenerate (only for an INTENTIONAL behavior change) with:
        python3 tests/regen_goldens.py
    """

    maxDiff = None

    @staticmethod
    def build_fixture(root):
        big_paste = "x" * 6100
        a = os.path.join(root, "projA")
        b = os.path.join(root, "projB")
        sub = os.path.join(root, "projA", "subagents")
        for d in (a, b, sub):
            os.makedirs(d, exist_ok=True)
        write_session(a, "sess-aaa.jsonl", [
            user_text("Fix the login flow in `auth.py` — it must only accept POST, "
                      "never GET, so that the session token can't leak into logs.",
                      ts="2026-01-02T10:00:00Z"),
            assistant_tool("Read", ts="2026-01-02T10:00:30Z", file_path="/tmp/app/auth.py"),
            assistant_tool("Edit", ts="2026-01-02T10:01:00Z", file_path="/tmp/app/auth.py"),
            assistant_tool("Bash", ts="2026-01-02T10:01:30Z", command="python3 -m pytest -q"),
            user_tool_result(ts="2026-01-02T10:01:35Z"),
            user_text("no, that's wrong — revert the decorator change and try again",
                      ts="2026-01-02T10:02:00Z"),
            assistant_tool("mcp__abc123__slack_send_message", ts="2026-01-02T10:02:30Z",
                           channel="C1", text="done"),
            _rec(type="assistant", timestamp="2026-01-02T10:06:40Z",
                 message={"role": "assistant", "content": [
                     {"type": "tool_use", "name": "Bash",
                      "input": {"command": "npm run build", "run_in_background": True}}]}),
            assistant_tool("Agent", ts="2026-01-02T10:07:10Z", prompt="review the diff"),
            "this line is not json {",
            _rec(type="summary", timestamp="2026-01-02T10:12:10Z", summary="compacted"),
        ])
        write_session(a, "sess-bbb.jsonl", [
            user_text("sidechain question", ts="2026-01-03T09:00:00Z", isSidechain=True),
            user_text("meta note", ts="2026-01-03T09:00:10Z", isMeta=True),
            user_text("<system-reminder>injected harness text</system-reminder>",
                      ts="2026-01-03T09:00:20Z"),
            user_text("   ", ts="2026-01-03T09:00:30Z"),
            user_text(big_paste, ts="2026-01-03T09:00:40Z"),
            user_text("add tests for the parser edge cases", ts="2026-01-03T09:01:00Z"),
            assistant_tool("Write", ts="2026-01-03T09:01:30Z",
                           file_path="/tmp/app/tests/test_parser.py"),
        ])
        write_session(b, "sess-ccc.jsonl", [
            user_text("I need a CSV export so that finance can reconcile invoices",
                      ts="2026-02-01T15:00:00Z"),
            assistant_tool("Grep", ts="2026-02-01T15:00:20Z", pattern="invoice"),
            assistant_tool("Edit", ts="2026-02-01T15:00:40Z", file_path="/tmp/app/export.py"),
            user_text("perfect, exactly what I wanted", ts="2026-02-01T15:01:00Z"),
        ])
        write_session(sub, "sub-xyz.jsonl", [
            user_text("subagent transcript prompt — must be excluded by discovery",
                      ts="2026-02-02T08:00:00Z"),
        ])
        return root

    @staticmethod
    def snapshot(corpus, result):
        def stable(x):
            # Floats are compared at 9 decimal places: 1-ulp differences between Python
            # builds (e.g. 3.9 vs 3.14 on Toolcraft evenness) are not behavior drift.
            if isinstance(x, float):
                return round(x, 9)
            if isinstance(x, dict):
                return {k: stable(v) for k, v in x.items()}
            if isinstance(x, (list, tuple)):
                return [stable(v) for v in x]
            return x
        return json.loads(json.dumps(stable({
            "files": corpus.files,
            "projects": sorted(corpus.projects),
            "total_bytes": corpus.total_bytes,
            "user_records": corpus.user_records,
            "filtered": dict(corpus.filtered),
            "real_prompts": corpus.real_prompts,
            "tool_usage": dict(corpus.tool_usage),
            "total_tool_calls": corpus.total_tool_calls,
            "delegation_events": corpus.delegation_events,
            "first_ts": corpus.first_ts.isoformat() if corpus.first_ts else None,
            "last_ts": corpus.last_ts.isoformat() if corpus.last_ts else None,
            "active_seconds": round(corpus.active_seconds, 6),
            "sessions": corpus.sessions,
            "analysis": result,
        })))

    def test_pipeline_matches_pre_refactor_golden(self):
        golden_path = os.path.join(os.path.dirname(__file__), "goldens_claude_code.json")
        with open(golden_path, encoding="utf-8") as fh:
            golden = json.load(fh)
        with tempfile.TemporaryDirectory() as td:
            self.build_fixture(td)
            files = insight.discover_files(td)
            # Discovery must skip the subagents/ transcript but keep the three sessions.
            self.assertEqual([os.path.basename(f) for f in files],
                             ["sess-aaa.jsonl", "sess-bbb.jsonl", "sess-ccc.jsonl"])
            corpus = insight.parse(files)
            result = insight.analyze(corpus)
            self.assertEqual(self.snapshot(corpus, result), golden)


class TestReportLearningUXAndFixes(unittest.TestCase):
    """Learning-first report layout, unified skill map, Your Best Prompts, and bug fixes."""

    def test_learning_first_order_and_single_skill_map(self):
        with tempfile.TemporaryDirectory() as td:
            write_session(td, "s.jsonl", [
                user_text("Refactor `auth.py` so login only accepts POST, because GET leaks tokens, then run pytest tests/test_auth.py"),
                assistant_tool("Read", file_path="/x/auth.py"),
                assistant_tool("Edit", file_path="/x/auth.py"),
                assistant_tool("Bash", command="pytest tests/test_auth.py"),
                user_text("fix the footer"),
            ])
            corpus = insight.parse(insight.discover_files(td))
            result = insight.analyze(corpus)
            cards, strength = insight.build_action_plan(corpus, result)

            # Deterministic report: coaching first, best prompts next, ONE skill map, data at bottom.
            det_html = insight.build_html(corpus, result, cards, strength)
            self.assertNotIn("var(--card)", det_html)
            self.assertIn("Start here", det_html)
            self.assertIn("Your best prompts", det_html)
            self.assertNotIn("<h3>The five dimensions</h3>", det_html)
            self.assertEqual(det_html.count("<h3>Your skill map</h3>"), 1)
            self.assertLess(det_html.index("What to improve"), det_html.index("Your best prompts"))
            self.assertLess(det_html.index("Your best prompts"), det_html.index("Your skill map"))
            self.assertLess(det_html.index("Your skill map"), det_html.index("How much data this is based on"))

            # AI report: Opus overall_read replaces build_assessment, ONE 4D skill map (no duplicate deterministic map).
            analysis = {
                "overall_read": "COACH-SUMMARY-ONLY: crisp briefs on auth, watch short nudges.",
                "skill_map": [
                    {"competency": "Delegation", "level": 3, "level_label": "Proficient",
                     "summary": "Scopes tasks cleanly.", "evidence": ["auth.py refactor"], "next_move": "use plan mode on multi-file changes"},
                ],
                "top_growth": [
                    {"title": "Anchor quick UI tweaks", "why": "short nudges make the agent guess",
                     "how": "name the file and check", "example_before": "fix the footer",
                     "example_after": "Fix the footer alignment in footer.css so links wrap cleanly on mobile."},
                ],
                "strengths": ["Pairs file path, rule, and pytest check up front."],
            }
            ai_html = insight.build_html(corpus, result, cards, strength, analysis=analysis)
            self.assertIn("COACH-SUMMARY-ONLY", ai_html)
            self.assertNotIn("<h3>Professional assessment</h3>", ai_html)
            self.assertNotIn("<h3>Your skill map</h3>", ai_html)
            self.assertIn("Skill map — analyzed against the AI Fluency framework", ai_html)
            self.assertLess(ai_html.index("COACH-SUMMARY-ONLY"), ai_html.index("What to improve"))
            self.assertLess(ai_html.index("What to improve"), ai_html.index("Skill map — analyzed"))
            self.assertLess(ai_html.index("Skill map — analyzed"), ai_html.index("How much data this is based on"))

    def test_best_prompts_highlight_reel_and_empty_state(self):
        with tempfile.TemporaryDirectory() as td:
            write_session(td, "s.jsonl", [
                user_text("fix it"),
                user_text("Refactor /Users/alice/app/auth.py so that login must only accept POST, then run pytest tests/test_auth.py"),
                assistant_tool("Read", file_path="/Users/alice/app/auth.py"),
                assistant_tool("Edit", file_path="/Users/alice/app/auth.py"),
                assistant_tool("Bash", command="pytest tests/test_auth.py"),
                user_text("no, revert auth.py right now because it broke login"),
            ])
            corpus = insight.parse(insight.discover_files(td))
            best = insight._best_prompts(corpus)
            self.assertEqual(len(best), 1)
            self.assertIn("~/app/auth.py", best[0]["text"])
            self.assertNotIn("/Users/alice", best[0]["text"])
            self.assertGreaterEqual(len(best[0]["habits"]), 3)
            self.assertIn("Named target", best[0]["habits"])
            self.assertIn("Built-in check", best[0]["habits"])

            # Exported in evidence bundle too
            result = insight.analyze(corpus)
            cards, strength = insight.build_action_plan(corpus, result)
            ev = insight.build_evidence(corpus, result, cards)
            self.assertEqual(len(ev["behavior"]["strong_examples"]), 1)

        # Empty state when prompts are all terse one-liners
        with tempfile.TemporaryDirectory() as td2:
            write_session(td2, "s.jsonl", [user_text("fix it"), user_text("do it")])
            c2 = insight.parse(insight.discover_files(td2))
            self.assertEqual(insight._best_prompts(c2), [])
            r2 = insight.analyze(c2)
            cards2, str2 = insight.build_action_plan(c2, r2)
            html2 = insight.build_html(c2, r2, cards2, str2)
            self.assertIn("No multi-anchor prompts stood out yet", html2)

    def test_build_assessment_is_truthful_and_source_aware(self):
        with tempfile.TemporaryDirectory() as td:
            long_prompt = (
                "Update the billing calculator in `src/billing/invoice.ts` so that tax exemptions "
                "must only apply to verified nonprofit accounts, because enterprise accounts were "
                "getting zero-rated by mistake. Do not touch the Stripe webhook handler, and run "
                "`npm test` to confirm all existing invoice tests still pass."
            )
            write_session(td, "s.jsonl", [
                user_text(long_prompt),
                assistant_tool("Read", file_path="/x/invoice.ts"),
                assistant_tool("Edit", file_path="/x/invoice.ts"),
                assistant_tool("Bash", command="npm test"),
            ])
            corpus = insight.parse(insight.discover_files(td))
            result = insight.analyze(corpus)
            cards, strength = insight.build_action_plan(corpus, result)
            prose = insight.build_assessment(corpus, result, cards, source="cursor")
            self.assertIn("Cursor", prose)
            self.assertNotIn("Claude", prose)
            self.assertNotIn("fast, terse prompts", prose)
            self.assertIn("detailed, context-rich prompts", prose)
            self.assertNotIn("delegation rate stands out", prose)
            html = insight.build_html(corpus, result, cards, strength, source="cursor")
            self.assertNotIn("cleanupPeriodDays", html)
            self.assertNotIn("let Claude pick", html)

    def test_combined_keeps_weak_sources_archive_and_tool_matrix(self):
        with tempfile.TemporaryDirectory() as td:
            ccdir = os.path.join(td, "cc", "projA")
            os.makedirs(ccdir, exist_ok=True)
            write_session(ccdir, "sess-cc1.jsonl", [
                user_text("fix the bug", ts="2026-06-01T10:00:00Z"),
                assistant_tool("Edit", ts="2026-06-01T10:00:40Z", file_path="/tmp/a/auth.py"),
            ])
            desktop_root = os.path.join(td, "desktop-root")
            write_desktop_session(desktop_root, "local_m1", [
                desktop_rec(type="user", _audit_timestamp="2026-06-03T09:00:10Z",
                            message={"role": "user", "content": "fix the report"}),
            ])
            arch_dir = os.path.join(td, "arch")
            old_env = os.environ.get("CLAUDE_PROJECTS_DIR")
            saved = (insight._DESKTOP_ROOT, insight._CODEX_ROOTS,
                     insight._CURSOR_GLOBAL, insight._CURSOR_WORKSPACES,
                     insight._ANTIGRAVITY_ROOTS, insight._FX_ROOTS)
            os.environ["CLAUDE_PROJECTS_DIR"] = os.path.join(td, "cc")
            insight._DESKTOP_ROOT = desktop_root
            insight._CODEX_ROOTS = [os.path.join(td, "no-codex")]
            insight._CURSOR_GLOBAL = os.path.join(td, "no-cursor", "state.vscdb")
            insight._CURSOR_WORKSPACES = os.path.join(td, "no-cursor-ws")
            insight._ANTIGRAVITY_ROOTS = [os.path.join(td, "no-ag")]
            insight._FX_ROOTS = [os.path.join(td, "no-fx")]
            try:
                out = os.path.join(td, "combined.html")
                evp = os.path.join(td, "ev.json")
                rc = insight.main(["--source", "all", "-o", out, "--no-open", "--quiet",
                                   "--archive", arch_dir, "--evidence", evp, "--html-v1"])
                self.assertEqual(rc, 0)
                with open(evp, encoding="utf-8") as fh:
                    ev = json.load(fh)
                # Weak examples carry source tags on combined runs
                dir_weak = ev["behavior"]["weak_examples"]["Direction"]
                self.assertTrue(dir_weak and all(w.get("source") for w in dir_weak))
                # Archive info preserved on combined runs
                self.assertIsNotNone(ev["meta"]["archive"])
                self.assertGreaterEqual(ev["meta"]["archive"]["archived_sessions"], 2)
                with open(out, encoding="utf-8") as fh:
                    html = fh.read()
                self.assertIn("sessions in your archive", html)
                self.assertIn("How your habits compare across tools", html)
                self.assertNotIn("var(--card)", html)
            finally:
                if old_env is None:
                    os.environ.pop("CLAUDE_PROJECTS_DIR", None)
                else:
                    os.environ["CLAUDE_PROJECTS_DIR"] = old_env
                (insight._DESKTOP_ROOT, insight._CODEX_ROOTS,
                 insight._CURSOR_GLOBAL, insight._CURSOR_WORKSPACES,
                 insight._ANTIGRAVITY_ROOTS, insight._FX_ROOTS) = saved

    def test_cross_platform_discovery_and_methodology_note(self):
        # Default roots include Linux ~/.config paths alongside macOS; overridden roots stay isolated.
        self.assertTrue(any(".config/Claude" in r for r in insight._desktop_roots()))
        self.assertTrue(any(".config/Cursor" in p for p in insight._cursor_global_paths()))
        self.assertTrue(any(".config/Cursor" in d for d in insight._cursor_workspace_dirs()))
        saved = insight._DESKTOP_ROOT
        try:
            insight._DESKTOP_ROOT = "/tmp/isolated-desktop-test"
            self.assertEqual(insight._desktop_roots(), ["/tmp/isolated-desktop-test"])
        finally:
            insight._DESKTOP_ROOT = saved

        # When Iteration reaches full confidence (>= 12 prompts), methodology must not say it's low data.
        with tempfile.TemporaryDirectory() as td:
            recs = [user_text(f"update module_{i}.py to handle case {i} only") for i in range(15)]
            write_session(td, "s.jsonl", recs)
            corpus = insight.parse(insight.discover_files(td))
            result = insight.analyze(corpus)
            cards, strength = insight.build_action_plan(corpus, result)
            html = insight.build_html(corpus, result, cards, strength)
            self.assertNotIn("Iteration had only", html)
            self.assertIn("Briefing", html)

    def test_data_viz_charts_and_tool_case_folding(self):
        with tempfile.TemporaryDirectory() as td:
            write_session(td, "s.jsonl", [
                user_text("Refactor `auth.py` so login must only accept POST, then run pytest"),
                assistant_tool("Bash", command="pytest"),
                assistant_tool("bash", command="pytest -q"),
                assistant_tool("Edit", file_path="/x/auth.py"),
                assistant_tool("edit", file_path="/x/auth.py"),
            ])
            corpus = insight.parse(insight.discover_files(td))
            result = insight.analyze(corpus, insight.CodexAdapter.capabilities)
            cards, strength = insight.build_action_plan(corpus, result)
            html = insight.build_html(corpus, result, cards, strength, source="codex")
            self.assertIn('class="gauge-svg"', html)
            self.assertIn('class="radar-svg"', html)
            self.assertIn("Context —", html)
            # Case-folded Top Tools merges Bash + bash -> 2 and Edit + edit -> 2
            self.assertIn("<span>Bash</span><b><i style=\"width:100%\"></i></b><em>2</em>", html)
            self.assertNotIn("<span>bash</span>", html)
            self.assertIn("<span>Edit</span>", html)
            self.assertNotIn("<span>edit</span>", html)

    def test_high_signal_highlights_patterns_dojo_and_rules(self):
        import re as _re
        # Inline highlighter wraps Target/Rule/Why/Check without changing plain-text content
        raw = "Refactor `auth.py` so login must only accept POST because GET leaks tokens, then run `pytest -q`."
        marked = insight._highlight_prompt_html(raw)
        self.assertIn('class="hl-t"', marked)
        self.assertIn('class="hl-r"', marked)
        self.assertIn('class="hl-w"', marked)
        self.assertIn('class="hl-v"', marked)
        stripped = insight.html.unescape(_re.sub(r"<[^>]+>", "", marked))
        self.assertEqual(stripped, raw)

        # Multi-day + multi-project + retry-spiral + custom test command detection
        with tempfile.TemporaryDirectory() as td:
            pa = os.path.join(td, "projA")
            pb = os.path.join(td, "projB")
            os.makedirs(pa, exist_ok=True)
            os.makedirs(pb, exist_ok=True)
            write_session(pa, "s1.jsonl", [
                user_text("update `api.py` so only admin can call export, then run pytest -q", ts="2026-06-01T10:00:00Z"),
                assistant_tool("Read", ts="2026-06-01T10:00:20Z", file_path="/x/api.py"),
                assistant_tool("Edit", ts="2026-06-01T10:00:40Z", file_path="/x/api.py"),
                assistant_tool("Bash", ts="2026-06-01T10:01:00Z", command="pytest -q"),
            ])
            write_session(pa, "s2.jsonl", [
                user_text("fix it", ts="2026-06-08T10:00:00Z"),
                assistant_tool("Edit", ts="2026-06-08T10:00:20Z", file_path="/x/api.py"),
                user_text("no that's wrong", ts="2026-06-08T10:00:40Z"),
                assistant_tool("Edit", ts="2026-06-08T10:01:00Z", file_path="/x/api.py"),
                user_text("still broken", ts="2026-06-08T10:01:20Z"),
            ])
            write_session(pb, "s3.jsonl", [
                user_text("add health route to `srv.py` and run pytest -q", ts="2026-06-15T10:00:00Z"),
                assistant_tool("Read", ts="2026-06-15T10:00:20Z", file_path="/x/srv.py"),
                assistant_tool("Edit", ts="2026-06-15T10:00:40Z", file_path="/x/srv.py"),
                assistant_tool("Bash", ts="2026-06-15T10:01:00Z", command="pytest -q"),
            ])
            corpus = insight.parse(insight.discover_files(td))
            result = insight.analyze(corpus)
            cards, strength = insight.build_action_plan(corpus, result)
            html = insight.build_html(corpus, result, cards, strength, source="cursor")

            self.assertIn("Patterns across your sessions", html)
            self.assertIn("Score trajectory", html)
            self.assertIn("Score by project", html)
            self.assertIn("First-try vs. retry spiral", html)
            self.assertIn("Longest retry chain: <b>2</b>", html)
            self.assertIn("10-second rewrite dojo", html)
            self.assertIn("Project guardrail", html)
            self.assertIn("Run `pytest -q` after edits", html)
            self.assertIn('<b class="rf-name">.cursorrules</b>', html)

    def test_run_history_persistence_skips_jsonl(self):
        with tempfile.TemporaryDirectory() as td:
            live = os.path.join(td, "live", "proj")
            arch = os.path.join(td, "arch")
            os.makedirs(live, exist_ok=True)
            write_session(live, "s1.jsonl", [user_text("update `app.py` to log errors only, then run pytest")])
            out = os.path.join(td, "r.html")
            old_env = os.environ.get("CLAUDE_PROJECTS_DIR")
            os.environ["CLAUDE_PROJECTS_DIR"] = os.path.join(td, "live")
            try:
                rc = insight.main(["--source", "claude-code", "--archive", arch, "-o", out, "--no-open"])
                self.assertEqual(rc, 0)
            finally:
                if old_env is None:
                    os.environ.pop("CLAUDE_PROJECTS_DIR", None)
                else:
                    os.environ["CLAUDE_PROJECTS_DIR"] = old_env
            self.assertTrue(os.path.exists(os.path.join(arch, "insight_history.json")))
            self.assertEqual(glob.glob(os.path.join(arch, "*.jsonl")), [])


class TestWindowsConsoleEncoding(unittest.TestCase):
    def test_cp1252_stdout_does_not_crash_and_strips_unencodable_emoji(self):
        with tempfile.TemporaryDirectory() as td:
            write_session(td, "s.jsonl", [
                user_text("Fix the auth bug in auth.py without changing the public API"),
            ])
            out = os.path.join(td, "r.html")
            buf = io.BytesIO()
            old_out = sys.stdout
            sys.stdout = io.TextIOWrapper(buf, encoding="cp1252", errors="strict")
            try:
                rc = insight.main([td, "--no-open", "-o", out])
                sys.stdout.flush()
                printed = buf.getvalue().decode("cp1252")
            finally:
                sys.stdout = old_out
            self.assertEqual(rc, 0)
            self.assertTrue(os.path.exists(out))
            self.assertIn("AI Fluency Level", printed)
            self.assertIn("Say what you need:", printed)
            self.assertIn("Report: " + out, printed)

    def test_utf8_stdout_preserves_archetype_emoji(self):
        with tempfile.TemporaryDirectory() as td:
            write_session(td, "s.jsonl", [
                user_text("Fix the auth bug in auth.py without changing the public API"),
            ])
            corpus = insight.parse(insight.discover_files(td))
            result = insight.analyze(corpus)
            buf = io.BytesIO()
            old_out = sys.stdout
            sys.stdout = io.TextIOWrapper(buf, encoding="utf-8", errors="strict")
            try:
                summary = insight.terminal_summary(corpus, result)
            finally:
                sys.stdout = old_out
            emoji = insight.PROTOTYPES[result["archetype"]["primary"]]["emoji"]
            self.assertIn(emoji, summary)


class TestMultilingualAndVerificationFixes(unittest.TestCase):
    def test_spanish_direction_and_no_false_corrections(self):
        with tempfile.TemporaryDirectory() as td:
            write_session(td, "es.jsonl", [
                user_text("haz el fix con cuidado, no rompas nada"),
                assistant_tool("Edit", file_path="/p/a.py"),
                user_text("no toques el resto, solo el nodo code"),
                assistant_tool("Edit", file_path="/p/b.py"),
                user_text("el objetivo es que no se rompa la cotizacion"),
                assistant_tool("Edit", file_path="/p/c.py"),
                user_text("asegurate de no tocar el pool de sesiones"),
                assistant_tool("Edit", file_path="/p/d.py"),
                user_text("mergea solo si el build pasa, porque si no se cae el deploy"),
            ])
            corpus = insight.parse(insight.discover_files(td))
            result = insight.analyze(corpus)
            d = result["detail"]["Direction"]
            it = result["detail"]["Iteration"]
            self.assertGreaterEqual(d["constraint_rate"], 0.8)
            self.assertGreaterEqual(d["intent_rate"], 0.4)
            self.assertEqual(it["corrections"], 0)
            self.assertEqual(d["front_loading"], 1.0)

    def test_spanish_false_positive_guards_and_real_corrections(self):
        self.assertTrue(insight._is_action_prompt("ok haz el cambio"))
        self.assertFalse(insight._has_constraint("ok haz el cambio"))
        self.assertFalse(insight._has_intent("ok haz el cambio"))
        self.assertFalse(insight._has_constraint("solo una duda"))
        self.assertFalse(insight._has_intent("recuérdame porque queremos ver esto"))
        self.assertFalse(insight._has_intent("¿porque falla esto?"))

        with tempfile.TemporaryDirectory() as td:
            write_session(td, "es_corr.jsonl", [
                user_text("actualiza auth.py con cuidado"),
                assistant_tool("Edit", file_path="/p/auth.py"),
                user_text("no, eso esta mal, revierte el cambio"),
            ])
            corpus = insight.parse(insight.discover_files(td))
            result = insight.analyze(corpus)
            self.assertEqual(result["detail"]["Iteration"]["corrections"], 1)

    def test_portuguese_direction_cues(self):
        p = "atualize auth.py sem quebrar a API para que o deploy nao falhe"
        self.assertTrue(insight._is_action_prompt(p))
        self.assertTrue(insight.ARTIFACT_RE.search(p))
        self.assertTrue(insight._has_constraint(p))
        self.assertTrue(insight._has_intent(p))

    def test_php_and_docker_run_verify_commands(self):
        cmds = [
            "phpunit",
            "php -l foo.php",
            "php test.php",
            "composer test",
            "php artisan test",
            "docker run --rm php:8.2-cli php test.php",
        ]
        events = []
        for i, cmd in enumerate(cmds):
            events.append(user_text(f"update file_{i}.php"))
            events.append(assistant_tool("Edit", file_path=f"/p/file_{i}.php"))
            events.append(assistant_tool("Bash", command=cmd))
        with tempfile.TemporaryDirectory() as td:
            write_session(td, "php.jsonl", events)
            corpus = insight.parse(insight.discover_files(td))
            result = insight.analyze(corpus)
            v = result["detail"]["Verification"]
            self.assertEqual(v["episodes"], len(cmds))
            self.assertEqual(v["verified"], len(cmds))
            self.assertEqual(v["rate"], 1.0)

    def test_human_in_the_loop_verification_prompts(self):
        with tempfile.TemporaryDirectory() as td:
            write_session(td, "hitl.jsonl", [
                user_text("fix api.php"),
                assistant_tool("Edit", file_path="/p/api.php"),
                user_text("21 passed, 0 failed"),
                assistant_tool("Edit", file_path="/p/api.php"),
                user_text('here\'s the response: {"ok": true}'),
                assistant_tool("Edit", file_path="/p/api.php"),
                user_text("ya lo corrí y pasó todo"),
                assistant_tool("Edit", file_path="/p/api.php"),
                user_text("corre los tests y verifica"),
                assistant_tool("Edit", file_path="/p/api.php"),
                user_text("ok gracias"),
            ])
            corpus = insight.parse(insight.discover_files(td))
            result = insight.analyze(corpus)
            v = result["detail"]["Verification"]
            self.assertEqual(v["episodes"], 5)
            self.assertEqual(v["verified"], 4)

    def test_pasted_slack_thread_is_filtered_while_normal_prompt_kept(self):
        slack = (
            "Alice [10:42]\n"
            "Hey can we check this\xa0bug in prod?\n"
            "Bob [10:43]\n"
            "Sure, looking at logs\xa0now\n"
            "Alice [10:44]\n"
            "Thanks"
        )
        normal = "fix the [10:42] timeout error in auth.py without changing the return type"
        self.assertTrue(insight._looks_injected(slack))
        self.assertFalse(insight._looks_injected(normal))


def _ag_step(step_index, typ, source="USER_EXPLICIT", ts="2026-09-01T10:00:00.000Z", **kw):
    rec = {"step_index": step_index, "type": typ, "source": source, "created_at": ts}
    rec.update(kw)
    return json.dumps(rec)


def _write_ag_transcript(root, conv_id, lines, full_lines=None):
    log_dir = os.path.join(root, "brain", conv_id, ".system_generated", "logs")
    os.makedirs(log_dir, exist_ok=True)
    tp = os.path.join(log_dir, "transcript.jsonl")
    with open(tp, "w", encoding="utf-8") as fh:
        for ln in lines:
            fh.write((ln if isinstance(ln, str) else json.dumps(ln)) + "\n")
    if full_lines is not None:
        fp = os.path.join(log_dir, "transcript_full.jsonl")
        with open(fp, "w", encoding="utf-8") as fh:
            for ln in full_lines:
                fh.write((ln if isinstance(ln, str) else json.dumps(ln)) + "\n")
    return tp


def _build_ag_summaries_db(root, rows, keep_wal_open=False):
    import sqlite3 as sq
    db = os.path.join(root, "conversation_summaries.db")
    conn = sq.connect(db)
    if keep_wal_open:
        conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS conversation_summaries ("
        "conversation_id TEXT PRIMARY KEY, title TEXT, workspace_uris TEXT, "
        "parent_conversation_id TEXT, agent_name TEXT)"
    )
    for r in rows:
        conn.execute(
            "INSERT OR REPLACE INTO conversation_summaries VALUES (?,?,?,?,?)",
            (r["id"], r.get("title", ""), json.dumps(r.get("workspaces", [])),
             r.get("parent"), r.get("agent")),
        )
    conn.commit()
    if not keep_wal_open:
        conn.close()
        return db, None
    return db, conn


class TestAntigravityAdapter(unittest.TestCase):
    """Google Antigravity adapter: XML unwrapping, per-value JSON-encoded args,
    WAL-safe conversation_summaries.db join, subagent exclusion, and sibling deduplication."""

    def test_parses_cli_and_desktop_with_wal_db_and_dedup(self):
        with tempfile.TemporaryDirectory() as td:
            cli_root = os.path.join(td, "antigravity-cli")
            desk_root = os.path.join(td, "antigravity")
            os.makedirs(cli_root, exist_ok=True)
            os.makedirs(desk_root, exist_ok=True)

            # Duplicate conversation across sibling roots: desk_root has more steps (larger) -> wins.
            _write_ag_transcript(cli_root, "conv-main", [
                _ag_step(0, "USER_INPUT", content="<USER_REQUEST>\nstale copy\n</USER_REQUEST>"),
            ])
            _write_ag_transcript(
                desk_root, "conv-main",
                [
                    _ag_step(0, "USER_INPUT", ts="2026-09-01T10:00:00Z",
                             content="<USER_REQUEST>\nFix `auth.py` so login must only accept POST\n</USER_REQUEST>\n"
                                     "<ADDITIONAL_METADATA>\nlocal time: 2026-09-01\n</ADDITIONAL_METADATA>\n"
                                     "<USER_SETTINGS_CHANGE>\n`Model Selection` from Gemini to Opus.\n</USER_SETTINGS_CHANGE>"),
                    _ag_step(1, "USER_INPUT", source="SYSTEM", ts="2026-09-01T10:00:05Z",
                             content="Compacted system note"),
                    _ag_step(2, "PLANNER_RESPONSE", source="MODEL", ts="2026-09-01T10:00:20Z",
                             tool_calls=[
                                 {"name": "view_file", "args": {"AbsolutePath": json.dumps("/Users/someone/Work/myapp/auth.py")}},
                                 {"name": "replace_file_content", "args": {"TargetFile": json.dumps("/Users/someone/Work/myapp/auth.py")}},
                                 {"name": "run_command", "args": {"CommandLine": json.dumps("pytest -q"), "IsDaemon": json.dumps(False)}},
                                 {"name": "invoke_subagent", "args": {"Role": json.dumps("Reviewer")}},
                                 {"name": "run_command", "args": {"CommandLine": json.dumps("npm run dev"), "IsDaemon": json.dumps(True)}},
                             ]),
                    _ag_step(3, "GENERIC", source="MODEL", ts="2026-09-01T10:00:40Z", content="1 passed"),
                    _ag_step(4, "USER_INPUT", ts="2026-09-01T10:01:00Z",
                             truncated_fields=["content"],
                             content="<USER_REQUEST>\nclipped"),
                    "{\"step_index\": 5, \"type\": \"CHECKPOINT\"",  # torn last line
                ],
                full_lines=[
                    _ag_step(4, "USER_INPUT", ts="2026-09-01T10:01:00Z",
                             content="<USER_REQUEST>\nno, keep GET returning 405 and add a test in `test_auth.py`\n</USER_REQUEST>"),
                ],
            )
            # Child subagent conversation -> must be excluded via conversation_summaries.db
            _write_ag_transcript(desk_root, "conv-child", [
                _ag_step(0, "USER_INPUT", ts="2026-09-01T10:00:30Z",
                         content="<USER_REQUEST>\nsubagent inner review prompt\n</USER_REQUEST>"),
            ])
            # Unrelated JSONL under root (e.g. history or Gemini file without step_index) -> ignored
            with open(os.path.join(cli_root, "not_ag.jsonl"), "w", encoding="utf-8") as fh:
                fh.write(json.dumps({"display": "hello", "workspace": "/tmp/x"}) + "\n")

            # Leave WAL open to prove WAL-safe reading of uncommitted workspace_uris & parent_conversation_id!
            _, conn = _build_ag_summaries_db(desk_root, [
                {"id": "conv-main", "workspaces": ["file:///Users/someone/Work/myapp"]},
                {"id": "conv-child", "workspaces": ["file:///Users/someone/Work/myapp"], "parent": "conv-main"},
            ], keep_wal_open=True)

            saved = insight._ANTIGRAVITY_ROOTS
            insight._ANTIGRAVITY_ROOTS = [cli_root, desk_root]
            try:
                self.assertTrue(insight.AntigravityAdapter.detect())
                files = insight.AntigravityAdapter.discover(None)
                self.assertEqual(len(files), 1)
                self.assertIn(desk_root, files[0])

                corpus = insight.parse(files, insight.AntigravityAdapter)
                self.assertEqual(len(corpus.real_prompts), 2)
                self.assertEqual(corpus.real_prompts[0]["text"], "Fix `auth.py` so login must only accept POST")
                self.assertEqual(corpus.real_prompts[1]["text"], "no, keep GET returning 405 and add a test in `test_auth.py`")
                self.assertEqual(corpus.filtered["meta-injected"], 1)
                self.assertEqual(corpus.projects, {"myapp"})
                self.assertEqual(corpus.tool_usage.get("read"), 1)
                self.assertEqual(corpus.tool_usage.get("edit"), 1)
                self.assertEqual(corpus.tool_usage.get("bash"), 2)
                self.assertEqual(corpus.tool_usage.get("agent"), 1)
                # invoke_subagent (1) + IsDaemon run_command (1) = 2 delegation events
                self.assertEqual(corpus.delegation_events, 2)
                self.assertAlmostEqual(corpus.active_seconds, 60.0, places=3)

                result = insight.analyze(corpus, insight.AntigravityAdapter.capabilities)
                self.assertEqual(result["na_dims"], [])
                self.assertEqual(result["detail"]["Context"]["rate"], 1.0)
                self.assertEqual(result["detail"]["Verification"]["rate"], 1.0)

                cards, strength = insight.build_action_plan(corpus, result)
                bundle = insight.build_evidence(corpus, result, cards, None,
                                                source="antigravity",
                                                capabilities=insight.AntigravityAdapter.capabilities)
                self.assertNotIn("/Users/", json.dumps(bundle))
                html = insight.build_html(corpus, result, cards, strength, source="antigravity")
                self.assertIn("Antigravity", html)
                self.assertIn('<b class="rf-name">AGENTS.md</b>', html)

                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = insight.main(["--source", "antigravity", "--json-v1", "--no-open"])
                self.assertEqual(rc, 0)
                payload = json.loads(buf.getvalue())
                self.assertEqual(payload["source"], "antigravity")
                self.assertEqual(payload["data_ingested"]["real_prompts"], 2)
            finally:
                insight._ANTIGRAVITY_ROOTS = saved
                if conn is not None:
                    conn.close()


def _write_fx_schema4(sessions_root, sid, workspace_root, frames, children=None):
    sdir = os.path.join(sessions_root, sid)
    os.makedirs(sdir, exist_ok=True)
    with open(os.path.join(sdir, "session.json"), "w", encoding="utf-8") as fh:
        json.dump({
            "schema_version": 4,
            "id": sid,
            "workspace_root": workspace_root,
            "created_at_ms": 1787261000000,
            "updated_at_ms": 1787261120000,
        }, fh)
    with open(os.path.join(sdir, "events.jsonl"), "w", encoding="utf-8") as fh:
        for fr in frames:
            fh.write((fr if isinstance(fr, str) else json.dumps(fr)) + "\n")
    if children is not None:
        cdir = os.path.join(sdir, "subagent")
        os.makedirs(cdir, exist_ok=True)
        with open(os.path.join(cdir, "children.json"), "w", encoding="utf-8") as fh:
            json.dump(children, fh)
    return os.path.join(sdir, "events.jsonl")


def _fx_frame(seq, ts_ms, kind, payload):
    return {"schema_version": 4, "seq": seq, "timestamp_ms": ts_ms, "event": {kind: payload}}


class TestFxAdapter(unittest.TestCase):
    """Vercel fx adapter: Schema 4 events.jsonl + Schema 3 checkpoint.json, durable base64 strings,
    workspace-relative path grounding, reserved dir / subagent exclusion, and epoch-ms active time."""

    def test_schema4_and_schema3_parsing_grounding_and_exclusions(self):
        with tempfile.TemporaryDirectory() as td:
            fx_sessions = os.path.join(td, ".fx", "sessions")
            os.makedirs(fx_sessions, exist_ok=True)
            ws = "/Users/someone/Work/fxproj"

            b64_prompt = base64.b64encode(
                "Update `src/app.py` so only admin users can export CSV".encode("utf-8")
            ).decode("ascii")
            _write_fx_schema4(
                fx_sessions, "Fx4Main00001", ws,
                frames=[
                    _fx_frame(1, 1787261000000, "user",
                              {"text": {"encoding": "base64", "data": b64_prompt}}),
                    # Relative path on read_file vs absolute path on edit_file -> must ground!
                    _fx_frame(2, 1787261015000, "tool_call",
                              {"tool_name": "read_file", "arguments_json": json.dumps({"path": "src/app.py"})}),
                    _fx_frame(3, 1787261030000, "tool_call",
                              {"tool_name": "edit_file", "arguments_json": json.dumps({"path": "/Users/someone/Work/fxproj/src/app.py"})}),
                    _fx_frame(4, 1787261045000, "tool_call",
                              {"tool_name": "shell", "arguments_json": json.dumps({"action": "run", "command": "pytest -q"})}),
                    _fx_frame(5, 1787261050000, "tool_call",
                              {"tool_name": "shell", "arguments_json": json.dumps({"action": "interact", "session_id": "1", "chars": "\n"})}),
                    _fx_frame(6, 1787261060000, "steering",
                              {"text": "no, keep the legacy CSV header order intact"}),
                    _fx_frame(7, 1787261070000, "tool_call",
                              {"tool_name": "subagent", "arguments_json": json.dumps({"action": "message", "agent": "reviewer", "message": "check diff"})}),
                    _fx_frame(8, 1787261075000, "tool_call",
                              {"tool_name": "subagent", "arguments_json": json.dumps({"action": "deny", "agent": "reviewer", "message": "no writes"})}),
                    "{\"schema_version\": 4, \"seq\": 9",  # torn trailing line
                ],
                children=["Fx4Child0001"],
            )
            # Child subagent session -> must be excluded
            _write_fx_schema4(fx_sessions, "Fx4Child0001", ws, frames=[
                _fx_frame(1, 1787261071000, "user", {"text": "subagent child prompt — exclude"}),
            ])
            # Reserved directories latest/ and v2/ -> must be excluded
            _write_fx_schema4(fx_sessions, "latest", ws, frames=[
                _fx_frame(1, 1787261000000, "user", {"text": "pointer dir prompt — exclude"}),
            ])
            _write_fx_schema4(fx_sessions, "v2", ws, frames=[
                _fx_frame(1, 1787261000000, "user", {"text": "v2 store — exclude"}),
            ])
            # Schema 3 incomplete directory with authority.json (no checkpoint.json) -> skip!
            stub_dir = os.path.join(fx_sessions, "1787260000000-stub")
            os.makedirs(stub_dir, exist_ok=True)
            with open(os.path.join(stub_dir, "session.json"), "w", encoding="utf-8") as fh:
                json.dump({"schema_version": 3, "id": "stub", "workspace_root": ws}, fh)
            with open(os.path.join(stub_dir, "authority.json"), "w", encoding="utf-8") as fh:
                json.dump({}, fh)
            with open(os.path.join(stub_dir, "events.jsonl"), "w", encoding="utf-8") as fh:
                fh.write("{\"infra\": true}\n")

            # Schema 3 complete checkpoint session
            ckpt_dir = os.path.join(fx_sessions, "1787260500000-legacy")
            os.makedirs(ckpt_dir, exist_ok=True)
            with open(os.path.join(ckpt_dir, "session.json"), "w", encoding="utf-8") as fh:
                json.dump({"schema_version": 3, "id": "1787260500000-legacy", "workspace_root": ws,
                           "created_at_ms": 1787260500000, "updated_at_ms": 1787260560000}, fh)
            with open(os.path.join(ckpt_dir, "checkpoint.json"), "w", encoding="utf-8") as fh:
                json.dump({
                    "schema_version": 1,
                    "state": {
                        "workspace_root": ws,
                        "history": [
                            {
                                "kind": "assistant",
                                "user": {"text": "Write `tests/test_app.py` and run pytest"},
                                "execution": {
                                    "tool_steps": [{
                                        "tool_calls": [
                                            {"id": "c1", "name": "write_file",
                                             "arguments_json": json.dumps({"path": "tests/test_app.py"})},
                                            {"id": "c2", "name": "run_command",
                                             "arguments_json": json.dumps({"command": "pytest -q", "background": True})},
                                        ],
                                        "tool_results": [{"created_at_ms": 1787260530000}],
                                    }],
                                },
                            },
                        ],
                    },
                }, fh)

            saved = insight._FX_ROOTS
            insight._FX_ROOTS = [fx_sessions]
            try:
                self.assertTrue(insight.FxAdapter.detect())
                files = insight.FxAdapter.discover(None)
                self.assertEqual(len(files), 2)
                corpus = insight.parse(files, insight.FxAdapter)
                self.assertEqual(len(corpus.real_prompts), 3)
                self.assertEqual(corpus.projects, {"fxproj"})
                self.assertEqual(corpus.tool_usage.get("read"), 1)
                self.assertEqual(corpus.tool_usage.get("edit"), 1)
                self.assertEqual(corpus.tool_usage.get("write"), 1)
                self.assertEqual(corpus.tool_usage.get("bash"), 2)
                self.assertEqual(corpus.tool_usage.get("agent"), 1)
                self.assertEqual(corpus.signals["permission_denials"], 1)
                # 1 subagent(message) + 1 background run_command = 2
                self.assertEqual(corpus.delegation_events, 2)
                # Schema 4 (75s) + Schema 3 (60s) = 135s
                self.assertAlmostEqual(corpus.active_seconds, 135.0, places=3)

                result = insight.analyze(corpus, insight.FxAdapter.capabilities)
                self.assertEqual(result["na_dims"], [])
                # Relative read_file("src/app.py") grounded absolute edit_file -> 2/2 grounded!
                self.assertEqual(result["detail"]["Context"]["rate"], 1.0)
                self.assertEqual(result["detail"]["Verification"]["rate"], 1.0)

                cards, strength = insight.build_action_plan(corpus, result)
                bundle = insight.build_evidence(corpus, result, cards, None,
                                                source="fx", capabilities=insight.FxAdapter.capabilities)
                self.assertNotIn("/Users/", json.dumps(bundle))
                html = insight.build_html(corpus, result, cards, strength, source="fx")
                self.assertIn("Vercel fx", html)
                self.assertIn('<b class="rf-name">AGENTS.md</b>', html)

                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = insight.main(["--source", "fx", "--json-v1", "--no-open"])
                self.assertEqual(rc, 0)
                payload = json.loads(buf.getvalue())
                self.assertEqual(payload["source"], "fx")
                self.assertEqual(payload["data_ingested"]["real_prompts"], 3)
            finally:
                insight._FX_ROOTS = saved

    def test_combined_includes_antigravity_and_fx(self):
        with tempfile.TemporaryDirectory() as td:
            ccdir = os.path.join(td, "cc", "projA")
            os.makedirs(ccdir, exist_ok=True)
            write_session(ccdir, "sess-cc1.jsonl", [
                user_text("fix `auth.py` so it only accepts POST", ts="2026-06-01T10:00:00Z"),
                assistant_tool("Read", ts="2026-06-01T10:00:10Z", file_path="/tmp/a/auth.py"),
                assistant_tool("Edit", ts="2026-06-01T10:00:20Z", file_path="/tmp/a/auth.py"),
                assistant_tool("Bash", ts="2026-06-01T10:00:30Z", command="pytest -q"),
            ])
            ag_root = os.path.join(td, "ag")
            _write_ag_transcript(ag_root, "conv-1", [
                _ag_step(0, "USER_INPUT", ts="2026-09-01T10:00:00Z",
                         content="<USER_REQUEST>\nadd `--json` output to `cli.py`\n</USER_REQUEST>"),
                _ag_step(1, "PLANNER_RESPONSE", source="MODEL", ts="2026-09-01T10:00:20Z",
                         tool_calls=[
                             {"name": "view_file", "args": {"AbsolutePath": json.dumps("/tmp/cli.py")}},
                             {"name": "replace_file_content", "args": {"TargetFile": json.dumps("/tmp/cli.py")}},
                         ]),
            ])
            fx_sessions = os.path.join(td, "fx", "sessions")
            _write_fx_schema4(fx_sessions, "Fx4Comb1", "/Users/someone/Work/fxapp", [
                _fx_frame(1, 1787261000000, "user", {"text": "run `npm test` and fix any lint errors"}),
                _fx_frame(2, 1787261015000, "tool_call",
                          {"tool_name": "shell", "arguments_json": json.dumps({"action": "run", "command": "npm test"})}),
            ])

            old_env = os.environ.get("CLAUDE_PROJECTS_DIR")
            saved = (insight._DESKTOP_ROOT, insight._CODEX_ROOTS,
                     insight._CURSOR_GLOBAL, insight._CURSOR_WORKSPACES,
                     insight._ANTIGRAVITY_ROOTS, insight._FX_ROOTS)
            os.environ["CLAUDE_PROJECTS_DIR"] = os.path.join(td, "cc")
            insight._DESKTOP_ROOT = os.path.join(td, "no-desk")
            insight._CODEX_ROOTS = [os.path.join(td, "no-codex")]
            insight._CURSOR_GLOBAL = os.path.join(td, "no-cursor", "state.vscdb")
            insight._CURSOR_WORKSPACES = os.path.join(td, "no-cursor-ws")
            insight._ANTIGRAVITY_ROOTS = [ag_root]
            insight._FX_ROOTS = [fx_sessions]
            try:
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = insight.main(["--source", "all", "--json-v1", "--no-open", "--no-archive",
                                       "--archive", os.path.join(td, "arch")])
                self.assertEqual(rc, 0)
                payload = json.loads(buf.getvalue())
                self.assertEqual(payload["source"], "combined")
                self.assertEqual({s["source"] for s in payload["sources"]},
                                 {"claude-code", "antigravity", "fx"})
                self.assertEqual(payload["data_ingested"]["real_prompts"], 3)
            finally:
                if old_env is None:
                    os.environ.pop("CLAUDE_PROJECTS_DIR", None)
                else:
                    os.environ["CLAUDE_PROJECTS_DIR"] = old_env
                (insight._DESKTOP_ROOT, insight._CODEX_ROOTS,
                 insight._CURSOR_GLOBAL, insight._CURSOR_WORKSPACES,
                 insight._ANTIGRAVITY_ROOTS, insight._FX_ROOTS) = saved


if __name__ == "__main__":
    unittest.main()
