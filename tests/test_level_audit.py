"""Exercise the whole scoring path with invented Claude Code sessions only."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import insight
from test_v2_engine import BRIEF, edit, finish, prompt, result, shell, tool, write_session


def profile(engine=insight, *, tasks=20, briefs=20, checked=20, corrections=20,
            exact=20, failed=0, missing=0, ship=False, delegate=False, language="en", questions=0, opening="Update the app."):
    with TemporaryDirectory() as folder:
        project = Path(folder) / "demo"
        paths = []

        def session(name, rows, day=1):
            paths.append(write_session(project, name + ".jsonl", rows + [finish()], day))

        for i in range(questions):
            session("ask-" + str(i), [prompt("Explain how caching works.")])
        if ship:
            for day in (1, 2):
                session("preference-" + str(day), [prompt("Always use plain English in every answer.")], day)
            session("save", [prompt("Write the project instructions."),
                             tool("Write", "save", file_path="AGENTS.md",
                                  content="Always use plain English in every response.")], 3)
        for i in range(tasks):
            brief = BRIEF if language == "en" else "Cambia app.py. Solo cambia ese archivo. Ejecuta las pruebas."
            rows = [prompt(brief if i < briefs else opening), edit()]
            if i < corrections:
                fix = ("No, change app.py to use a 30 second timeout." if language == "en" else
                       "No, cambia app.py para usar un tiempo de espera de 30 segundos.")
                rows += [prompt(fix if i < exact else "No, try again."), edit("fix")]
            if ship:
                rows += [tool("Read", "read", file_path="AGENTS.md")]
            if delegate:
                rows += [tool("Agent", "agent", prompt="Edit app.py only. Return the result."),
                         result("agent", "Updated the file.")]
            if i < checked:
                rows += [shell(), result("test", "1 failed" if i < failed else "2 passed", int(i < failed))]
            elif i < checked + missing:
                rows += [shell()]
            if ship:
                rows += [shell("push", "git push")]
            session("task-" + str(i), rows, 4 + i % 20)
        if delegate:
            for i in range(21):
                session("repeat-" + str(i), [prompt("/handoff"), tool("Skill", "skill", skill="handoff"),
                                              shell(), result("test", "2 passed", 0)], 4 + i)
        return engine.build_report_data_v2(engine.parse(paths, engine.ClaudeCodeAdapter))


def sample_tasks():
    return {key: dict(start=request, use="bug_fixing", source="claude-code", code=True, unattended=False)
            for key, request in [("failed", "Fix the CSV export."), ("done", "Fix the mobile login flow."),
                                 ("check_before_sharing", "Fix the search filters before release.")]}


class LevelAudit(unittest.TestCase):
    def test_mixed_work_counts_the_same_briefs_for_level_and_report(self):
        report = profile(questions=60)
        self.assertEqual(report["level"]["value"], 2)
        gap, = report["level"]["next"]["missing"]
        self.assertEqual((gap["habit"], gap["of"], gap["have"]), ("say_what_you_need", 80, 0.25))
        self.assertEqual(gap["have"], report["habits"]["say_what_you_need"]["rate"])

    def test_all_five_levels_from_transcripts(self):
        cases = [
            (1, dict(checked=0, briefs=0, corrections=0)),
            (2, dict(checked=10)),
            (3, dict(checked=11, briefs=6, exact=12)),
            (4, dict(ship=True)),
            (5, dict(ship=True, delegate=True)),
        ]
        for expected, args in cases:
            with self.subTest(level=expected):
                report = profile(**args)
                self.assertEqual(report["level"]["value"], expected)
                self.assertEqual(report["bench"]["level"], expected)

    def test_level_three_boundaries_and_distinct_coaching(self):
        for key, args in [
            ("check_last_change", dict(checked=10)),
            ("say_what_you_need", dict(briefs=5)),
            ("exact_fixes", dict(exact=11)),
        ]:
            with self.subTest(key=key):
                data = profile(**args)
                level = data["level"]
                self.assertEqual((level["value"], level["at_least"]), (2, False))
                self.assertEqual([gap["habit"] for gap in level["next"]["missing"]], [key])
                self.assertEqual(data["practice"][0]["habit"], key)
                self.assertNotIn("practice", data["bench"])
                self.assertIn(data["practice"][0]["title"], insight._terminal_summary_v2(data, "test"))

    def test_sparse_corrections_are_unknown_even_if_all_checks_pass(self):
        for total in (0, 19, 20):
            report = profile(tasks=100, briefs=100, checked=100, corrections=total)
            self.assertEqual(report["level"]["value"], 2 if total < 20 else 3)
            if total < 20:
                self.assertTrue(report["level"]["at_least"])
                self.assertIsNone(report["bench"]["habits"]["exact_fixes"])
                self.assertNotIn("exact_fixes", [x["habit"] for x in report["practice"]])
                self.assertIn("insufficient evidence", insight._terminal_summary_v2(report, "test"))

    def test_low_coverage_does_not_trigger_failure_advice(self):
        at_limit = profile(tasks=25, checked=20, missing=5)
        below = profile(tasks=26, checked=20, missing=6)
        self.assertEqual(at_limit["level"]["value"], 3)
        self.assertEqual(below["level"]["value"], 2)
        self.assertTrue(below["level"]["at_least"])
        self.assertNotIn("check_last_change", [item["habit"] for item in below["practice"]])
        self.assertFalse(any(item["kind"] == "automatic_check" for item in below["setup"]))

    def test_outcomes_change_advice_even_when_habits_match(self):
        good, bad = profile(), profile(failed=20)
        self.assertEqual(good["bench"], bad["bench"])
        self.assertEqual(bad["habits"]["check_last_change"]["detail"]["failed"], 20)
        self.assertIn("20 had a failure", bad["practice"][0]["evidence"])
        self.assertNotEqual(good["practice"], bad["practice"])

    def test_practice_is_independent_of_setup(self):
        data = profile(checked=10, briefs=5, exact=7)
        self.assertTrue(any(s["kind"] == "automatic_check" for s in data["setup"]))
        self.assertEqual([p["habit"] for p in data["practice"]],
                         ["say_what_you_need", "exact_fixes", "check_last_change"])
        for item in data["practice"]:
            self.assertTrue(all(item[field] for field in ("evidence", "prompt", "success")))
            self.assertNotIn("app.py", item["prompt"])
        self.assertIn("5 of 20", data["practice"][0]["evidence"])

    def test_spanish_brief_and_correction_example(self):
        self.assertEqual(profile(language="es")["bench"], profile()["bench"])

    def test_setup_cannot_infer_missing_checks_from_an_unsupported_tool(self):
        hidden = dict(available=set(), code=True, material=True, check_last_change=False, runs=[])
        self.assertEqual(insight._v2_automatic_items([hidden] * 5), [])

    def test_identical_scores_get_different_examples_from_their_own_tasks(self):
        login = profile(briefs=0, opening="Fix the mobile login flow.")
        csv = profile(briefs=0, opening="Fix the CSV export.")
        self.assertEqual(login["bench"], csv["bench"])
        for data, quote, tip in [(login, "mobile login", "valid login"), (csv, "CSV export", "comma")]:
            item = data["practice"][0]
            self.assertIn(quote, item["context"])
            self.assertIn(tip, item["prompt"])
            self.assertIn(tip, insight._terminal_summary_v2(data, "test"))
            self.assertNotIn(quote, item["prompt"])
            self.assertNotIn(quote, json.dumps(data["bench"]))

    def test_private_text_stays_out_of_the_exercise(self):
        data = profile(briefs=0, opening="Fix login in app.py with token SECRET123.")
        self.assertIn("valid login", data["practice"][0]["prompt"])
        for value in ("app.py", "SECRET123"):
            self.assertNotIn(value, json.dumps(data["practice"]))

    def test_check_advice_uses_the_unchecked_task(self):
        with TemporaryDirectory() as tmp:
            paths = [write_session(Path(tmp), str(i)+".jsonl",
                                   [prompt("Fix the login flow."), edit(), finish()] if i < 10 else
                                   [prompt("Fix the CSV export."), edit(), shell(), result("test", "2 passed", 0), finish()],
                                   i+1) for i in range(20)]
            data = insight.build_report_data_v2(insight.parse(paths, insight.ClaudeCodeAdapter))
        check = next(p for p in data["practice"] if p["habit"] == "check_last_change")
        self.assertIn("login flow", check["context"])
        self.assertIn("valid login", check["prompt"])

    def test_sample_matches_practice_rules_and_is_marked_as_demo(self):
        root = Path(__file__).resolve().parents[1]
        sample = json.loads((root / "tests/fixtures/report_v2_sample.json").read_text())
        examples = sample_tasks()
        self.assertEqual(sample["practice"], insight._v2_practice(sample["habits"], sample["level"], examples))
        self.assertEqual((root / "docs/example/index.html").read_text(),
                         insight.render_report_v2(dict(sample, example=True)))
