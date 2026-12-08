"""Unit & git-integration tests for benchmark_extract.py (Step 1)."""

import contextlib
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import benchmark_extract as be  # noqa: E402


def _write_jsonl(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        for r in rows:
            fh.write((json.dumps(r) if not isinstance(r, str) else r) + "\n")


class TestOutcomeParsers(unittest.TestCase):
    def test_pytest_and_unittest_and_jest_cargo_go_counts(self):
        p = be.parse_command_outcome("12 passed, 2 failed, 1 skipped in 0.4s", is_error=True, is_verify=True)
        self.assertEqual(p["verify_status"], "fail")
        self.assertEqual(p["tests_passed"], 12)
        self.assertEqual(p["tests_failed"], 2)
        self.assertEqual(p["tests_skipped"], 1)

        u_ok = be.parse_command_outcome("Ran 64 tests in 0.48s\n\nOK\n", is_error=False, exit_code=0, is_verify=True)
        self.assertEqual(u_ok["verify_status"], "pass")
        self.assertEqual(u_ok["tests_passed"], 64)
        self.assertEqual(u_ok["tests_failed"], 0)

        u_fail = be.parse_command_outcome(
            "Ran 10 tests in 0.12s\n\nFAILED (failures=2, errors=1)\n",
            is_error=True,
            is_verify=True,
        )
        self.assertEqual(u_fail["verify_status"], "fail")
        self.assertEqual(u_fail["tests_failed"], 3)
        self.assertEqual(u_fail["tests_passed"], 7)

        j = be.parse_command_outcome("Tests: 1 failed, 8 passed, 9 total", is_error=True, is_verify=True)
        self.assertEqual(j["verify_status"], "fail")
        self.assertEqual(j["tests_passed"], 8)
        self.assertEqual(j["tests_failed"], 1)

        c = be.parse_command_outcome("test result: ok. 5 passed; 0 failed; 0 ignored", is_error=False, is_verify=True)
        self.assertEqual(c["verify_status"], "pass")
        self.assertEqual(c["tests_passed"], 5)

        g = be.parse_command_outcome("--- PASS: TestA\n--- PASS: TestB\nok pkg 0.1s\n", is_error=False, is_verify=True)
        self.assertEqual(g["verify_status"], "pass")
        self.assertEqual(g["tests_passed"], 2)


class TestClaudeOutcomeChurnAndLatency(unittest.TestCase):
    def test_episode_split_verify_churn_revert_tokens_and_latency(self):
        with tempfile.TemporaryDirectory() as td:
            proj = os.path.join(td, "projA")
            fpath = "/Users/alice/work/projA/auth.py"
            big_new = "\n".join(f"line_{i} = {i}" for i in range(25))

            rows = [
                # Episode 1: large edit + rubber-stamp + fail + high-info recovery + self-revert + pass
                {
                    "type": "user", "uuid": "u1", "timestamp": "2026-06-01T10:00:00Z", "cwd": "/Users/alice/work/projA",
                    "message": {"role": "user", "content": "fix token validation in auth.py, keep JWT expiry check"},
                },
                {
                    "type": "assistant", "uuid": "a1", "parentUuid": "u1", "timestamp": "2026-06-01T10:00:20Z",
                    "message": {
                        "id": "msg_1", "model": "claude-sonnet-4-6",
                        "usage": {"input_tokens": 100, "cache_read_input_tokens": 500, "output_tokens": 40},
                        "content": [{
                            "type": "tool_use", "id": "t1", "name": "Edit",
                            "input": {"file_path": fpath, "old_string": "old_block_value()", "new_string": big_new},
                        }],
                    },
                },
                # Duplicate streaming chunk with same message.id — should take max, not sum!
                {
                    "type": "assistant", "uuid": "a1b", "parentUuid": "a1", "timestamp": "2026-06-01T10:00:21Z",
                    "message": {
                        "id": "msg_1", "model": "claude-sonnet-4-6",
                        "usage": {"input_tokens": 100, "cache_read_input_tokens": 500, "output_tokens": 60},
                        "content": [],
                    },
                },
                # Human responds only 3s after 26-line edit -> fast_rubber_stamps += 1
                {
                    "type": "user", "uuid": "u2", "parentUuid": "a1b", "timestamp": "2026-06-01T10:00:24Z",
                    "message": {"role": "user", "content": "now run pytest tests/test_auth.py"},
                },
                {
                    "type": "assistant", "uuid": "a2", "parentUuid": "u2", "timestamp": "2026-06-01T10:00:35Z",
                    "message": {
                        "id": "msg_2", "model": "claude-sonnet-4-6",
                        "usage": {"input_tokens": 120, "output_tokens": 30},
                        "content": [{
                            "type": "tool_use", "id": "t2", "name": "Bash",
                            "input": {"command": "pytest tests/test_auth.py"},
                        }],
                    },
                },
                {
                    "type": "user", "uuid": "u3", "parentUuid": "a2", "timestamp": "2026-06-01T10:00:40Z",
                    "message": {"role": "user", "content": [{
                        "type": "tool_result", "tool_use_id": "t2", "is_error": True,
                        "content": "2 passed, 1 failed\nAssertionError on line 42",
                    }]},
                    "toolUseResult": {"exitCode": 1},
                },
                # High-info recovery after fail (contains file artifact + >=8 words)
                {
                    "type": "user", "uuid": "u4", "parentUuid": "a2", "timestamp": "2026-06-01T10:01:20Z",
                    "message": {"role": "user", "content": "no, restore old_block_value in auth.py line 42 so test_auth.py passes"},
                },
                # 2nd and 3rd edits to same file -> thrash file + self-revert back to old_block_value()
                {
                    "type": "assistant", "uuid": "a3", "parentUuid": "u4", "timestamp": "2026-06-01T10:01:30Z",
                    "message": {
                        "id": "msg_3", "model": "claude-sonnet-4-6",
                        "content": [
                            {
                                "type": "tool_use", "id": "t3", "name": "Edit",
                                "input": {"file_path": fpath, "old_string": "x = 1", "new_string": "x = 2\nx = 3"},
                            },
                            {
                                "type": "tool_use", "id": "t4", "name": "Edit",
                                "input": {"file_path": fpath, "old_string": "x = 2", "new_string": "old_block_value()"},
                            },
                            {
                                "type": "tool_use", "id": "t5", "name": "Bash",
                                "input": {"command": "pytest tests/test_auth.py"},
                            },
                        ],
                    },
                },
                {
                    "type": "user", "uuid": "u5", "parentUuid": "a3", "timestamp": "2026-06-01T10:01:36Z",
                    "message": {"role": "user", "content": [{
                        "type": "tool_result", "tool_use_id": "t5", "is_error": False,
                        "content": "3 passed in 0.11s",
                    }]},
                    "toolUseResult": {"exitCode": 0},
                },
                # Explicit /clear splits into Episode 2
                {
                    "type": "user", "uuid": "u6", "parentUuid": "u5", "timestamp": "2026-06-01T10:02:00Z",
                    "message": {"role": "user", "content": "/clear"},
                },
                {
                    "type": "user", "uuid": "u7", "parentUuid": "u6", "timestamp": "2026-06-01T10:02:10Z",
                    "message": {"role": "user", "content": "write README.md docs"},
                },
                {
                    "type": "assistant", "uuid": "a4", "parentUuid": "u7", "timestamp": "2026-06-01T10:02:20Z",
                    "message": {
                        "id": "msg_4", "model": "claude-sonnet-4-6",
                        "content": [{
                            "type": "tool_use", "id": "t6", "name": "Write",
                            "input": {"file_path": "/Users/alice/work/projA/README.md", "content": "# Docs\nhi\n"},
                        }],
                    },
                },
            ]
            _write_jsonl(os.path.join(proj, "sess-1.jsonl"), rows)

            bundle = be.build_benchmark_extract(source="claude-code", explicit_path=td, use_git=False)
            self.assertEqual(bundle["schema"], be.SCHEMA_VERSION)
            self.assertEqual(len(bundle["sessions"]), 1)
            self.assertEqual(len(bundle["episodes"]), 2)

            # Streaming msg_1 should NOT double-count input=100; total input = 100 + 120 = 220, output = 60 + 30 = 90
            tok = bundle["sessions"][0]["tokens"]
            self.assertEqual(tok["input"], 220)
            self.assertEqual(tok["output"], 90)
            # u3 and u4 share parentUuid="a2" -> 1 DAG rewind
            self.assertEqual(bundle["sessions"][0]["signals"]["dag_rewinds"], 1)

            ep1, ep2 = bundle["episodes"]
            self.assertEqual(ep1["verify_attempts"], 2)
            self.assertEqual(ep1["verify_failures"], 1)
            self.assertEqual(ep1["verify_passes"], 1)
            self.assertEqual(ep1["tests_passed"], 5)
            self.assertEqual(ep1["tests_failed"], 1)
            self.assertTrue(ep1["ended_with_verify_pass"])
            self.assertFalse(ep1["ended_with_unverified_edits"])
            self.assertEqual(ep1["fast_rubber_stamps"], 1)
            self.assertEqual(ep1["recovery_after_fail_high_info"], 1)
            self.assertEqual(ep1["self_reverts"], 1)
            self.assertEqual(ep1["thrash_files_count"], 1)
            self.assertGreater(ep1["lines_added"], 20)

            # Episode 2 had Write with zero verification -> flagged cleanly
            self.assertEqual(ep2["context_resets"], 1)
            self.assertEqual(ep2["write_events"], 1)
            self.assertTrue(ep2["ended_with_unverified_edits"])
            self.assertEqual(ep2["unverified_edit_episodes"], 1)

            # Privacy: /Users/alice scrubbed everywhere in serialized bundle
            dumped = json.dumps(bundle)
            self.assertNotIn("/Users/alice", dumped)

            # Redact mode omits prompt_previews
            red = be.build_benchmark_extract(source="claude-code", explicit_path=td, use_git=False, redact_text=True)
            for ep in red["episodes"]:
                self.assertNotIn("prompt_previews", ep)


class TestCodexAndCursorExtraction(unittest.TestCase):
    def test_codex_rollout_outcomes_diff_lines_and_tokens(self):
        with tempfile.TemporaryDirectory() as td:
            rollout = os.path.join(td, "rollout-2026-06-02T09-00-00-xyz.jsonl")
            rows = [
                {"timestamp": "2026-06-02T09:00:00Z", "type": "session_meta",
                 "payload": {"id": "codex-1", "cwd": "/Users/bob/repo", "git": {"repository_url": "https://github.com/bob/repo.git"}}},
                {"timestamp": "2026-06-02T09:00:01Z", "type": "turn_context", "payload": {"model": "gpt-5-codex"}},
                {"timestamp": "2026-06-02T09:00:05Z", "type": "response_item",
                 "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "fix parser bug in parse.py"}]}},
                {"timestamp": "2026-06-02T09:00:15Z", "type": "response_item",
                 "payload": {"type": "custom_tool_call", "call_id": "c1", "name": "apply_patch",
                             "input": "*** Begin Patch\n*** Update File: /Users/bob/repo/parse.py\n@@\n-old1\n+new1\n+new2\n*** End Patch"}},
                {"timestamp": "2026-06-02T09:00:16Z", "type": "response_item",
                 "payload": {"type": "custom_tool_call_output", "call_id": "c1", "output": "Done."}},
                {"timestamp": "2026-06-02T09:00:25Z", "type": "response_item",
                 "payload": {"type": "function_call", "call_id": "c2", "name": "exec_command",
                             "arguments": json.dumps({"cmd": "pytest -q"})}},
                {"timestamp": "2026-06-02T09:00:30Z", "type": "response_item",
                 "payload": {"type": "function_call_output", "call_id": "c2",
                             "output": json.dumps({"output": "4 passed in 0.2s", "metadata": {"exit_code": 0}})}},
                {"timestamp": "2026-06-02T09:00:31Z", "type": "event_msg",
                 "payload": {"type": "token_count", "info": {"total_token_usage": {
                     "input_tokens": 1200, "cached_input_tokens": 800, "output_tokens": 250}}}},
            ]
            _write_jsonl(rollout, rows)
            bundle = be.build_benchmark_extract(source="codex", explicit_path=td, use_git=False)
            self.assertEqual(bundle["summary"]["sources"], ["codex"])
            ep = bundle["episodes"][0]
            self.assertEqual(ep["models"], ["gpt-5-codex"])
            self.assertEqual(ep["lines_added"], 2)
            self.assertEqual(ep["lines_removed"], 1)
            self.assertEqual(ep["verify_passes"], 1)
            self.assertEqual(ep["tests_passed"], 4)
            self.assertTrue(ep["ended_with_verify_pass"])
            self.assertEqual(bundle["sessions"][0]["tokens"]["output"], 250)
            self.assertNotIn("/Users/bob", json.dumps(bundle))

    def test_cursor_db_outcomes_and_veto(self):
        with tempfile.TemporaryDirectory() as td:
            db_path = os.path.join(td, "state.vscdb")
            conn = sqlite3.connect(db_path)
            conn.execute("CREATE TABLE cursorDiskKV (key TEXT PRIMARY KEY, value BLOB)")
            conn.execute("CREATE TABLE composerHeaders (composerId TEXT PRIMARY KEY, createdAt INTEGER, isSubagent INTEGER)")
            conn.execute("INSERT INTO composerHeaders VALUES ('c1', 1, 0)")
            cdata = {
                "composerId": "c1",
                "workspaceIdentifier": {"uri": {"fsPath": "/Users/carol/app"}},
                "fullConversationHeadersOnly": [
                    {"bubbleId": "b1", "type": 1},
                    {"bubbleId": "b2", "type": 2},
                    {"bubbleId": "b3", "type": 2},
                ],
            }
            conn.execute("INSERT INTO cursorDiskKV VALUES (?, ?)", ("composerData:c1", json.dumps(cdata)))
            bubbles = [
                ("bubbleId:c1:b1", json.dumps({"type": 1, "createdAt": "2026-06-03T10:00:00Z", "text": "update utils.py and test it"})),
                ("bubbleId:c1:b2", json.dumps({
                    "type": 2, "createdAt": "2026-06-03T10:00:15Z",
                    "modelInfo": {"modelName": "claude-3.7-sonnet"},
                    "toolFormerData": {
                        "name": "edit_file", "status": "completed", "userDecision": "rejected",
                        "params": json.dumps({"target_file": "/Users/carol/app/utils.py", "old_string": "a", "new_string": "b\nc"}),
                    },
                })),
                ("bubbleId:c1:b3", json.dumps({
                    "type": 2, "createdAt": "2026-06-03T10:00:30Z",
                    "toolFormerData": {
                        "name": "run_terminal_cmd", "status": "error",
                        "params": json.dumps({"command": "pytest -q"}),
                        "rawResult": {"exitCode": 1, "output": "1 failed, 2 passed"},
                    },
                })),
            ]
            for k, v in bubbles:
                conn.execute("INSERT INTO cursorDiskKV VALUES (?, ?)", (k, v))
            conn.commit()
            conn.close()

            bundle = be.build_benchmark_extract(source="cursor", explicit_path=db_path, use_git=False)
            ep = bundle["episodes"][0]
            self.assertEqual(ep["models"], ["claude-3.7-sonnet"])
            self.assertEqual(ep["vetoes"], 1)
            self.assertEqual(ep["lines_added"], 2)
            self.assertEqual(ep["lines_removed"], 1)
            self.assertEqual(ep["verify_failures"], 1)
            self.assertEqual(ep["tests_failed"], 1)
            self.assertTrue(ep["ended_with_verify_fail"])
            self.assertNotIn("/Users/carol", json.dumps(bundle))


class TestGitSurvivalGroundTruth(unittest.TestCase):
    def _git(self, repo, *args, env=None):
        subprocess.run(
            ["git", *args],
            cwd=repo,
            env=env or os.environ.copy(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=True,
        )

    def test_git_commit_match_and_head_blame_survival(self):
        with tempfile.TemporaryDirectory() as td:
            repo = os.path.join(td, "myrepo")
            os.makedirs(repo)
            self._git(repo, "init")
            self._git(repo, "config", "user.name", "Test User")
            self._git(repo, "config", "user.email", "test@example.com")

            # Initial commit 10 days ago
            t0 = datetime(2026, 5, 20, 10, 0, 0, tzinfo=timezone.utc)
            app_py = os.path.join(repo, "app.py")
            with open(app_py, "w", encoding="utf-8") as fh:
                fh.write("def base():\n    return 0\n")
            self._git(repo, "add", "app.py")
            env0 = dict(os.environ, GIT_AUTHOR_DATE=t0.isoformat(), GIT_COMMITTER_DATE=t0.isoformat())
            self._git(repo, "commit", "-m", "initial", env=env0)

            # AI session on Day 0 adds 4 lines to app.py and commits 30 min later
            t_sess = datetime(2026, 5, 25, 10, 0, 0, tzinfo=timezone.utc)
            t_commit = t_sess + timedelta(minutes=30)
            with open(app_py, "w", encoding="utf-8") as fh:
                fh.write(
                    "def base():\n    return 0\n"
                    "def feat_a():\n    return 1\n"
                    "def feat_b():\n    return 2\n"
                )
            self._git(repo, "add", "app.py")
            env1 = dict(os.environ, GIT_AUTHOR_DATE=t_commit.isoformat(), GIT_COMMITTER_DATE=t_commit.isoformat())
            self._git(repo, "commit", "-m", "add feat_a and feat_b", env=env1)

            # Follow-up commit 5 days later (outside the 24h window) overwrites feat_b (2 of 4 lines)
            t_later = t_sess + timedelta(days=5)
            with open(app_py, "w", encoding="utf-8") as fh:
                fh.write(
                    "def base():\n    return 0\n"
                    "def feat_a():\n    return 1\n"
                    "def feat_b():\n    return 999\n"
                )
            self._git(repo, "add", "app.py")
            env2 = dict(os.environ, GIT_AUTHOR_DATE=t_later.isoformat(), GIT_COMMITTER_DATE=t_later.isoformat())
            self._git(repo, "commit", "-m", "rewrite feat_b later", env=env2)

            # Write matching transcript
            tdir = os.path.join(td, "transcripts", "myrepo")
            _write_jsonl(os.path.join(tdir, "s-git.jsonl"), [
                {
                    "type": "user", "timestamp": t_sess.isoformat(), "cwd": repo,
                    "message": {"role": "user", "content": "add feat_a and feat_b in app.py"},
                },
                {
                    "type": "assistant", "timestamp": (t_sess + timedelta(seconds=30)).isoformat(),
                    "message": {
                        "id": "m1", "model": "claude-opus-4-6",
                        "content": [{
                            "type": "tool_use", "id": "t1", "name": "Edit",
                            "input": {
                                "file_path": app_py,
                                "old_string": "    return 0",
                                "new_string": "    return 0\ndef feat_a():\n    return 1\ndef feat_b():\n    return 2",
                            },
                        }],
                    },
                },
            ])

            now_dt = t_sess + timedelta(days=10)
            bundle = be.build_benchmark_extract(
                source="claude-code", explicit_path=os.path.join(td, "transcripts"),
                use_git=True, now_dt=now_dt,
            )
            git_m = bundle["episodes"][0]["git"]
            self.assertEqual(git_m["git_status"], "matched")
            self.assertEqual(git_m["git_repo"], "myrepo")
            self.assertEqual(git_m["matched_commits"], 1)
            self.assertEqual(git_m["committed_files"], 1)
            self.assertEqual(git_m["commit_file_ratio"], 1.0)
            self.assertEqual(git_m["lines_committed_in_window"], 4)
            # def feat_a + return 1 + def feat_b stayed from window commit; return 2 -> return 999 overwritten!
            self.assertEqual(git_m["lines_surviving_in_head"], 3)
            self.assertAlmostEqual(git_m["line_survival_rate"], 0.75, places=3)
            self.assertEqual(git_m["subsequent_commits_on_files"], 1)
            self.assertGreater(git_m["age_days"], 9.0)
            # All 4 committed lines were written by the agent; 3 of them are still in HEAD
            self.assertEqual(git_m["ai_lines_committed"], 4)
            self.assertEqual(git_m["ai_lines_surviving_in_head"], 3)
            self.assertAlmostEqual(git_m["ai_line_survival_rate"], 0.75, places=3)
            # 10 days old is below the 14-day maturity bar, so it stays out of the headline number
            self.assertFalse(git_m["survival_mature"])
            self.assertEqual(bundle["summary"]["git_ai_survival_mature_episodes"], 0)
            self.assertIsNone(bundle["summary"]["git_mean_ai_line_survival_rate_mature"])


class TestCLIEndToEnd(unittest.TestCase):
    def test_cli_writes_json_bundle_and_flat_episodes_jsonl(self):
        with tempfile.TemporaryDirectory() as td:
            tdir = os.path.join(td, "proj")
            _write_jsonl(os.path.join(tdir, "s1.jsonl"), [
                {"type": "user", "timestamp": "2026-06-05T12:00:00Z",
                 "message": {"role": "user", "content": "check tests in foo.py"}},
                {"type": "assistant", "timestamp": "2026-06-05T12:00:10Z",
                 "message": {"id": "m1", "content": [
                     {"type": "tool_use", "id": "b1", "name": "Bash", "input": {"command": "pytest -q"}}]}},
                {"type": "user", "timestamp": "2026-06-05T12:00:15Z",
                 "message": {"role": "user", "content": [
                     {"type": "tool_result", "tool_use_id": "b1", "is_error": False, "content": "2 passed"}]}},
            ])
            out_json = os.path.join(td, "out.json")
            out_jsonl = os.path.join(td, "episodes.jsonl")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = be.main([
                    "--source", "claude-code", tdir,
                    "--no-git", "--redact-text",
                    "--out", out_json, "--episodes-jsonl", out_jsonl,
                ])
            self.assertEqual(rc, 0)
            with open(out_json, encoding="utf-8") as fh:
                bundle = json.load(fh)
            self.assertEqual(bundle["summary"]["verify_passes"], 1)
            with open(out_jsonl, encoding="utf-8") as fh:
                lines = [json.loads(line) for line in fh if line.strip()]
            self.assertEqual(len(lines), 1)
            self.assertEqual(lines[0]["git_status"], "skipped")
            self.assertNotIn("prompt_previews", lines[0])


class TestRealWorldRegressionsAndPrivacy(unittest.TestCase):
    def test_default_discovery_all_sources_uses_archive_dir(self):
        """Regression for Bug 1: discover_sources(source='all', explicit_path=None) must use
        insight.DEFAULT_ARCHIVE_DIR and deduplicate live + archive sessions without crashing."""
        import insight
        from unittest import mock

        with tempfile.TemporaryDirectory() as td:
            live = os.path.join(td, "live")
            arch = os.path.join(td, "archive")
            _write_jsonl(os.path.join(live, "proj1", "s-live.jsonl"), [
                {"type": "user", "timestamp": "2026-06-01T10:00:00Z", "message": {"role": "user", "content": "hi"}}
            ])
            _write_jsonl(os.path.join(arch, "proj1", "s-old.jsonl"), [
                {"type": "user", "timestamp": "2026-04-01T10:00:00Z", "message": {"role": "user", "content": "old"}}
            ])
            with mock.patch.object(insight, "DEFAULT_DIRS", [live]), \
                 mock.patch.object(insight, "DEFAULT_ARCHIVE_DIR", arch), \
                 mock.patch.object(insight, "_CODEX_ROOTS", [os.path.join(td, "no-codex")]), \
                 mock.patch.object(insight, "_desktop_roots", return_value=[]), \
                 mock.patch.object(insight, "_cursor_global_paths", return_value=[]), \
                 mock.patch.object(insight, "_cursor_workspace_dirs", return_value=[]), \
                 mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("CLAUDE_PROJECTS_DIR", None)
                os.environ.pop("CLAUDE_INSIGHT_ARCHIVE", None)
                found = be.discover_sources(source="all", explicit_path=None)
                self.assertIn("claude-code", found)
                basenames = sorted(os.path.basename(p) for p in found["claude-code"])
                self.assertEqual(basenames, ["s-live.jsonl", "s-old.jsonl"])

    def test_non_verify_commands_never_inflate_test_counts_and_strict_pytest(self):
        """Regression for Bug 2: non-test commands printing '<N> failed' or '<N> errors'
        must contribute 0 test counts, and prose lines inside test stdout must be ignored."""
        # Non-verify command with giant numbers in stdout
        r = be.parse_command_outcome(
            "processed 643512 failed rows, 122245 passed rows, 99999 errors",
            is_error=False,
            is_verify=False,
        )
        self.assertEqual(r["tests_passed"], 0)
        self.assertEqual(r["tests_failed"], 0)
        self.assertEqual(r["tests_skipped"], 0)

        # Verify command with noisy log line before genuine pytest summary
        noisy_verify = be.parse_command_outcome(
            "WARNING: imported 643512 errors from fixture\n=== 4 passed, 1 skipped in 0.12s ===",
            is_error=False,
            exit_code=0,
            is_verify=True,
        )
        self.assertEqual(noisy_verify["verify_status"], "pass")
        self.assertEqual(noisy_verify["tests_passed"], 4)
        self.assertEqual(noisy_verify["tests_failed"], 0)
        self.assertEqual(noisy_verify["tests_skipped"], 1)

        # End-to-end episode with zero test commands but huge numbers in Bash & Read output
        with tempfile.TemporaryDirectory() as td:
            tdir = os.path.join(td, "proj")
            _write_jsonl(os.path.join(tdir, "s-notest.jsonl"), [
                {"type": "user", "timestamp": "2026-06-05T12:00:00Z",
                 "message": {"role": "user", "content": "inspect the error log"}},
                {"type": "assistant", "timestamp": "2026-06-05T12:00:05Z",
                 "message": {"id": "m1", "content": [
                     {"type": "tool_use", "id": "b1", "name": "Bash", "input": {"command": "cat server.log"}},
                     {"type": "tool_use", "id": "r1", "name": "Read", "input": {"file_path": "/tmp/stats.txt"}},
                 ]}},
                {"type": "user", "timestamp": "2026-06-05T12:00:06Z",
                 "message": {"role": "user", "content": [
                     {"type": "tool_result", "tool_use_id": "b1", "is_error": False,
                      "content": "summary: 643512 failed, 122245 passed, 50000 errors"},
                     {"type": "tool_result", "tool_use_id": "r1", "is_error": False,
                      "content": "Ran 999999 tests in 1.0s\nFAILED (failures=500000)"},
                 ]}},
            ])
            bundle = be.build_benchmark_extract(source="claude-code", explicit_path=tdir, use_git=False)
            ep = bundle["episodes"][0]
            self.assertEqual(ep["verify_attempts"], 0)
            self.assertEqual(ep["tests_passed"], 0)
            self.assertEqual(ep["tests_failed"], 0)
            self.assertEqual(bundle["summary"]["tests_passed_total"], 0)
            self.assertEqual(bundle["summary"]["tests_failed_total"], 0)

    def test_edit_vs_write_lines_separated(self):
        """Incremental Edit churn must be separated from whole-file Write line counts."""
        with tempfile.TemporaryDirectory() as td:
            tdir = os.path.join(td, "proj")
            _write_jsonl(os.path.join(tdir, "s-ew.jsonl"), [
                {"type": "user", "timestamp": "2026-06-05T12:00:00Z",
                 "message": {"role": "user", "content": "create data.txt and update app.py"}},
                {"type": "assistant", "timestamp": "2026-06-05T12:00:10Z",
                 "message": {"id": "m1", "content": [
                     {"type": "tool_use", "id": "w1", "name": "Write",
                      "input": {"file_path": "/tmp/data.txt", "content": "\n".join(f"row {i}" for i in range(500))}},
                     {"type": "tool_use", "id": "e1", "name": "Edit",
                      "input": {"file_path": "/tmp/app.py", "old_string": "a = 1", "new_string": "a = 2\nb = 3"}},
                 ]}},
            ])
            bundle = be.build_benchmark_extract(source="claude-code", explicit_path=tdir, use_git=False)
            ep = bundle["episodes"][0]
            self.assertEqual(ep["edit_events"], 1)
            self.assertEqual(ep["write_events"], 1)
            self.assertEqual(ep["edit_lines_added"], 2)
            self.assertEqual(ep["edit_lines_removed"], 1)
            self.assertEqual(ep["write_lines_added"], 500)
            self.assertEqual(bundle["summary"]["edit_lines_added"], 2)
            self.assertEqual(bundle["summary"]["write_lines_added"], 500)

    def test_project_username_scrubbed_and_anonymize_is_share_safe(self):
        """Encoded -Users-<name>- project folders never leak username; --anonymize strips
        project/session/repo/file names, prompt previews, and raw shell commands."""
        with tempfile.TemporaryDirectory() as td:
            proj_dir = os.path.join(td, "-Users-felipeguarin-Dropbox-AI-Muse")
            _write_jsonl(os.path.join(proj_dir, "real-session-uuid-123.jsonl"), [
                {"type": "user", "timestamp": "2026-06-05T12:00:00Z",
                 "message": {"role": "user", "content": "fix secret_client.py for my-private-repo"}},
                {"type": "assistant", "timestamp": "2026-06-05T12:00:10Z",
                 "message": {"id": "m1", "content": [
                     {"type": "tool_use", "id": "e1", "name": "Edit",
                      "input": {"file_path": "/Users/felipeguarin/Dropbox/AI-Muse/secret_client.py",
                                "old_string": "x = 1", "new_string": "x = 2"}},
                     {"type": "tool_use", "id": "b1", "name": "Bash",
                      "input": {"command": "pytest /Users/felipeguarin/Dropbox/AI-Muse/tests/test_secret.py"}},
                 ]}},
                {"type": "user", "timestamp": "2026-06-05T12:00:12Z",
                 "message": {"role": "user", "content": [
                     {"type": "tool_result", "tool_use_id": "b1", "is_error": False, "content": "3 passed in 0.1s"}]}},
            ])

            # Normal run still strips username prefix from Claude Code project folder name
            plain = be.build_benchmark_extract(source="claude-code", explicit_path=td, use_git=False)
            self.assertEqual(plain["sessions"][0]["project"], "AI Muse")
            self.assertNotIn("felipeguarin", json.dumps(plain))

            # Anonymized run strips project name, session id, filenames (preserving ext), prompt text, & commands
            anon = be.build_benchmark_extract(
                source="claude-code", explicit_path=td, use_git=False, anonymize=True, anonymize_salt="test-salt"
            )
            dumped = json.dumps(anon)
            for sensitive in ("felipeguarin", "AI Muse", "real-session-uuid-123", "secret_client", "test_secret", "my-private-repo"):
                self.assertNotIn(sensitive, dumped)
            ep = anon["episodes"][0]
            self.assertTrue(ep["project"].startswith("proj_"))
            self.assertTrue(ep["session_id"].startswith("sess_"))
            self.assertEqual(ep["session_id"], anon["sessions"][0]["session_id"])
            self.assertTrue(ep["episode_id"].startswith(ep["session_id"] + "::ep"))
            self.assertEqual(len(ep["edited_files"]), 1)
            self.assertTrue(ep["edited_files"][0].startswith("file_"))
            self.assertTrue(ep["edited_files"][0].endswith(".py"))
            self.assertNotIn("prompt_previews", ep)
            self.assertIsNone(anon["tool_outcomes"][0]["cmd"])
            self.assertTrue(anon["summary"]["anonymized"])

    def test_generic_adapter_fallback_supports_antigravity_and_fx(self):
        """Any adapter registered in insight.ADAPTERS (such as antigravity or fx) must be
        extracted automatically via _extract_adapter_sessions."""
        import insight
        from unittest import mock

        class _FakeAdapter:
            name = "antigravity"
            archive_enabled = False

            @staticmethod
            def discover(p):
                return [p]

            @staticmethod
            def iter_events(path):
                yield {"role": "session", "project": "demo-app", "session_id": "ag-1"}
                yield {"role": "ts", "ts": "2026-06-06T10:00:00Z"}
                yield {"role": "user", "text": "fix parser.py and keep tests passing"}
                yield {"role": "ts", "ts": "2026-06-06T10:00:15Z"}
                yield {"role": "tool", "name": "edit", "file": "/tmp/demo-app/parser.py", "cmd": None, "meta": {}}
                yield {"role": "tool", "name": "bash", "file": None, "cmd": "pytest -q", "meta": {}}

        with mock.patch.dict(insight.ADAPTERS, {"antigravity": _FakeAdapter}, clear=False):
            bundle = be.build_benchmark_extract(source="antigravity", explicit_path="/tmp/fake.pb", use_git=False)
        self.assertEqual(bundle["summary"]["sources"], ["antigravity"])
        self.assertEqual(bundle["summary"]["episodes"], 1)
        ep = bundle["episodes"][0]
        self.assertEqual(ep["source"], "antigravity")
        self.assertEqual(ep["work_track"], "build_code")
        self.assertEqual(ep["edit_events"], 1)
        self.assertEqual(ep["verify_attempts"], 1)
        self.assertIsNone(ep["verify_pass_rate"])  # unknown exit status must not report 0%


def _git(cwd, *args, env=None):
    subprocess.run(["git", *args], cwd=cwd, check=True, stdout=subprocess.PIPE,
                   stderr=subprocess.PIPE, env=env or os.environ.copy())


class TestReviewFixes(unittest.TestCase):
    """Regression tests for the issues found reviewing the benchmark extractor."""

    def test_check_kind_ignores_installs_servers_and_mentions(self):
        for cmd in [
            "python -m pip install pytest",
            "pip install ruff mypy",
            "npm install --save-dev jest",
            "python3 -m http.server 8000",
            "curl localhost:3000/health",
            "docker compose up -d",
            "lsof -ti :3000 | xargs kill",
            "cat pytest.ini",
            "grep -rn eslint package.json",
            "ruff format .",
        ]:
            self.assertIsNone(be.check_kind(cmd), cmd)
        for cmd, kind in [
            ("pytest -q", "test"),
            ("cd api && python -m pytest tests/", "test"),
            ("uv run pytest -x", "test"),
            ("npm test", "test"),
            ("pnpm run test:unit", "test"),
            ("python manage.py test", "test"),
            ("npx tsc --noEmit", "typecheck"),
            ("ruff check .", "lint"),
            ("npm run lint", "lint"),
            ("cargo build --release", "build"),
            ("pip install -e . && pytest", "test"),
            (["bash", "-lc", "go test ./..."], "test"),
        ]:
            self.assertEqual(be.check_kind(cmd), kind, cmd)

    def test_passing_suite_not_flipped_by_log_noise(self):
        # "status 200" in test output used to be read as exit code 200 -> fail
        p = be.parse_command_outcome("test_api ... HTTP status 200\n===== 5 passed in 0.2s =====",
                                     is_error=False, is_verify=True)
        self.assertEqual(p["verify_status"], "pass")
        self.assertIsNone(p["exit_code"])
        # An expected, logged traceback inside a passing unittest run used to force "fail"
        u = be.parse_command_outcome(
            "Traceback (most recent call last):\n  logged on purpose\nRan 10 tests in 0.1s\n\nOK",
            is_error=False, is_verify=True)
        self.assertEqual(u["verify_status"], "pass")
        self.assertEqual(u["tests_passed"], 10)
        # Codex has no error flag, so the text exit code is still used there
        c = be.parse_command_outcome("Exit code: 1\nWall time: 2s", is_error=None, is_verify=True)
        self.assertEqual(c["exit_code"], 1)
        self.assertEqual(c["verify_status"], "fail")

    def test_unittest_failed_with_skips_is_counted(self):
        p = be.parse_command_outcome("Ran 10 tests in 0.1s\n\nFAILED (failures=2, skipped=1)",
                                     is_error=True, is_verify=True)
        self.assertEqual(p["tests_failed"], 2)
        self.assertEqual(p["tests_skipped"], 1)
        self.assertEqual(p["tests_passed"], 7)

    def test_edit_line_counts_ignore_unchanged_context(self):
        eds = be._parse_claude_edit_stats("Edit", {
            "file_path": "a.py",
            "old_string": "alpha = 1\nbeta = 2\ngamma = 3\ndelta = 4\nepsilon = 5",
            "new_string": "alpha = 1\nbeta = 2\ngamma = 30\ndelta = 4\nepsilon = 5",
        })
        self.assertEqual((eds[0]["added"], eds[0]["removed"]), (1, 1))
        self.assertEqual(eds[0]["added_lines"], ["gamma = 30"])
        multi = be._parse_claude_edit_stats("MultiEdit", {
            "file_path": "a.py",
            "edits": [{"old_string": "x = 1\ny = 2", "new_string": "x = 1\ny = 2\nz = 3"}],
        })
        self.assertEqual((multi[0]["added"], multi[0]["removed"]), (1, 0))

    def test_codex_legacy_shell_argv_counts_as_check(self):
        with tempfile.TemporaryDirectory() as td:
            _write_jsonl(os.path.join(td, "rollout-2025-06-02T09-00-00-abc.jsonl"), [
                {"timestamp": "2025-06-02T09:00:00Z", "type": "session_meta", "payload": {"id": "cx-old"}},
                {"timestamp": "2025-06-02T09:00:05Z", "type": "response_item",
                 "payload": {"type": "message", "role": "user",
                             "content": [{"type": "input_text", "text": "run the tests"}]}},
                {"timestamp": "2025-06-02T09:00:10Z", "type": "response_item",
                 "payload": {"type": "function_call", "call_id": "s1", "name": "shell",
                             "arguments": json.dumps({"command": ["bash", "-lc", "pytest -q"]})}},
                {"timestamp": "2025-06-02T09:00:20Z", "type": "response_item",
                 "payload": {"type": "function_call_output", "call_id": "s1",
                             "output": json.dumps({"output": "3 passed in 0.1s",
                                                   "metadata": {"exit_code": 0}})}},
            ])
            bundle = be.build_benchmark_extract(source="codex", explicit_path=td, use_git=False)
            ep = bundle["episodes"][0]
            self.assertEqual(ep["verify_attempts"], 1)
            self.assertEqual(ep["verify_passes"], 1)
            self.assertEqual(ep["tests_passed"], 3)

    def test_human_lines_in_same_commit_not_credited_to_ai_and_maturity(self):
        with tempfile.TemporaryDirectory() as td:
            repo = os.path.join(td, "r")
            os.makedirs(repo)
            _git(repo, "init", "-q")
            _git(repo, "config", "user.name", "T")
            _git(repo, "config", "user.email", "t@example.com")
            t0 = datetime(2026, 3, 1, 10, 0, 0, tzinfo=timezone.utc)
            f = os.path.join(repo, "svc.py")
            with open(f, "w", encoding="utf-8") as fh:
                fh.write("def base_function():\n    return 0\n")
            _git(repo, "add", "svc.py")
            _git(repo, "commit", "-qm", "init",
                 env=dict(os.environ, GIT_AUTHOR_DATE=t0.isoformat(), GIT_COMMITTER_DATE=t0.isoformat()))
            t_sess = t0 + timedelta(days=1)
            # The commit holds 2 AI lines plus 2 lines the human typed by hand
            with open(f, "w", encoding="utf-8") as fh:
                fh.write("def base_function():\n    return 0\n"
                         "def ai_helper_one():\n    return 'from the agent'\n"
                         "def human_written_fn():\n    return 'typed by a person'\n")
            _git(repo, "add", "svc.py")
            tc = t_sess + timedelta(minutes=20)
            _git(repo, "commit", "-qm", "work",
                 env=dict(os.environ, GIT_AUTHOR_DATE=tc.isoformat(), GIT_COMMITTER_DATE=tc.isoformat()))
            tdir = os.path.join(td, "transcripts", "r")
            _write_jsonl(os.path.join(tdir, "s.jsonl"), [
                {"type": "user", "timestamp": t_sess.isoformat(), "cwd": repo,
                 "message": {"role": "user", "content": "add a helper to svc.py"}},
                {"type": "assistant", "timestamp": (t_sess + timedelta(seconds=20)).isoformat(),
                 "message": {"id": "m1", "model": "claude-opus-4-6", "content": [{
                     "type": "tool_use", "id": "t1", "name": "Edit",
                     "input": {"file_path": f, "old_string": "    return 0",
                               "new_string": "    return 0\ndef ai_helper_one():\n    return 'from the agent'"}}]}},
            ])
            bundle = be.build_benchmark_extract(
                source="claude-code", explicit_path=os.path.join(td, "transcripts"),
                use_git=True, now_dt=t_sess + timedelta(days=30), anonymize=True, anonymize_salt="x")
            ep = bundle["episodes"][0]
            g = ep["git"]
            self.assertEqual(g["lines_committed_in_window"], 4)
            self.assertEqual(g["ai_lines_committed"], 2)
            self.assertAlmostEqual(g["ai_share_of_committed_lines"], 0.5)
            self.assertEqual(g["ai_lines_surviving_in_head"], 2)
            self.assertTrue(g["survival_mature"])
            self.assertEqual(bundle["summary"]["git_ai_survival_mature_episodes"], 1)
            self.assertEqual(bundle["summary"]["git_mean_ai_line_survival_rate_mature"], 1.0)
            # Share-safe export keeps the day only (exact times can be matched to public commits)
            self.assertEqual(ep["start_ts"], "2026-03-02")
            self.assertEqual(len(bundle["extracted_at"]), 10)
            self.assertIsInstance(g["age_days"], int)


if __name__ == "__main__":
    unittest.main()
