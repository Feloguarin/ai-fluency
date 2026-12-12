"""Use cases split by tool and by model (made-up text only)."""
import json
from pathlib import Path
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

import insight


RESEARCH = "Research the market and compare competitors for a meal kit startup."
BUGFIX = "Fix the bug where the login button crashes the page."


def prompt(text, **extra):
    return {"type": "user", "message": {"content": text}, **extra}


def reply(model=None, **extra):
    message = {"role": "assistant", "content": "Done.", "stop_reason": "end_turn"}
    if model:
        message["model"] = model
    return {"type": "assistant", "message": message, **extra}


def write_rows(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    start = datetime(2026, 12, 1, tzinfo=timezone.utc)
    with path.open("w", encoding="utf-8") as fh:
        for index, row in enumerate(rows):
            row = dict(row)
            row.setdefault("timestamp", (start + timedelta(seconds=index)).isoformat())
            fh.write(json.dumps(row) + "\n")
    return path


class ModelLabelTest(unittest.TestCase):
    def test_known_names_keep_family_and_version_only(self):
        cases = {
            "claude-opus-5-5": ("claude-opus-5.5", "Claude Opus 5.5"),
            "claude-opus-4-1-20250805": ("claude-opus-4.1", "Claude Opus 4.1"),
            "claude-3-5-sonnet-20241022": ("claude-sonnet-3.5", "Claude Sonnet 3.5"),
            "us.anthropic.claude-sonnet-4-5-20250929-v1:0": ("claude-sonnet-4.5", "Claude Sonnet 4.5"),
            "claude-opus-4-8[1m]": ("claude-opus-4.8", "Claude Opus 4.8"),
            "gpt-5.5": ("gpt-5.5", "GPT-5.5"),
            "gpt-5.1-codex-max": ("gpt-5.1-codex", "GPT-5.1 Codex"),
            "o3-mini-2025-01-31": ("o3-mini", "o3 mini"),
            "gemini-2.5-flash-lite": ("gemini-2.5-flash-lite", "Gemini 2.5 Flash Lite"),
            "z-ai/glm-5.2": ("glm-5.2", "GLM 5.2"),
            "grok-4-0709": ("grok-4", "Grok 4"),
            "composer-2.5-fast": ("cursor-composer-2.5", "Cursor Composer 2.5"),
        }
        for raw, expected in cases.items():
            self.assertEqual(insight._v2_model_label(raw), expected, raw)

    def test_names_that_do_not_say_which_model_are_unknown(self):
        for raw in (None, "", "default", "auto", "<synthetic>", 42):
            self.assertIsNone(insight._v2_model_label(raw), raw)

    def test_custom_names_are_never_kept(self):
        for raw in ("ft:gpt-4o:acme-corp:support:abc123",
                    "arn:aws:bedrock:us-east-1:123456789012:custom-model/acme",
                    "acme-internal-llm"):
            self.assertEqual(insight._v2_model_label(raw), ("other", "Other model"), raw)

    def test_one_model_mixed_or_unknown(self):
        self.assertEqual(insight._v2_model_of({}), ("unknown", "Model not recorded", "unknown"))
        self.assertEqual(insight._v2_model_of(None), ("unknown", "Model not recorded", "unknown"))
        self.assertEqual(insight._v2_model_of({"gpt-5.5": "GPT-5.5"}), ("gpt-5.5", "GPT-5.5", "model"))
        self.assertEqual(insight._v2_model_of({"other": "Other model"}), ("other", "Other model", "other"))
        self.assertEqual(insight._v2_model_of({"gpt-5.5": "GPT-5.5", "o3": "o3"})[2], "mixed")


class BreakdownTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.project = self.root / "claude" / "demo"

    def session(self, name, *rows):
        return write_rows(self.project / f"{name}.jsonl", rows)

    def corpus(self):
        return insight.parse(sorted(self.project.glob("*.jsonl")), insight.ClaudeCodeAdapter)

    def build(self):
        # 12 research chats on Opus, 3 bug fixes on Sonnet, 2 that switch model, 2 with no model,
        # 1 on a custom model, and 1 with no message from the person.
        for n in range(12):
            self.session(f"r{n}", prompt(RESEARCH), reply("claude-opus-5-5"))
        for n in range(3):
            self.session(f"b{n}", prompt(BUGFIX), reply("claude-sonnet-5-5"))
        for n in range(2):
            self.session(f"m{n}", prompt(BUGFIX), reply("claude-opus-5-5"), prompt("Now the signup page."),
                         reply("claude-haiku-5-5"))
        for n in range(2):
            self.session(f"u{n}", prompt(RESEARCH), reply())
        self.session("custom", prompt(RESEARCH), reply("acme-internal-llm"))
        self.session("relay", prompt("<task-notification>done</task-notification>"), reply("claude-opus-5-5"))
        return insight.build_report_data_v2(self.corpus())

    def test_groups_add_up_to_the_overall_count(self):
        uses = self.build()["uses"]
        self.assertEqual(sum(group["total"] for group in uses["by_tool"]), uses["total"])
        self.assertEqual(sum(group["total"] for group in uses["by_model"]), uses["total"])
        self.assertEqual(sum(group["classified"] for group in uses["by_model"]), uses["classified"])
        self.assertEqual(sum(uses["models_recorded"].values()), uses["total"])

    def test_by_model_attribution(self):
        uses = self.build()["uses"]
        rows = {group["key"]: group for group in uses["by_model"]}
        self.assertEqual([group["key"] for group in uses["by_model"]],
                         ["claude-opus-5.5", "claude-sonnet-5.5", "other", "mixed", "unknown"])
        opus = rows["claude-opus-5.5"]
        self.assertEqual((opus["name"], opus["kind"], opus["total"]), ("Claude Opus 5.5", "model", 12))
        self.assertTrue(opus["show"])
        self.assertEqual(opus["uses"][0]["key"], "market_research")
        self.assertEqual(opus["uses"][0]["family"], "research")
        self.assertEqual(rows["claude-sonnet-5.5"]["uses"][0]["key"], "bug_fixing")
        self.assertFalse(rows["claude-sonnet-5.5"]["show"])   # 3 conversations is too few to show
        self.assertEqual((rows["mixed"]["total"], rows["unknown"]["total"], rows["other"]["total"]), (2, 2, 1))
        self.assertEqual(uses["models_recorded"], {"model": 15, "other": 1, "mixed": 2, "unknown": 2})

    def test_by_tool_names_the_source(self):
        uses = self.build()["uses"]
        self.assertEqual([(group["key"], group["name"], group["total"]) for group in uses["by_tool"]],
                         [("claude-code", "Claude Code", 20)])
        self.assertNotIn("kind", uses["by_tool"][0])

    def test_no_raw_ids_text_or_paths_and_compare_payload_unchanged(self):
        data = self.build()
        dump = json.dumps(data["uses"])
        for secret in ("acme", "meal kit", "login", "claude-opus-5-5", str(self.root)):
            self.assertNotIn(secret, dump)
        self.assertEqual(set(data["bench"]), {"schema", "scoring_version", "level", "habits"})
        self.assertNotIn("acme", json.dumps(data))

    def test_subagent_and_synthetic_replies_do_not_count(self):
        self.session("side", prompt(BUGFIX), reply("claude-opus-5-5"),
                     reply("claude-haiku-5-5", isSidechain=True), reply("<synthetic>"))
        corpus = self.corpus()
        self.assertEqual(corpus.session_models["side"], {"claude-opus-5.5": "Claude Opus 5.5"})

    def test_merged_sources_keep_their_tool_and_model(self):
        self.session("same-id", prompt(RESEARCH), reply("claude-opus-5-5"))
        codex = write_rows(self.root / "codex" / "rollout-1.jsonl", [
            {"type": "session_meta", "payload": {"id": "same-id", "cwd": "/tmp/demo"}},
            {"type": "turn_context", "payload": {"model": "gpt-5.5"}},
            {"type": "response_item", "payload": {"type": "message", "role": "user",
                                                  "content": [{"type": "input_text", "text": BUGFIX}]}},
        ])
        merged = insight.merge_corpora([("claude-code", self.corpus()),
                                        ("codex", insight.parse([codex], insight.CodexAdapter))])
        self.assertEqual(merged.session_models, {"same-id": {"claude-opus-5.5": "Claude Opus 5.5"},
                                                 "codex:same-id": {"gpt-5.5": "GPT-5.5"}})
        uses = insight.build_report_data_v2(merged)["uses"]
        self.assertEqual({g["key"]: [m["key"] for m in g["models"]] for g in uses["by_tool"]},
                         {"claude-code": ["claude-opus-5.5"], "codex": ["gpt-5.5"]})
        self.assertEqual({group["key"]: group["total"] for group in uses["by_tool"]}, {"claude-code": 1, "codex": 1})
        self.assertEqual({group["key"]: group["uses"][0]["key"] for group in uses["by_model"]},
                         {"claude-opus-5.5": "market_research", "gpt-5.5": "bug_fixing"})


class AdapterModelTest(unittest.TestCase):
    def models(self, events):
        return [event["name"] for event in events if event.get("role") == "model"]

    def test_cursor_reads_the_model_on_each_message(self):
        events = list(insight.CursorAdapter._bubble_events(
            {"type": 1, "text": BUGFIX, "modelInfo": {"modelName": "gpt-5.5"}}))
        self.assertEqual(self.models(events), ["gpt-5.5"])
        self.assertEqual(self.models(insight.CursorAdapter._bubble_events({"type": 1, "text": BUGFIX})), [])

    def test_cowork_skips_nested_subagent_models(self):
        with tempfile.TemporaryDirectory() as td:
            path = write_rows(Path(td) / "audit.jsonl", [
                {"type": "user", "message": {"role": "user", "content": BUGFIX}},
                {"type": "assistant", "parent_tool_use_id": "t1",
                 "message": {"role": "assistant", "model": "claude-haiku-5-5", "content": []}},
                {"type": "assistant", "message": {"role": "assistant", "model": "claude-opus-4-8", "content": []}},
            ])
            self.assertEqual(self.models(insight.ClaudeDesktopAdapter.iter_events(str(path))),
                             ["claude-opus-4-8"])


if __name__ == "__main__":
    unittest.main()
