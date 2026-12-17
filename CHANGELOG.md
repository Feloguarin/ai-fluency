# Changelog

All notable changes to AI Fluency are recorded here.
The format follows [Keep a Changelog](https://keepachangelog.com/), and the
project aims for [Semantic Versioning](https://semver.org/).

## [2.1.0] — 2026-12-17

### Added
- The private report explains why Level 2 was awarded, separates measured gaps from
  missing evidence and shows exercises matched to past tasks with a follow-up to try and a success check.
  Setup changes are optional. The fictional example cannot submit its scores from
  the report. Scoring cutoffs and the Compare record are unchanged.
- **Compare is open.** From your report, you can choose to share your level and 8 habit scores
  (rounded to steps of 10%) after signing in with Google or GitHub. Your name and email are never
  saved. Group totals are published once a month, and groups under 25 people are never shown.
  Until 25 people share in a month, you see how three of your habits compare with Anthropic's
  AI Fluency Index. You can delete what you shared on the "your data" page.
- **Over time.** Each report keeps a small dated summary on your computer (level plus a
  count and rate per habit, numbers only) in `insight_history_v2.json` in your archive
  folder. Once you have reports from two different days, a new screen shows how each habit
  changed. Nothing is sent; `--no-archive` turns it off.
- Benchmark extractor `--as-of`: events after that time are ignored and Git is read at the
  last commit before it, so the same logs and as-of time always give the same result. The
  output records `rules_version` and `as_of`.

### Changed
- **One number per habit (scoring version 2.1.0).** The level now reads the same habit
  numbers the report shows. Before, the level counted coding tasks only while each habit's
  screen counted all tasks, so the same habit could show two different numbers. Check after
  the last change still counts coding tasks only.

### Fixed
- Rates under 1 in 10 now read "1 in 20" (or similar) instead of rounding up to "1 in 10",
  and the bubble chart lights part of a bubble instead of a whole one.
- Benchmark extractor: a stale passing check no longer counts as the final result, and a
  person's message no longer counts as a check (pasted results are kept separately).

## [2.0.0] — 2026-12-11

V2: a level, 8 habits, and the one change that helps most.

### Added
- **Level 1 to 5 (beta)** replaces the 0 to 100 score. It is read off written rules, and
  the report says exactly what is missing for the next level. A level with too few examples
  reads "at least N".
- **8 habits in 3 groups** (while you work, habits that carry over, handing off and
  sharing), counted over whole tasks with "x of n" and a likely range. A habit needs 20
  examples before it counts.
- **Real checks only.** Tests, builds, running the app and browser checks count, with
  passed and failed kept apart where the logs say. Re-reading code no longer counts.
- **"Do this next"**: ready-to-paste text that makes the person's own AI save a rule, an
  automatic check, saved steps or a project note for good.
- **What you use AI for**: 15 use cases in 6 groups, found from English and Spanish messages.
- **New report design**: one plain sentence and one picture per screen, a share card, and a
  consent screen that shows the exact compare record. The report makes no network calls.
- **One-line run**: `curl ... | python3 - --source all` finds every tool's logs by itself.
- New website with three ways to get the report, an example report, and a compare page.

### Changed
- The engine, the `/ai-fluency` skill and the browser app all make the same V2 report from
  one template (`report/`), built into `insight.py` by `tools/build_engine.py`.
- `--json` prints the V2 report data (`af.report.v2`, see `docs/v2/report-data.md`).
  The V1 numbers are still available with `--json-v1`.

## [1.1.0] — 2026-07-11

The multi-source release: one score across every AI coding tool on your machine.
(Also the first release under the product's new name — Claude Insight is now AI Fluency.)

### Added
- **Multi-source analysis.** Source adapters for Cowork (Claude desktop agent mode),
  OpenAI Codex (CLI + the ChatGPT desktop app, which is the Codex app since
  2026-07-09), and Cursor (WAL-safe SQLite), alongside Claude Code. New `--source`
  flag (`auto` / `all` / per source).
- **One combined report.** `--source all` (what `/ai-fluency` now runs) blends every
  tool into one score and one profile — each dimension scored only from the sources
  that can observe it — with per-tool sub-scores in a "where this comes from" panel.
- **Capability-aware honesty.** Unobservable dimensions render "not measurable",
  weights renormalize, and the action plan never coaches an unmeasured dimension.
- **Practical growth cards.** Before/after now ships with the source tool tag,
  "why it works" bullets, and an expected-gain line; the before-prompt is verified
  verbatim against the evidence.
- Continuous integration: the test suite runs on every push to `main` and every
  pull request, across Python 3.8 / 3.10 / 3.12. Nothing merges red.
- `LICENSE` file (MIT) — the README already declared MIT; this makes it real.
- This changelog.

### Changed
- **Renamed: Claude Insight is now AI Fluency.** New name across the README, landing
  page, report, CLI help, and installer; the repo moved to `Feloguarin/ai-fluency`
  (old git and install URLs redirect). Data paths (`~/.claude/insight/`,
  `~/.claude/insight-archive`), the `CLAUDE_INSIGHT_ARCHIVE` env var, and the
  evidence schema id are intentionally unchanged, so existing installs and archives
  keep working.
- The installer now downloads the **latest tagged release** instead of bleeding-edge
  `main`, so a work-in-progress commit on `main` can never break a fresh install.
  It falls back to `main` only if no release exists.

## [1.0.0] — 2026-06-19

First tagged release — the known-good baseline existing users can pin to.

### Added
- Single-file, pure-stdlib engine (`insight.py`): discover → de-contaminate →
  score → report.
- `/ai-fluency` skill and the Sonnet 4.6 → Opus 4.8 workflow.
- 0–100 fluency score, builder archetype, 4-competency skill map, five measured
  dimensions, and personalized growth levers.
- Built-in private archive so analysis can see beyond Claude Code's 30-day window.
- 38 passing tests.

[Unreleased]: https://github.com/Feloguarin/ai-fluency/compare/v2.0.0...HEAD
[2.0.0]: https://github.com/Feloguarin/ai-fluency/compare/v1.1.0...v2.0.0
[1.1.0]: https://github.com/Feloguarin/ai-fluency/compare/v1.0.0...v1.1.0
[1.0.0]: https://github.com/Feloguarin/ai-fluency/releases/tag/v1.0.0
