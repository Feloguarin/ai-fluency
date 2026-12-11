"""Calibration of the V2 detectors for planning, checks, handoffs, sharing and solo runs.

Every session here is made up. None of it comes from real logs."""
import tempfile
import unittest
from pathlib import Path

import insight
from test_v2_engine import edit, finish, prompt, result, shell, tool, write_session


def notification(call_id, status="completed", summary="Agent finished", body="Done."):
    text = (f"<task-notification>\n<task-id>t1</task-id>\n<tool-use-id>{call_id}</tool-use-id>\n"
            f"<status>{status}</status>\n<summary>{summary}</summary>\n<result>{body}</result>\n"
            "</task-notification>")
    return {"type": "attachment", "attachment": {"type": "queued_command", "prompt": text}}


def launched(call_id, output="Async agent launched successfully."):
    row = result(call_id, output)
    row["toolUseResult"] = {"status": "async_launched", "isAsync": True, "agentId": "a1"}
    return row


class ShellReadingTest(unittest.TestCase):
    def shell(self, command):
        return insight._v2_shell(command)

    def test_reading_commands_change_nothing(self):
        for command in ("cat app.py", "grep -n run app.py | head", "sed -n 1,20p app.py",
                        "git status --short && git diff", "ls -la src", "wc -l notes.md"):
            with self.subTest(command=command):
                self.assertFalse(self.shell(command)["edit"])

    def test_scratch_and_null_writes_are_not_changes(self):
        for command in ("pytest > /tmp/out.txt 2>&1", "echo hi > /dev/null",
                        "cat > \"$TMPDIR/probe.py\" <<'EOF'\nprint(1)\nEOF",
                        "mkdir -p build-output && cp a.png build-output/a.png"):
            with self.subTest(command=command):
                self.assertFalse(self.shell(command)["edit"])

    def test_real_writes_are_changes(self):
        cases = {
            "echo x >> src/app.py": ("src/app.py",),
            "sed -i '' 's/a/b/' src/app.py": ("src/app.py",),
            "python3 - <<'EOF'\np='src/app.py'\ns=open(p).read()\nopen(p,'w').write(s)\nEOF": ("src/app.py",),
            "python3 -I - <<'E'\ndef app(p, t):\n    open(p, 'a').write(t)\napp('notes/LOG.md', 'x')\nE":
                ("notes/LOG.md",),
        }
        for command, targets in cases.items():
            with self.subTest(command=command):
                shell = self.shell(command)
                self.assertTrue(shell["edit"])
                self.assertEqual(shell["targets"], targets)

    def test_scripts_that_only_write_temp_files_change_nothing(self):
        command = ("python3 -c 'import tempfile, os\nwith tempfile.TemporaryDirectory() as d:\n"
                   "    open(os.path.join(d, \"x.json\"), \"w\").write(\"{}\")'")
        self.assertFalse(self.shell(command)["edit"])

    def test_project_scripts_are_checks_named_by_what_they_do(self):
        cases = {"tools/test.sh": "tests", "./build.sh": "build", "scripts/capture.sh home": "browser",
                 "bash scripts/smoke.sh": "tests", "./node_modules/.bin/tsc --noEmit": "build",
                 "scripts/release_ready.sh": "run"}
        for command, kind in cases.items():
            with self.subTest(command=command):
                self.assertEqual(self.shell(command)["checks"], (kind,))

    def test_a_pipe_hides_the_exit_status(self):
        self.assertTrue(self.shell("pytest -q | tail -3")["masked"])
        self.assertFalse(self.shell("pytest -q && echo ok")["masked"])

    def test_release_before_a_change_in_the_same_command(self):
        self.assertFalse(self.shell("git push origin main && rm -f state/STOP")["edit_first"])
        self.assertTrue(self.shell("rm -f src/old.py && git push origin main")["edit_first"])

    def test_counts_read_well(self):
        self.assertEqual(insight._v2_count(1, "tool"), "1 tool")
        self.assertEqual(insight._v2_count(3, "tool"), "3 tools")


class CalibratedHabitsTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name) / ".claude" / "projects" / "demo"

    def session(self, name, *rows, day=1):
        return write_session(self.project, f"{name}.jsonl", rows, day)

    def report(self):
        corpus = insight.parse(sorted(self.project.glob("*.jsonl")), insight.ClaudeCodeAdapter)
        return insight.build_report_data_v2(corpus)

    def habit(self, key):
        h = self.report()["habits"][key]
        return h["x"], h["n"], h["u"]

    def test_notes_written_after_a_check_keep_the_check(self):
        self.session("notes", prompt(), edit(), shell(), result("test", "2 passed", 0),
                     tool("Write", "note", file_path="NOTES.md", content="done"), finish())
        self.assertEqual(self.habit("check_last_change"), (1, 1, 0))

    def test_check_in_the_same_command_as_the_change(self):
        self.session("same", prompt(), shell("both", "sed -i '' 's/a/b/' app.py && pytest -q"),
                     result("both", "3 passed", 0), finish())
        self.assertEqual(self.habit("check_last_change"), (1, 1, 0))

    def test_zero_failed_is_not_a_failure(self):
        self.session("ci", prompt(), edit(), shell("ci", "scripts/ci.sh 2>&1 | tail -3"),
                     result("ci", "tests: 12 passed, 0 failed\nci: GREEN"), finish())
        detail = self.report()["habits"]["check_last_change"]["detail"]
        self.assertEqual((detail["passed"], detail["failed"]), (1, 0))

    def test_detail_counts_checked_tasks(self):
        self.session("twice", prompt(), edit(), shell("a", "pytest -q"), result("a", "1 failed", 1),
                     edit("fix"), shell("b", "pytest -q"), result("b", "2 passed", 0),
                     shell("c", "npm run build"), result("c", "built", 0), finish())
        h = self.report()["habits"]["check_last_change"]
        self.assertEqual((h["x"], h["n"]), (1, 1))
        self.assertEqual({k: h["detail"][k] for k in ("passed", "failed", "unknown", "kinds")},
                         {"passed": 1, "failed": 0, "unknown": 0, "kinds": {"tests": 1}})

    def test_duplicate_call_records_are_one_call(self):
        call = shell("t1", "pytest -q")
        copy = shell("t1", "cd /work && pytest -q")
        self.session("dup", prompt(), edit(), call, result("t1", "2 passed", 0), copy, finish())
        self.assertEqual(self.habit("check_last_change"), (1, 1, 0))

    def test_background_agent_joins_through_its_notification(self):
        task = "Edit app.py only. Done when the tests pass."
        self.session("bg", prompt(), tool("Agent", "agent", prompt=task, subagent_type="general-purpose"),
                     launched("agent"), notification("agent"), shell(), result("test", "2 passed", 0), finish())
        self.assertEqual(self.habit("check_handoffs"), (1, 1, 0))

    def test_background_command_takes_its_status_from_the_notification(self):
        self.session("bgcmd", prompt(), edit(), shell("t", "pytest -q"),
                     result("t", "Command running in background with ID: b1"),
                     notification("t", status="failed", summary="pytest failed (exit code 1)"), finish())
        detail = self.report()["habits"]["check_last_change"]["detail"]
        self.assertEqual(detail["failed"], 1)

    def test_review_and_research_helpers_are_not_work_to_check(self):
        self.session("explore", prompt(), tool("Agent", "a", prompt="Find where login lives.",
                                               subagent_type="Explore"), result("a", "In auth.py."), finish())
        self.session("review", prompt(), tool("Agent", "b", prompt="Review the uncommitted diff.",
                                              subagent_type="reviewer"), result("b", "Looks fine."), finish())
        self.assertEqual(self.habit("check_handoffs"), (0, 0, 0))

    def test_a_failed_check_after_a_handoff_must_be_fixed(self):
        task = "Edit app.py only. Done when the tests pass."
        self.session("fixed", prompt(), tool("Agent", "a", prompt=task), result("a", "Updated."),
                     shell("t1", "pytest -q"), result("t1", "1 failed", 1),
                     shell("t2", "pytest -q"), result("t2", "2 passed", 0), finish())
        self.session("left", prompt(), tool("Agent", "a", prompt=task), result("a", "Updated."),
                     shell("t1", "pytest -q"), result("t1", "1 failed", 1), finish())
        self.assertEqual(self.habit("check_handoffs"), (1, 2, 0))

    def test_discussing_first_or_a_numbered_brief_is_a_plan(self):
        big = [edit("a", "app.py"), edit("b", "ui.py"), edit("c", "db.py")]
        self.session("discussed", prompt("How should we split the importer?"), finish(),
                     prompt("Good, go with option two."), *big, finish())
        self.session("numbered", prompt("Do this:\n1. Move parsing to parse.py\n2. Add a test"), *big, finish())
        self.session("straight", prompt("Build the importer."), *big, finish())
        self.assertEqual(self.habit("plan_first"), (2, 3, 0))

    def test_pushing_before_a_cleanup_counts_the_checked_version(self):
        self.session("push", prompt(), edit(), shell(), result("test", "2 passed", 0),
                     shell("p", "git push origin main && rm -f state/STOP"), finish())
        self.assertEqual(self.habit("check_before_sharing"), (1, 1, 0))

    def test_a_big_change_needs_a_second_review_before_sharing(self):
        big = [edit("a", "app.py"), edit("b", "ui.py"), edit("c", "db.py")]
        self.session("alone", prompt(), *big, shell(), result("test", "2 passed", 0),
                     shell("p", "git push"), finish())
        self.session("reviewed", prompt(), *big,
                     tool("Agent", "r", prompt="Review the uncommitted diff.", subagent_type="reviewer"),
                     result("r", "One finding."), shell(), result("test", "2 passed", 0),
                     shell("p", "git push"), finish())
        self.assertEqual(self.habit("check_before_sharing"), (1, 2, 0))

    def test_scripted_sessions_are_unattended_and_agent_messages_do_not_split_runs(self):
        for day in range(1, 11):
            rows = [dict(prompt("Run one loop step."), entrypoint="sdk-cli"), edit(), shell(),
                    result("test", "2 passed", 0),
                    prompt("Another Claude session sent a message: <agent-message from=\"x\"> done"),
                    edit("e2", "ui.py"), finish()]
            self.session(f"loop-{day}", *rows, day=day)
        runs = self.report()["runs"]
        self.assertEqual((runs["count"], runs["unattended"], runs["unattended_checked"]), (10, 10, 0))
        self.assertEqual(runs["longest"], 3)

    def test_setup_evidence_says_what_was_seen(self):
        for day in (1, 2, 3):
            self.session(f"miss-{day}", prompt(), edit(), finish(), day=day)
        items = [item for item in self.report()["setup"] if item["kind"] == "automatic_check"]
        self.assertEqual(items[0]["evidence"], "3 coding tasks ended without a check")


class SetupSuggestionThresholdTests(unittest.TestCase):
    def _ep(self, checked):
        return {"code": False, "material": False, "check_last_change": None,
                "source": "claude", "runs": [(5, True, checked, True)]}

    def test_no_background_tip_when_most_runs_were_checked(self):
        eps = [self._ep(True) for _ in range(20)] + [self._ep(False) for _ in range(3)]
        titles = [i["title"] for i in insight._v2_automatic_items(eps)]
        self.assertNotIn("Check the work the AI does alone", titles)

    def test_background_tip_counts_only_unchecked_runs(self):
        eps = [self._ep(True) for _ in range(5)] + [self._ep(False) for _ in range(4)]
        item = [i for i in insight._v2_automatic_items(eps) if i["title"] == "Check the work the AI does alone"][0]
        self.assertEqual(item["count"], 4)
        self.assertEqual(item["evidence"], "5 of 9 unattended runs that changed files ended with a check")


if __name__ == "__main__":
    unittest.main()
