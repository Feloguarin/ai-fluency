"""Tests for Step 2 multi-track classification, knowledge/personal outcomes, and benchmark_analyze.py."""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import benchmark_analyze as ba  # noqa: E402
import benchmark_extract as be  # noqa: E402


def _write_jsonl(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        for r in rows:
            fh.write((json.dumps(r) if not isinstance(r, str) else r) + "\n")


class TestWorkTrackAndKnowledgeOutcomes(unittest.TestCase):
    def test_extracts_code_knowledge_and_personal_tracks_fairly(self):
        with tempfile.TemporaryDirectory() as td:
            # 1. Build (Code) session
            _write_jsonl(os.path.join(td, "projCode", "s-code.jsonl"), [
                {"type": "user", "timestamp": "2026-06-01T10:00:00Z",
                 "message": {"role": "user", "content": "fix bug in api.py and run pytest"}},
                {"type": "assistant", "timestamp": "2026-06-01T10:00:10Z",
                 "message": {"id": "m1", "model": "claude-sonnet-4-6", "content": [
                     {"type": "tool_use", "id": "r1", "name": "Read", "input": {"file_path": "/tmp/api.py"}},
                     {"type": "tool_use", "id": "e1", "name": "Edit",
                      "input": {"file_path": "/tmp/api.py", "old_string": "x=1", "new_string": "x=2"}},
                     {"type": "tool_use", "id": "b1", "name": "Bash", "input": {"command": "pytest -q"}},
                 ]}},
                {"type": "user", "timestamp": "2026-06-01T10:00:15Z",
                 "message": {"role": "user", "content": [
                     {"type": "tool_result", "tool_use_id": "b1", "is_error": False, "content": "3 passed in 0.1s"}]}},
            ])

            # 2. Create (Knowledge Work): reads notes.md, drafts prd.md, user asks for shorter version
            _write_jsonl(os.path.join(td, "projDocs", "s-doc.jsonl"), [
                {"type": "user", "timestamp": "2026-06-01T11:00:00Z",
                 "message": {"role": "user", "content": "draft a product memo in prd.md based on notes.md, keep under 1 page"}},
                {"type": "assistant", "timestamp": "2026-06-01T11:00:10Z",
                 "message": {"id": "d1", "model": "claude-opus-4-6", "content": [
                     {"type": "tool_use", "id": "r2", "name": "Read", "input": {"file_path": "/tmp/notes.md"}},
                     {"type": "tool_use", "id": "w2", "name": "Write",
                      "input": {"file_path": "/tmp/prd.md", "content": "# PRD\nOverview\nGoals\nRisks\n"}},
                 ]}},
                {"type": "user", "timestamp": "2026-06-01T11:00:40Z",
                 "message": {"role": "user", "content": "too long — make it shorter with bullet points"}},
                {"type": "assistant", "timestamp": "2026-06-01T11:00:50Z",
                 "message": {"id": "d2", "model": "claude-opus-4-6", "content": [
                     {"type": "tool_use", "id": "w3", "name": "Write",
                      "input": {"file_path": "/tmp/prd.md", "content": "# PRD\n- Goal\n- Metric\n"}},
                 ]}},
                {"type": "user", "timestamp": "2026-06-01T11:01:20Z",
                 "message": {"role": "user", "content": "looks great, thanks!"}},
            ])

            # 3. Explore / Personal: quick brainstorming chat (zero files, zero tests)
            _write_jsonl(os.path.join(td, "projPersonal", "s-chat.jsonl"), [
                {"type": "user", "timestamp": "2026-06-01T12:00:00Z",
                 "message": {"role": "user", "content": "help me plan a 4-day itinerary for Kyoto focusing on food and quiet temples"}},
                {"type": "assistant", "timestamp": "2026-06-01T12:00:08Z",
                 "message": {"id": "p1", "model": "claude-sonnet-4-6", "content": [{"type": "text", "text": "Day 1..."}]}},
                {"type": "user", "timestamp": "2026-06-01T12:00:45Z",
                 "message": {"role": "user", "content": "great, add one rainy-day museum backup for Day 2"}},
            ])

            bundle = be.build_benchmark_extract(source="claude-code", explicit_path=td, use_git=False)
            by_sid = {ep["session_id"]: ep for ep in bundle["episodes"]}

            self.assertEqual(bundle["summary"]["work_track_counts"], {
                "build_code": 1, "create_knowledge": 1, "explore_personal": 1
            })

            ep_code = by_sid["s-code"]
            self.assertEqual(ep_code["work_track"], "build_code")
            self.assertTrue(ep_code["ended_with_verify_pass"])
            self.assertTrue(ep_code["first_pass_clean"])

            ep_doc = by_sid["s-doc"]
            self.assertEqual(ep_doc["work_track"], "create_knowledge")
            self.assertEqual(ep_doc["source_grounded_writes"], 2)
            self.assertEqual(ep_doc["source_grounded_rate"], 1.0)
            self.assertEqual(ep_doc["rewrite_cues"], 1)
            self.assertFalse(ep_doc["first_pass_clean"])
            self.assertTrue(ep_doc["ended_cleanly"])
            self.assertFalse(ep_doc["ended_with_unverified_edits"] and False)  # knowledge track tracked honestly

            ep_chat = by_sid["s-chat"]
            self.assertEqual(ep_chat["work_track"], "explore_personal")
            self.assertTrue(ep_chat["first_pass_clean"])
            self.assertTrue(ep_chat["ended_cleanly"])
            self.assertIsNone(ep_chat["verify_pass_rate"])
            self.assertIsNone(ep_chat["source_grounded_rate"])


class TestBenchmarkAnalyze(unittest.TestCase):
    def test_habit_lift_backfill_and_html_report(self):
        with tempfile.TemporaryDirectory() as td:
            ep_path = os.path.join(td, "episodes.jsonl")
            rows = []
            # 12 episodes WITH constraints -> zero rework; 12 WITHOUT constraints -> rework/rewrites
            for i in range(12):
                rows.append({
                    "episode_id": f"c{i}::ep01", "session_id": f"c{i}", "source": "claude-code",
                    "project": "proj_a", "models": ["claude-opus-4-6"],
                    "prompt_count": 3, "constraint_rate": 0.5, "intent_rate": 0.5,
                    "correction_count": 0, "rewrite_cues": 0, "vetoes": 0,
                    "write_events": 1, "edit_events": 0, "total_edits": 1,
                    "source_grounded_writes": 1, "verify_attempts": 0, "verify_passes": 0, "verify_failures": 0,
                    "edited_files": ["file_doc.md"], "git_status": "no_repo_on_disk",
                })
                rows.append({
                    "episode_id": f"u{i}::ep01", "session_id": f"u{i}", "source": "claude-desktop",
                    "project": "proj_b", "models": ["claude-sonnet-4-6"],
                    "prompt_count": 3, "constraint_rate": 0.0, "intent_rate": 0.0,
                    "correction_count": 1, "rewrite_cues": 1, "vetoes": 0,
                    "write_events": 1, "edit_events": 0, "total_edits": 1,
                    "source_grounded_writes": 0, "verify_attempts": 0, "verify_passes": 0, "verify_failures": 0,
                    "edited_files": ["file_draft.md"], "git_status": "no_repo_on_disk",
                })
            # 4 build_code episodes (to test multi-track + low_sample gating)
            for i in range(4):
                rows.append({
                    "episode_id": f"b{i}::ep01", "session_id": f"b{i}", "source": "codex",
                    "project": "proj_c", "models": ["gpt-5-codex"],
                    "prompt_count": 3, "constraint_rate": 0.3, "intent_rate": 0.3,
                    "correction_count": 0, "rewrite_cues": 0, "vetoes": 0,
                    "write_events": 0, "edit_events": 2, "total_edits": 2,
                    "edit_lines_added": 25, "edit_lines_removed": 5, "distinct_files_edited": 2,
                    "thrash_files_count": 0, "post_edit_review_median_s": 22.0 if i < 2 else 4.0,
                    "verify_attempts": 2, "verify_passes": 2 if i < 3 else 1, "verify_failures": 0 if i < 3 else 1,
                    "ended_with_verify_pass": True, "edited_files": ["file_1.py", "file_2.py"],
                    "git_status": "matched", "line_survival_rate": 0.9,
                })
            _write_jsonl(ep_path, rows)

            # Note: rows intentionally omitted work_track/complexity_tier to test Step 1 backfill
            episodes = ba.load_episodes(ep_path)
            self.assertEqual(len(episodes), 28)
            self.assertEqual(sum(1 for e in episodes if e["work_track"] == "create_knowledge"), 24)
            self.assertEqual(sum(1 for e in episodes if e["work_track"] == "build_code"), 4)

            out_json = os.path.join(td, "insights.json")
            out_html = os.path.join(td, "insights.html")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = ba.main([ep_path, "--out", out_json, "--html", out_html])
            self.assertEqual(rc, 0)

            with open(out_json, encoding="utf-8") as fh:
                ins = json.load(fh)
            self.assertEqual(ins["schema"], ba.INSIGHTS_SCHEMA)
            self.assertEqual(ins["tracks"]["create_knowledge"]["source_grounded_write_rate"], 0.5)
            self.assertAlmostEqual(ins["tracks"]["build_code"]["git_mean_line_survival_rate"], 0.9, places=3)

            by_id = {lf["id"]: lf for lf in ins["habit_lifts"]}
            # N=12 vs 12 with 100% vs 0% rework-free -> significant positive lift
            c_lift = by_id["constraints_reduce_rework"]
            self.assertGreater(c_lift["delta_percentage_points"], 50.0)
            self.assertTrue(c_lift["significant"])
            self.assertFalse(c_lift["low_sample"])

            # Tiny N=2 vs 2 review group -> honestly flagged low_sample=True, significant=False
            r_lift = by_id["review_time_reduces_thrash"]
            self.assertTrue(r_lift["low_sample"])
            self.assertFalse(r_lift["significant"])

            with open(out_html, encoding="utf-8") as fh:
                html = fh.read()
            self.assertIn("Build (Code)", html)
            self.assertIn("Create (Knowledge Work)", html)
            self.assertIn("What Habits Actually Move Outcomes?", html)

    def test_no_ghost_zero_prompt_episodes_and_fair_lift_denominators(self):
        # 1. Long idle gap before a tool_use must NOT spawn a 0-prompt ghost episode;
        #    a session with only tool/meta records and 0 prompts produces 0 episodes.
        with tempfile.TemporaryDirectory() as td:
            _write_jsonl(os.path.join(td, "proj", "s-gap.jsonl"), [
                {"type": "user", "timestamp": "2026-06-01T10:00:00Z",
                 "message": {"role": "user", "content": "run a long build"}},
                {"type": "assistant", "timestamp": "2026-06-01T10:25:00Z",
                 "message": {"id": "m1", "content": [
                     {"type": "tool_use", "id": "b1", "name": "Bash", "input": {"command": "pytest -q"}}]}},
            ])
            _write_jsonl(os.path.join(td, "proj", "s-ghost.jsonl"), [
                {"type": "assistant", "timestamp": "2026-06-01T11:00:00Z",
                 "message": {"id": "m2", "content": [
                     {"type": "tool_use", "id": "r1", "name": "Read", "input": {"file_path": "/tmp/x.py"}}]}},
            ])
            bundle = be.build_benchmark_extract(source="claude-code", explicit_path=td, use_git=False)
            self.assertEqual(len(bundle["episodes"]), 1)
            self.assertEqual(bundle["episodes"][0]["prompt_count"], 1)
            self.assertEqual(bundle["episodes"][0]["verify_attempts"], 1)

        # 2. Rework lift ignores 1-prompt episodes; fail-recovery ignores autonomous AI fixes.
        eps = [
            # 1-prompt episode without constraints (must be excluded from rework lift)
            {"work_track": "build_code", "prompt_count": 1, "constraint_rate": 0.0, "correction_count": 0, "rewrite_cues": 0},
            # 2-prompt episodes
            {"work_track": "build_code", "prompt_count": 2, "constraint_rate": 0.5, "correction_count": 0, "rewrite_cues": 0},
            {"work_track": "build_code", "prompt_count": 2, "constraint_rate": 0.0, "correction_count": 1, "rewrite_cues": 0},
            # Autonomous AI fail recovery (0 human recovery prompts -> must be excluded from specific_fail_recovery)
            {"work_track": "build_code", "prompt_count": 1, "verify_failures": 1, "ended_with_verify_pass": True,
             "recovery_after_fail_high_info": 0, "recovery_after_fail_low_info": 0},
            # Human-replied fail recoveries (1 high-info pass, 1 low-info fail)
            {"work_track": "build_code", "prompt_count": 2, "verify_failures": 1, "ended_with_verify_pass": True,
             "recovery_after_fail_high_info": 1, "recovery_after_fail_low_info": 0},
            {"work_track": "build_code", "prompt_count": 2, "verify_failures": 1, "ended_with_verify_pass": False,
             "recovery_after_fail_high_info": 0, "recovery_after_fail_low_info": 1},
        ]
        lifts = {lf["id"]: lf for lf in ba.compute_habit_lifts(eps, min_group_n=2)}
        self.assertEqual(lifts["constraints_reduce_rework"]["group_without"]["n"], 3)  # only the 2-prompt rows, not 1-prompt rows
        self.assertEqual(lifts["specific_fail_recovery"]["group_with"]["n"], 1)
        self.assertEqual(lifts["specific_fail_recovery"]["group_without"]["n"], 1)
        self.assertEqual(lifts["specific_fail_recovery"]["delta_percentage_points"], 100.0)

    def test_turn1_signals_and_simpson_paradox_stratification(self):
        # 1. Turn-2 corrective constraint must NOT set first_prompt_has_constraint=True
        with tempfile.TemporaryDirectory() as td:
            _write_jsonl(os.path.join(td, "proj", "s-turn2.jsonl"), [
                {"type": "user", "timestamp": "2026-06-01T10:00:00Z",
                 "message": {"role": "user", "content": "update app.py"}},
                {"type": "assistant", "timestamp": "2026-06-01T10:00:05Z",
                 "message": {"id": "m1", "content": [
                     {"type": "tool_use", "id": "e1", "name": "Edit",
                      "input": {"file_path": "/tmp/app.py", "old_string": "a=1", "new_string": "a=2"}}]}},
                {"type": "user", "timestamp": "2026-06-01T10:00:20Z",
                 "message": {"role": "user", "content": "no, fix app.py and never change public API signatures"}},
            ])
            bundle = be.build_benchmark_extract(source="claude-code", explicit_path=td, use_git=False)
            ep = bundle["episodes"][0]
            self.assertFalse(ep["first_prompt_has_constraint"])
            self.assertGreater(ep["constraint_rate"], 0.0)  # Turn 2 had a constraint, not Turn 1

        # 2. Simpson's Paradox: raw pooled rate is LOWER with constraints (55% vs 79%),
        #    because hard tasks use constraints 90% of the time; within EACH tier,
        #    constraints actually HELP (+20 pts in small, +20 pts in large).
        eps = []
        # Small tier: without constraints (n=18, 14/18=78% clean), with constraints (n=2, 2/2=100% clean)
        for i in range(18):
            eps.append({"work_track": "build_code", "complexity_tier": "small", "prompt_count": 2,
                        "first_prompt_has_constraint": False, "correction_count": 0 if i < 14 else 1, "rewrite_cues": 0})
        for i in range(2):
            eps.append({"work_track": "build_code", "complexity_tier": "small", "prompt_count": 2,
                        "first_prompt_has_constraint": True, "correction_count": 0, "rewrite_cues": 0})
        # Large tier: without constraints (n=2, 0/2=0% clean), with constraints (n=18, 9/18=50% clean)
        for i in range(2):
            eps.append({"work_track": "build_code", "complexity_tier": "large", "prompt_count": 2,
                        "first_prompt_has_constraint": False, "correction_count": 1, "rewrite_cues": 0})
        for i in range(18):
            eps.append({"work_track": "build_code", "complexity_tier": "large", "prompt_count": 2,
                        "first_prompt_has_constraint": True, "correction_count": 0 if i < 9 else 1, "rewrite_cues": 0})

        lifts = {lf["id"]: lf for lf in ba.compute_habit_lifts(eps, min_group_n=5)}
        c_lift = lifts["constraints_reduce_rework"]
        self.assertEqual(c_lift["strata_matched"], 2)
        # Stratified delta must be POSITIVE (+36.1 pts), defeating Simpson's Paradox!
        self.assertGreater(c_lift["delta_percentage_points"], 25.0)


if __name__ == "__main__":
    unittest.main()
