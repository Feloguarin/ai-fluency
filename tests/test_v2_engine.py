import json
from collections import Counter
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

import insight


ROOT = Path(__file__).resolve().parents[1]
BRIEF = "Add a feature to app.py. Only change that file. Done when the tests pass."


def prompt(text=BRIEF):
    return {"type": "user", "message": {"content": text}}


def tool(name, call_id, **args):
    return {"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": call_id, "name": name, "input": args}]}}


def result(call_id, output, exit_code=None):
    row = {"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": call_id, "content": output}]}}
    if exit_code is not None:
        row["toolUseResult"] = {"exitCode": exit_code}
    return row


def edit(call_id="edit", path="app.py"):
    return tool("Edit", call_id, file_path=path)


def finish():
    return {"type": "assistant", "message": {"content": "Done.", "stop_reason": "end_turn"}}


def shell(call_id="test", command="pytest -q"):
    return tool("Bash", call_id, command=command)


def write_session(folder, name, rows, day=1):
    folder.mkdir(parents=True, exist_ok=True)
    start = datetime(2026, 12, day, tzinfo=timezone.utc)
    path = folder / name
    with path.open("w", encoding="utf-8") as fh:
        for index, row in enumerate(rows):
            row = dict(row)
            row.setdefault("timestamp", (start + timedelta(seconds=index)).isoformat())
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return path


class ReportV2Test(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.project = self.home / ".claude" / "projects" / "demo"

    def session(self, name, *rows, day=1):
        return write_session(self.project, f"{name}.jsonl", rows, day)

    def report(self):
        corpus = insight.parse(sorted(self.project.glob("*.jsonl")), insight.ClaudeCodeAdapter)
        return insight.build_report_data_v2(corpus)

    def test_task_start_and_plan_before_edit(self):
        self.session("planned", prompt(), tool("TodoWrite", "plan"),
                     edit("a", "app.py"), edit("b", "ui.py"), edit("c", "db.py"), prompt("yes"), finish())
        self.session("late", prompt("Build a tool"), edit("a", "app.py"),
                     tool("TodoWrite", "late"), edit("b", "ui.py"), edit("c", "db.py"), finish())
        self.session("small", prompt("Add a feature"), edit(), finish())
        h = self.report()["habits"]
        self.assertEqual(h["say_what_you_need"]["detail"], {
            "parts": {"goal": 3, "limit": 1, "done": 1}, "briefs": 3,
        })
        self.assertEqual((h["say_what_you_need"]["x"], h["say_what_you_need"]["n"]), (1, 3))
        self.assertEqual(h["plan_first"]["detail"], {"big": 2, "planned": 1})

    def test_coaching_distinguishes_plan_artifacts_and_requests(self):
        for index, text in enumerate(("Build the app", "Build the app. Make a plan first.")):
            self.session(str(index), prompt(text), tool("TodoWrite", "plan"),
                         edit("a", "app.py"), edit("b", "ui.py"), edit("c", "db.py"), finish())
        row = self.report()["coaching"]["dimensions"]["Delegation"]
        self.assertEqual((row["observed"], row["human_plans"]), (2, 1))

    def test_coaching_keeps_requests_in_time_order_and_results_separate(self):
        self.session("negative", prompt("Fix app.py. Don't run the tests."), edit(), shell(),
                     result("test", "3 passed", 0), finish())
        self.session("early", prompt("Fix app.py and run the tests."), edit(), shell(),
                     result("test", "1 failed", 1), shell("push", "git push"), finish())
        self.session("late", prompt("Fix app.py"), edit(), shell(), result("test", "3 passed", 0),
                     prompt("Run the tests"), finish())
        self.session("pending", prompt(), edit(), shell(), shell("push", "git push"), finish())
        self.session("stale", prompt(), edit(), shell(), result("test", "3 passed", 0),
                     edit("again"), shell("push", "git push"), finish())
        rows = self.report()["coaching"]["dimensions"]
        self.assertEqual(rows["Discernment"]["check_results"], {"requested": 1, "unattributed": 2, "failed": 1})
        self.assertEqual(rows["Discernment"]["unclear"], 1)
        self.assertEqual(rows["Diligence"]["unclear"], 1)
        self.assertEqual(rows["Diligence"]["not_observed"], 2)
        self.assertNotIn("app.py", json.dumps(rows))

    def test_coaching_does_not_credit_a_linked_spec_as_human_text(self):
        self.session("spec", prompt("Build a tool following spec.md."),
                     tool("Read", "spec", file_path="spec.md"),
                     result("spec", "Done when the tests pass."), edit(), finish())
        data = self.report()["coaching"]
        self.assertEqual(data["dimensions"]["Description"]["observed"], 0)
        self.assertIsNone(data["action"])

    def test_coaching_thresholds_and_missing_results(self):
        for index in range(20):
            checks = [shell(), result("test", "3 passed", 0)] if index < 17 else []
            self.session(str(index), prompt(), edit(), *checks, finish())
        self.assertIsNone(self.report()["coaching"]["action"])
        self.session("16", prompt(), edit(), finish())
        self.assertEqual(self.report()["coaching"]["action"]["dimension"], "Discernment")
        for index in range(6):
            self.session("pending" + str(index), prompt(), edit(), shell(), finish())
        self.assertIsNone(self.report()["coaching"]["action"])

    def test_default_paths_skip_old_scoring(self):
        from unittest.mock import patch
        self.session("only", prompt(), edit(), finish())
        with patch.dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home)), \
                patch.object(insight, "analyze", side_effect=AssertionError("unexpected legacy score")):
            for source in ("claude-code", "all"):
                self.assertEqual(insight.main(["--source", source, "--no-open", "--quiet",
                                               "--no-archive", "-o", str(self.home / "report.html")]), 0)

    def test_linked_spec_can_add_done_criteria(self):
        self.session("spec", prompt("Build a tool following spec.md."),
                     tool("Read", "spec", file_path="spec.md"),
                     result("spec", "Only change app.py. Done when the tests pass."),
                     edit(), finish())
        self.assertEqual(self.report()["habits"]["say_what_you_need"]["x"], 1)

    def test_checks_pass_fail_unknown_and_need_final_state(self):
        self.session("green", prompt(), edit(), shell(), result("test", "collected results", 0), finish())
        self.session("red", prompt(), edit(), shell(), result("test", "=== 1 failed in 0.05s ==="), finish())
        self.session("missing", prompt(), edit(), shell(), finish())
        self.session("changed-after", prompt(), edit(), shell(), result("test", "2 passed in 0.1s"),
                     edit("later"), finish())
        self.session("changes-during", prompt(), edit(), shell(), edit("later"),
                     result("test", "2 passed in 0.1s"), finish())
        self.session("re-read", prompt(), edit(), tool("Read", "read", file_path="app.py"),
                     result("read", "def run(): pass"), finish())
        self.session("no-tests", prompt(), edit(), shell(), result("test", "Ran 0 tests in 0.0s\nOK", 0), finish())
        self.session("truncated", prompt(), edit())
        habit = self.report()["habits"]["check_last_change"]
        self.assertEqual((habit["x"], habit["n"], habit["u"]), (2, 5, 3))
        self.assertEqual({k: habit["detail"][k] for k in ("passed", "failed", "unknown", "kinds")},
                         {"passed": 1, "failed": 1, "unknown": 0, "kinds": {"tests": 2}})

    def test_check_commands_have_to_run_something(self):
        result_rows = (
            ("python3 app.py", "run"), ("npm run build", "build"), ("pytest", "tests"),
            ("curl http://localhost:3000", "browser"), ("cat app.py", None),
            ("rg pytest package.json", None), ("echo pytest", None),
            ("python -c 'print(open(\"app.py\").read())'", None),
            ("npm run test -- --collect-only", None),
        )
        for command, kind in result_rows:
            with self.subTest(command=command):
                checks, _ = insight._v2_command_actions(command)
                self.assertEqual(checks, [kind] if kind else [])
        self.assertEqual(insight._v2_command_actions("git push"), ([], True))
        self.assertEqual(insight._v2_command_actions("gh pr view 123"), ([], False))

    def test_browser_is_a_check_when_it_returns(self):
        self.session("screenshot", prompt(), edit(), tool("mcp__browser__browser_snapshot", "snap"),
                     result("snap", [{"type": "image", "source": {"type": "base64", "data": "AAAA"}}]), finish())
        habit = self.report()["habits"]["check_last_change"]
        self.assertEqual((habit["x"], habit["n"], habit["u"]), (1, 1, 0))
        self.assertEqual(habit["detail"]["unknown"], 1)
        self.assertEqual(habit["detail"]["kinds"], {"browser": 1})

    def test_codex_joins_async_shell_result_to_check(self):
        def response(kind, **kw):
            return {"type": "response_item", "payload": {"type": kind, **kw}}

        rows = [
            {"type": "session_meta", "payload": {"id": "codex", "cwd": "/tmp/demo"}},
            response("message", role="user", content=[{"type": "input_text", "text": BRIEF}]),
            response("custom_tool_call", name="apply_patch", call_id="edit",
                     input="*** Begin Patch\n*** Update File: app.py\n+x = 1\n*** End Patch"),
            response("function_call", name="exec_command", call_id="run", arguments={"cmd": "pytest"}),
            response("function_call_output", call_id="run",
                     output="Chunk ID: abc\nProcess running with session ID 42\nOutput:\n"),
            response("function_call", name="write_stdin", call_id="poll", arguments={"session_id": 42, "chars": ""}),
            response("function_call_output", call_id="poll",
                     output=[{"type": "text", "text": "Process exited with code 0\nOutput:\n2 passed in 0.1s"}]),
            response("message", role="assistant", phase="final_answer", content=[]),
        ]
        path = write_session(self.project, "rollout-fixture.jsonl", rows)
        data = insight.build_report_data_v2(insight.parse([path], insight.CodexAdapter))
        self.assertEqual(data["data"]["tools"], ["codex"])
        self.assertEqual(data["runs"], None)
        self.assertEqual(data["habits"]["check_last_change"]["x"], 1)
        self.assertEqual(data["habits"]["check_last_change"]["detail"]["passed"], 1)

    def test_corrections_are_precise_or_missing_by_episode(self):
        self.session("specific", prompt(), edit(), prompt("No, change app.py to use a 30 second timeout."), finish())
        self.session("vague", prompt(), edit(), prompt("No, try again."), finish())
        self.session("reset", prompt(), edit(), prompt("No, try again."), edit("two"),
                     prompt("No, still broken."), prompt("/clear"))
        self.session("clean", prompt(), edit(), finish())
        h = self.report()["habits"]["exact_fixes"]
        self.assertEqual((h["x"], h["n"], h["u"]), (2, 3, 0))

    def test_repeat_corrections_make_a_rule_until_one_is_written(self):
        for day in (1, 2):
            self.session(f"correction-{day}", prompt(), edit(),
                         prompt("No, please use plain English with simple words."), finish(), day=day)
        report = self.report()
        items = report["setup"]
        self.assertEqual(items[0]["kind"], "rule")
        self.assertEqual(items[0]["count"], 2)
        self.assertIn("global instructions", items[0]["prompt"])
        self.assertEqual(report["habits"]["rules"]["n"], 1)
        self.session("rule", prompt("Write the project instructions."),
                     tool("Write", "rule", file_path="AGENTS.md", content="Always use plain English in every response."),
                     finish(), day=3)
        self.session("reuse-rule", prompt(), tool("Read", "read", file_path="AGENTS.md"), edit(), finish(), day=4)
        report = self.report()
        self.assertFalse(any(item["kind"] == "rule" for item in report["setup"]))
        self.assertEqual(report["habits"]["rules"]["x"], 1)

    def test_opposing_preferences_are_suppressed(self):
        for day, text in enumerate((
                "Never use em dashes in the written explanation.",
                "Never use em dashes in the written explanation.",
                "Always use em dashes in the written explanation."), 1):
            self.session(str(day), prompt(text), finish(), day=day)
        self.assertFalse(self.report()["setup"])

    def test_saved_steps_and_project_note(self):
        handoff = "Write a handoff plan for a fresh session. First read the brief, then write the plan."
        for day in (1, 2, 3):
            self.session(f"manual-{day}", prompt(handoff), finish(), day=day)
            self.session(f"note-{day}", prompt("For this project, only change the files in the demo folder."),
                         finish(), day=day)
        self.assertEqual({item["kind"] for item in self.report()["setup"]}, {"saved_steps", "project_note"})
        self.session("saved", prompt("/handoff"), tool("Skill", "skill", skill="handoff"), finish(), day=4)
        data = self.report()
        self.assertEqual((data["habits"]["saved_steps"]["x"], data["habits"]["saved_steps"]["n"]), (1, 3))
        self.assertFalse(any(item["kind"] == "saved_steps" for item in data["setup"]))

    def test_handoff_needs_a_join_and_a_passing_check(self):
        task = "Edit app.py only. Done when the tests pass. Return the result."
        self.session("joined", prompt(), tool("Agent", "agent", prompt=task),
                     result("agent", "Updated the file."), shell(), result("test", "2 passed"), finish())
        self.session("joined-failed", prompt(), tool("Agent", "agent", prompt=task),
                     result("agent", "Updated the file."), shell(), result("test", "2 failed"), finish())
        self.session("unjoined", prompt(), tool("Agent", "agent", prompt=task, run_in_background=True),
                     result("agent", "Launched a background agent."), shell(), result("test", "2 passed"), finish())
        habit = self.report()["habits"]["check_handoffs"]
        self.assertEqual((habit["x"], habit["n"], habit["u"]), (1, 2, 1))

    def test_release_checks_need_the_version_and_big_changes_need_review(self):
        self.session("good", prompt(), edit(), shell(), result("test", "2 passed"), shell("push", "git push"), finish())
        self.session("stale", prompt(), edit(), shell(), result("test", "2 passed"), edit("late"),
                     shell("push", "git push"), finish())
        self.session("needs-review", prompt(), edit("a", "app.py"), edit("b", "view.py"), edit("c", "data.py"),
                     shell(), result("test", "2 passed"), shell("push", "git push"), finish())
        self.session("reviewed", prompt(), edit("a", "app.py"), edit("b", "view.py"), edit("c", "data.py"),
                     shell(), result("test", "2 passed"), prompt("Independent review approved. No findings."),
                     shell("push", "git push"), finish())
        habit = self.report()["habits"]["check_before_sharing"]
        self.assertEqual((habit["x"], habit["n"], habit["u"]), (2, 4, 0))

    def test_solo_runs_count_actual_calls_and_scheduled_work(self):
        rows = []
        for n in range(10):
            rows += [{"type": "system", "subtype": "scheduled_task_fire"}, edit(f"e{n}"), finish()]
        rows += [{"type": "system", "subtype": "scheduled_task_fire"},
                 edit(), shell(), result("test", "3 passed"), finish()]
        self.session("schedule", *rows)
        self.assertEqual(self.report()["runs"], {
            "count": 11, "usual": 1, "p90": 1, "longest": 2, "unattended": 11, "unattended_checked": 1,
        })

    def test_spanish_whole_phrases_and_minimum_to_show(self):
        for index in range(12):
            self.session(f"market-{index}", prompt("Investiga el mercado y compara competidores."), finish())
        for index in range(7):
            self.session(f"software-{index}", prompt("Sí."),
                         prompt("Corrige este error en la pantalla."), finish())
        self.session("meeting", prompt("Resume la reunión para el equipo."), finish())
        self.session("partial", prompt("Esto es una superinvestigación de mercado."), finish())
        uses = self.report()["uses"]
        self.assertTrue(uses["show"])
        self.assertEqual((uses["total"], uses["classified"]), (21, 20))
        self.assertEqual([family["key"] for family in uses["families"]], ["research", "software", "learning"])
        self.assertEqual(uses["families"][0]["uses"][0]["n"], 12)

    # ---- Calibration B: how the person asks, and what they use AI for (made-up text only) ----

    def at(self, minutes, row):
        row = dict(row)
        row["timestamp"] = (datetime(2026, 12, 1, tzinfo=timezone.utc) + timedelta(minutes=minutes)).isoformat()
        return row

    def test_done_check_phrases_in_english_and_spanish(self):
        done = lambda text: insight._v2_brief_parts(text)[2]
        for text in ("Fix the parser and make sure the tests pass.", "The page should show the total price.",
                     "Keep going until the build is green.", "Then verify that the export still works.",
                     "The endpoint should return a 404 for unknown ids.", "Add a regression test for each bug.",
                     "Arregla el login y asegúrate de que funcione en el móvil.",
                     "La función debe devolver una lista vacía.", "Corre los tests al final."):
            self.assertTrue(done(text), text)
        for text in ("Please verify if we need this library.", "Every tool prints a short summary.",
                     "Summarize the meeting notes for me.", "Revisa el tono del correo."):
            self.assertFalse(done(text), text)
        # A full brief: the goal, a limit (or linked context), and a done-check.
        self.assertEqual(insight._v2_brief_parts(
            "Add a search box to app.py. Only change that file. Make sure the tests pass."), (True, True, True))
        self.assertEqual(insight._v2_brief_parts(
            "Crea un script en tools/export.py sin tocar la base de datos; las pruebas deben pasar."),
            (True, True, True))

    def test_only_the_persons_task_starts_count_as_briefs(self):
        self.session("relayed", prompt("Another Claude session sent a message: <agent-message from=\"x\"> "
                                       "Done. Make sure the tests pass. Only change app.py."), finish())
        self.session("probe", prompt("Reply with exactly: ok"), finish())
        self.session("hello", prompt("hi"), finish())
        self.session("brief", prompt(), edit(), finish())
        self.session("paused",
                     self.at(0, prompt("Build a small CLI tool for notes.")), self.at(1, edit()), self.at(2, finish()),
                     self.at(40, prompt("ok now also add a delete command")), self.at(41, edit("e2")),
                     self.at(42, finish()),
                     self.at(90, prompt("Create a backup script in tools/backup.sh. Only touch that file. "
                                        "Done when it runs without errors.")),
                     self.at(91, edit("e3", "tools/backup.sh")), self.at(92, finish()))
        habit = self.report()["habits"]["say_what_you_need"]
        # brief, the paused session's first task, and its new request after a pause.
        self.assertEqual((habit["x"], habit["n"]), (2, 3))
        self.assertEqual(habit["detail"]["briefs"], 3)

    def test_corrections_find_negative_feedback_in_english_and_spanish(self):
        fix = lambda text: insight._v2_correction(text, [])
        for text in ("No em dashes, never use em dashes.", "no digas lo que no hace, sino lo que hace",
                     "You broke the login page. Put the old blue button back on the login page.",
                     "Not like that. Use a 30 second timeout in config.py instead of 10.",
                     "no acepta archivos md, porfa convierte todo a pdf"):
            self.assertIs(fix(text), True, text)
        for text in ("its not working", "no sirve", "It still fails.", "Same error as before.",
                     "Traceback (most recent call last):\n  File \"app.py\", line 3\nValueError: bad",
                     "sigue igual", "i dont see it"):
            self.assertIs(fix(text), False, text)
        for text in ("Actually, can you also add a dark mode?", "I asked another AI to review this plan.",
                     "explain this in simple words: " + "the old design was wrong for mobile users. " * 6,
                     "Implement the plan as specified. Do not create the to-dos again.",
                     "Another Claude session sent a message: <agent-message> that's wrong"):
            self.assertIsNone(fix(text), text)

    def test_a_correction_after_a_pause_counts(self):
        self.session("pause", self.at(0, prompt()), self.at(1, edit()), self.at(2, finish()),
                     self.at(60, prompt("It's still not working, the button does nothing.")),
                     self.at(61, edit("e2")), self.at(62, finish()))
        habit = self.report()["habits"]["exact_fixes"]
        self.assertEqual((habit["x"], habit["n"]), (0, 1))

    def test_uses_read_wording_and_signals_in_both_languages(self):
        classify = lambda *texts, actions=(): insight._v2_classify_use(list(texts), list(actions))
        self.assertEqual(classify("Research the best tools for invoicing small teams."), "market_research")
        self.assertEqual(classify("Spider all slack channels and give me a rundown."), "meeting_summaries")
        self.assertEqual(classify("Revisa los canales y dame un resumen de la reunión."), "meeting_summaries")
        self.assertEqual(classify("Brainstorm ideas for a weekend side project."), "ideation")
        self.assertEqual(classify("The checkout page is broken, the tests are failing."), "bug_fixing")
        self.assertEqual(classify("Quiero una página que hable sobre mí."), "feature_building")
        self.assertEqual(classify("Is this contract legal? They told me to sign it."), "policy_checks")
        # Folder names and links are not the work, and a tool signal alone cannot decide.
        self.assertIsNone(classify("read ~/Work/Strategy/notes.md"))
        self.assertIsNone(classify("open it", actions=[{"name": "web_search"}]))
        # A pasted letter that mentions meetings is the person's writing, not a meeting summary.
        self.assertIsNone(classify("help me fix the spelling: " + "Hi team, after our meetings last week " * 8))
        # Only relayed or automatic text: not one of the person's conversations.
        self.assertIs(classify("Delegated task node:abc finished."), False)

    def test_relayed_conversations_are_left_out_of_the_use_total(self):
        for index in range(20):
            self.session(f"research-{index}", prompt("Research competitors for a note app."), finish())
        self.session("relay", prompt("The following is the Codex agent history added since your last approval."),
                     finish())
        uses = self.report()["uses"]
        self.assertEqual((uses["total"], uses["classified"], uses["show"]), (20, 20, True))

    def test_style_rules_come_from_any_message_with_plain_evidence(self):
        for day in (1, 2):
            self.session(f"plain-{day}", prompt("Fix the header in app.py."), edit(),
                         prompt("Now summarize it in simple English."), finish(), day=day)
        report = self.report()
        rule = next(item for item in report["setup"] if item["kind"] == "rule")
        self.assertEqual(rule["title"], "Answer me in plain English, everywhere")
        self.assertEqual(rule["evidence"], "asked 2 times in 1 tool")
        self.assertEqual(insight._v2_asked([{"source": "codex"}, {"source": "cursor"}]), "asked 2 times in 2 tools")
        self.assertEqual(report["habits"]["rules"]["n"], 1)

    def test_a_rule_in_another_project_does_not_hide_a_global_suggestion(self):
        for day in (1, 2):
            self.session(f"ask-{day}", prompt("Explain the design in plain English."), finish(), day=day)
        other = self.home / ".claude" / "projects" / "other"
        write_session(other, "rule.jsonl", [prompt("Update the notes."),
                                            tool("Write", "w", file_path="CLAUDE.md",
                                                 content="Use plain English in every answer."), finish()], day=3)
        files = sorted(self.project.glob("*.jsonl")) + sorted(other.glob("*.jsonl"))
        report = insight.build_report_data_v2(insight.parse(files, insight.ClaudeCodeAdapter))
        self.assertTrue(any(item["kind"] == "rule" for item in report["setup"]))

    def test_vague_repeats_never_become_rules_but_reworded_exact_ones_do(self):
        for day in (1, 2):
            self.session(f"vague-{day}", prompt(), edit(), prompt("i dont see it"), finish(), day=day)
        self.assertFalse(any(item["kind"] == "rule" for item in self.report()["setup"]))
        self.session("exact-1", prompt(), edit(),
                     prompt("No, never add the author name to the commit message footer."), finish(), day=3)
        self.session("exact-2", prompt(), edit(),
                     prompt("No, don't add my author name in the commit footer."), finish(), day=4)
        rules = [item for item in self.report()["setup"] if item["kind"] == "rule"]
        self.assertEqual([item["count"] for item in rules], [2])

    def test_a_custom_command_repeated_is_reuse_and_relays_are_not_tasks(self):
        for day in (1, 2, 3):
            self.session(f"cmd-{day}", prompt("/standup"), finish(), day=day)
            self.session(f"model-{day}", prompt("/model"), finish(), day=day)
            self.session(f"relay-{day}", prompt("Another Claude session sent a message: <agent-message> "
                                                "Write the summary report for the team."), finish(), day=day)
        data = self.report()
        self.assertEqual((data["habits"]["saved_steps"]["x"], data["habits"]["saved_steps"]["n"]), (2, 2))
        self.assertFalse(any(item["kind"] == "saved_steps" for item in data["setup"]))

    def test_project_note_evidence_is_plain_and_singular(self):
        for day in (1, 2, 3):
            self.session(f"note-{day}", prompt("For this project, only change the files in the demo folder."),
                         finish(), day=day)
        note = next(item for item in self.report()["setup"] if item["kind"] == "project_note")
        self.assertEqual(note["evidence"], "asked 3 times in 1 tool")

    def test_level_uses_the_same_numbers_the_report_shows(self):
        # Coding tasks with a full brief, plus questions with no code. Each habit has one number:
        # the level's "have" and "of" match the habit the report shows.
        for index in range(25):
            self.session(f"code-{index}", prompt(), edit(), shell(), result("test", "2 passed"), finish())
        for index in range(25):
            self.session(f"ask-{index}", prompt("Explain how caching works."), finish())
        report = self.report()
        habit = report["habits"]["say_what_you_need"]
        self.assertGreater(habit["n"], 25)      # the questions count too, not only coding tasks
        gaps = report["level"]["next"]["missing"]
        self.assertTrue(gaps)
        for gap in gaps:
            shown = report["habits"][gap["habit"]]
            self.assertEqual(gap["have"], shown["rate"])
            self.assertEqual(gap["of"], shown["n"])

    def test_not_enough_evidence_and_bench_rounds_down(self):
        self.session("one", prompt(), edit(), finish())
        report = self.report()
        self.assertTrue(report["level"]["at_least"])
        self.assertEqual(report["level"]["value"], 1)
        self.assertTrue(all(bucket is None for bucket in report["bench"]["habits"].values()))
        for index in range(29):
            good = index < 20
            self.session(f"task-{index}", prompt(BRIEF if good else "Add a feature to app.py."), edit(), shell(),
                         result("test", "2 passed"), finish())
        report = self.report()
        self.assertEqual(report["level"]["value"], 2)
        self.assertTrue(report["level"]["at_least"])
        self.assertEqual(report["bench"]["habits"]["say_what_you_need"], 70)
        self.assertEqual(report["bench"]["habits"]["check_last_change"], 90)
        rate = report["habits"]["say_what_you_need"]
        self.assertAlmostEqual(rate["rate"], 0.7)
        self.assertAlmostEqual(rate["lo"], 0.550618, places=5)
        self.assertAlmostEqual(rate["hi"], 0.816293, places=5)

    def test_levels_use_evidence_and_carry_habits(self):
        habits = {key: insight._v2_habit_stats(Counter({True: 20, False: 5}))
                  for key in insight._V2_HABITS}
        level, goals = insight._v2_level(habits)
        self.assertEqual((level["value"], level["next"], goals), (5, None, {}))

        # N=20 and coverage=80% qualify. One extra unknown observation tips it below.
        habits["rules"] = insight._v2_habit_stats(Counter({True: 1, False: 19, None: 5}))
        self.assertTrue(habits["rules"]["enough"])
        self.assertEqual(insight._v2_level(habits)[0]["value"], 5)
        habits["rules"] = insight._v2_habit_stats(Counter({True: 1, False: 19, None: 6}))
        level, goals = insight._v2_level(habits)
        self.assertEqual((level["value"], level["at_least"]), (4, True))
        self.assertEqual(goals, {"check_handoffs": 60})
        self.assertEqual(level["next"]["missing"][0]["habit"], "rules")

    def test_pinned_report_shape_and_safe_html(self):
        self.session("task", prompt(), edit(), shell(), result("test", "2 passed"), finish())
        self.session("es", prompt("Analiza los datos para el equipo."), finish())
        for day in (1, 2):
            self.session(f"rule-{day}", prompt("Always use plain English in every answer."), finish(), day=day)
        for index in range(10):
            self.session(f"run-{index}", prompt(), edit(), finish())
        out = json.loads(json.dumps(self.report()))
        sample = json.loads((ROOT / "tests/fixtures/report_v2_sample.json").read_text())
        self.assertEqual(list(out["habits"]), list(sample["habits"]))

        def check_types(actual, model, path=""):
            if actual is None:
                if path == ".coaching.action":
                    return
                self.assertTrue(path.endswith((".rate", ".lo", ".hi", ".goal", ".goal_level", ".have", ".next"))
                                or path.startswith(".bench.habits.") or path == ".runs", path)
                return
            if model is None:
                self.assertTrue(path.endswith((".goal", ".goal_level")) or path.startswith(".bench.habits."), path)
                self.assertIsInstance(actual, (int, float))
                return
            if isinstance(model, dict):
                self.assertIsInstance(actual, dict)
                if path.endswith(".detail"):
                    self.assertLessEqual(set(model), set(actual), path)
                elif path.endswith(".kinds"):
                    self.assertTrue(all(isinstance(key, str) and type(value) is int for key, value in actual.items()))
                    return
                else:
                    self.assertEqual(set(actual), set(model), path)
                for key, value in model.items():
                    check_types(actual[key], value, path + "." + key)
            elif isinstance(model, list):
                self.assertIsInstance(actual, list, path)
                for entry in actual:
                    check_types(entry, model[0], path + "[]")
            elif type(model) in (int, float) and path.endswith((".rate", ".lo", ".hi", ".coverage", ".need", ".have")):
                self.assertIn(type(actual), (int, float), path)
            else:
                self.assertIs(type(actual), type(model), path)

        check_types(out, sample)
        self.assertEqual(out["schema"], "af.report.v2")
        self.assertEqual(out["bench"]["schema"], "af.bench.v1")
        self.assertEqual(out["scoring_version"], "2.1.0")
        self.assertEqual(set(out["bench"]), {"schema", "scoring_version", "level", "habits"})
        text = "</script>\u2028\u2029á"
        page = insight.render_report_v2({"text": text})
        self.assertIn('"text": "<\\/script>\\u2028\\u2029á"', page)
        # The data must not add a closing tag: the page keeps exactly the template's own.
        self.assertEqual(page.count("</script>"), insight.REPORT_TEMPLATE_V2.count("</script>"))
        self.assertNotIn("/*AIF_DATA*/null", page)

    def test_stdin_cli_with_fixture_home(self):
        self.session("stdin", prompt(), edit(), shell(), result("test", "2 passed"), finish())
        env = dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home))
        env.pop("CLAUDE_PROJECTS_DIR", None)
        engine = (ROOT / "insight.py").read_bytes()
        options = ["--source", "all", "--no-archive", "--no-open"]

        def run(*args):
            return subprocess.run([sys.executable, "-", *options, *args], input=engine,
                                  env=env, capture_output=True, check=True, cwd=self.home)

        data = json.loads(run("--json").stdout)
        self.assertEqual(data["schema"], "af.report.v2")
        self.assertEqual(data["data"]["messages"], 1)
        old_data = json.loads(run("--json-v1").stdout)
        self.assertEqual(old_data["source"], "combined")
        out = self.home / "r.html"
        done = run("-o", str(out))
        summary = done.stdout.decode()
        self.assertIn("No clear next step", summary)
        self.assertNotIn("Level", summary)
        self.assertIn(str(out), summary)
        self.assertIn(insight.render_report_v2(data), out.read_text(encoding="utf-8"))


class TestHistoryOverTime(unittest.TestCase):
    """The dated summaries kept on this computer so a later report can show change."""

    @staticmethod
    def data(date, level, plan_rate, version="2.1.0"):
        return {"generated": date, "scoring_version": version, "level": {"value": level, "at_least": False},
                "habits": {"plan_first": {"enough": True, "x": int(plan_rate * 40), "n": 40, "rate": plan_rate,
                                          "name": "Plan first", "detail": {"quote": "secret prompt text"}},
                           "rules": {"enough": False, "x": 1, "n": 3, "rate": 0.33}}}

    def test_one_summary_per_day_same_version_only_and_numbers_only(self):
        with tempfile.TemporaryDirectory() as td:
            rec = insight._v2_record_history
            self.assertEqual(len(rec(td, "combined", self.data("2026-11-01", 1, 0.2))), 1)
            rec(td, "combined", self.data("2026-11-01", 1, 0.25))       # same day: replaced
            rec(td, "codex", self.data("2026-11-15", 3, 0.9))           # other source: kept apart
            rec(td, "combined", self.data("2026-11-20", 2, 0.4, version="2.0.0"))  # never compared
            hist = rec(td, "combined", self.data("2026-12-01", 2, 0.5))
            self.assertEqual([(h["date"], h["level"]) for h in hist], [("2026-11-01", 1), ("2026-12-01", 2)])
            self.assertEqual(hist[0]["habits"]["plan_first"], {"x": 10, "n": 40, "rate": 0.25})
            self.assertIsNone(hist[0]["habits"]["rules"])                # not enough examples: no number
            raw = (Path(td) / insight._V2_HISTORY_FILE).read_text(encoding="utf-8")
            self.assertEqual(len(json.loads(raw)), 4)                    # the 2.0.0 one stays on disk
            self.assertNotIn("secret", raw)
            self.assertNotIn("Plan first", raw)

    def test_no_archive_or_quiet_writes_nothing(self):
        self.assertEqual(insight._v2_record_history(None, "combined", self.data("2026-12-01", 2, 0.5)), [])
        with tempfile.TemporaryDirectory() as td:
            hist = insight._v2_record_history(td, "combined", self.data("2026-12-01", 2, 0.5), record=False)
            self.assertEqual(len(hist), 1)                               # today's still shown
            self.assertFalse((Path(td) / insight._V2_HISTORY_FILE).exists())
