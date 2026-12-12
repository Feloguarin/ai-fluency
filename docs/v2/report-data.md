# V2 report data contract (`af.report.v2`)

The engine (`insight.py`) builds one JSON object. The V2 report template reads it from
`window.AIF_DATA` and draws every screen from it. The CLI, the `/ai-fluency` skill and the
browser app all use the same engine and the same template, so they always look the same.

`insight.py --json` prints this object. `insight.py` (no flag) writes the HTML report with
this object inlined. A full sample with the prototype's numbers is in
`tests/fixtures/report_v2_sample.json`. Field names below are binding: change them only in
this file, the sample, the engine and the template together.

## Top level

| Field | Type | Meaning |
|---|---|---|
| `schema` | `"af.report.v2"` | |
| `scoring_version` | `"2.1.0"` | Bump when any rule below changes |
| `generated` | `"YYYY-MM-DD"` | Local date the report was made |
| `data` | object | What the report is based on (below) |
| `level` | object | Level 1 to 5, beta (below) |
| `habits` | object | The 8 habits, keyed (below) |
| `runs` | object or `null` | Solo runs, for the "works on its own" screen |
| `uses` | object | What the person uses AI for |
| `comparisons` | array | Final check outcomes by opening request and planning |
| `setup` | array | Set-up items (prescriptions), best first |
| `tools` | array | Per-tool coverage |
| `bench` | object | The exact compare record (`af.bench.v1`) |
| `history` | array, optional | Earlier reports from this computer, for the personal comparison (below). Absent with `--no-archive` |

## `history`

Written by the command-line engine only (not the browser app). After each report it keeps one
summary per day and source in `<archive>/insight_history_v2.json` (default
`~/.claude/insight-archive`). Each summary is numbers only: `date`, `source`, `scoring_version`,
`level`, `at_least`, and `habits` as `{key: {x, n, rate}}`, or `null` for a habit without
enough examples. No prompts, names or paths. The report gets this source's summaries with the
same `scoring_version` as today, oldest first, including today's. Summaries made with another
scoring version stay on disk but are never compared. The file never leaves the computer.
The "Over time" screen compares the last two different days. The optional `recent`
map in history stores the count for the latest five dated, clear observations of
each eligible habit. It omits habits with fewer than five dated cases. Successive
reports can overlap. The browser and reports without history show the current
baseline only.

## `data`

```json
{"messages": 2052, "sessions": 506, "episodes": 812, "projects": 41,
 "tools": ["claude-code", "codex", "cursor", "antigravity", "claude-desktop"],
 "first_day": "2026-09-14", "last_day": "2026-12-10", "active_hours": 214.5}
```

`messages` are real typed messages only (after de-contamination). `episodes` are task
episodes (the unit every habit is counted over).

## `habits`

Eight keys, always present, in this order:

| Key | P | Report name | Loop | 4D |
|---|---|---|---|---|
| `say_what_you_need` | P1 | Say what you need | `execute` | Description |
| `plan_first` | P2 | Plan before big changes | `execute` | Delegation |
| `check_last_change` | P3 | Check after the last change | `execute` | Discernment |
| `exact_fixes` | P4 | Say exactly what to fix | `execute` | Description |
| `rules` | P5 | Turn repeat fixes into rules | `carry` | Diligence |
| `saved_steps` | P6 | Reuse saved steps | `carry` | Delegation |
| `check_handoffs` | P7 | Check work you hand off | `share` | Delegation |
| `check_before_sharing` | P8 | Check before you share it | `share` | Diligence |

Each value:

```json
{"name": "Check after the last change", "loop": "execute", "d4": "Discernment",
 "x": 22, "n": 58, "u": 4,
 "rate": 0.379, "lo": 0.28, "hi": 0.49,
 "coverage": 0.935, "enough": true,
 "goal": 0.55, "goal_level": 3,
 "detail": {}}
```

- `x` of `n` determinate opportunities did the habit; `u` were undecidable (unknown).
- `rate = x / n` (null when `n == 0`). `lo`/`hi` = 90% likely range (Wilson; block
  bootstrap allowed later). `coverage = n / (n + u)`.
- `enough` = `n >= 20 and coverage >= 0.8` (the minimum-evidence rule). When false the
  report shows "not enough yet" with `x of n`.
- `goal` = this habit's threshold for the person's next level (null if the next level has
  no threshold on it), `goal_level` = that level.
- `detail` per habit (all fields optional; the template hides a chart part when missing):
  - `say_what_you_need`: `{"parts": {"goal": 120, "limit": 61, "done": 25}, "briefs": 228}`
    (how many task-start messages had each part).
  - `plan_first`: `{"big": 53, "planned": 37}`.
  - `check_last_change`: `{"passed": 15, "failed": 5, "unknown": 2,
    "kinds": {"tests": 14, "browser": 5, "run": 3}}`.
  - `rules`, `saved_steps`, `check_handoffs`: free counts the engine has, for small print.

Each habit also includes `recent: {x, n}` for up to five dated clear cases.
For final checks, `detail.prompted` counts tasks with a detected request before a
completed final check. A missing cue leaves the reason for the check unknown.
The older `detail.requested` field includes broader wording, even later in a task.

## `comparisons`

Two local comparisons split coding tasks by whether the opening message contained
all three brief elements and whether a large edit had a plan. The opening split
excludes tasks without an eligible human request and uses the opening words alone.
A linked spec can still count toward the existing level. The planning split only
includes large changes. Each split requires log support for both signals.

Each row contains `habit`, `with`, `without`, and `show`. Both groups report `passed`,
`failed`, `unchecked`, `unknown` and the distinct `sessions` with known outcomes.
The denominator is passed plus failed. The report shows both rates when **each**
group contains at least ten known outcomes from at least three sessions. This
display threshold does not test statistical significance. Tasks can differ in
difficulty, tool or kind of check. No comparison data enters the community record.

## `level`

```json
{"value": 2, "name": "Developing", "at_least": false, "beta": true,
 "names": ["Starting", "Developing", "Proficient", "Advanced", "Expert"],
 "next": {"value": 3, "name": "Proficient",
          "missing": [{"habit": "check_last_change", "need": 0.55, "have": 0.379,
                       "more": 10, "of": 58}]},
 "criteria": [
   {"level": 2, "text": "Any two habits at 25% or more"},
   {"level": 3, "text": "Check after the last change 55%+, Say what you need 30%+, Say exactly what to fix 60%+"},
   {"level": 4, "text": "Level 3, plus checks 70%+, Check before you share it 60%+, and rules or saved steps"},
   {"level": 5, "text": "Level 4, plus Check work you hand off 60%+, and both rules and saved steps"}]}
```

Level rules are in `docs/PLAN_v2.md` ("The headline"). The level reads the same `habits`
counts the report shows, so each habit has one number everywhere (since 2.1.0; 2.0.0 used
coding tasks only). Check after the last change only counts coding tasks by definition.
Shares from different scoring versions must never be pooled. A requirement whose habit is not
`enough` counts as "insufficient evidence": the level becomes "at least N" (`at_least: true`).
`more` = how many more of the next `of` opportunities would need the habit to reach `need`.
`next` is null at Level 5.

## `runs`

```json
{"count": 812, "usual": 7, "p90": 78, "longest": 372,
 "unattended": 99, "unattended_checked": 2}
```

Steps = agent actions (tool calls) in one stretch without a human message. `unattended` =
runs started by a schedule, loop or background agent with no typed message; how many of
those ended with a check. `null` when there is too little data (< 10 runs).

## `uses`

```json
{"show": true, "total": 260, "classified": 182,
 "families": [
   {"key": "software", "name": "Software work",
    "uses": [{"key": "feature_building", "name": "Feature building", "short": "Building", "n": 57}]}]}
```

Six families, 15 uses (`docs/PLAN_v2.md`, "What you use AI for"). Sorted by size.
Each conversation gets up to 14 points from whole English or Spanish phrases in the first
message (7 each), up to 10 from later messages (5 each), and 1 from a matching tool or file
type. The highest score wins if it reaches 5.
`show` = `total >= 20 and classified / total >= 0.6`. Unclassified conversations are not
in `families`. Only a clear leader with `show` set gets a headline.
Tool details still show counts for smaller samples.

`uses.by_tool` and `uses.by_model` each partition these conversations. Each group has
`key`, `name`, `total`, `classified`, `show` and a flat `uses` list sorted by count.
Each tool also has a `models` breakdown limited to that tool.
Group headlines require 10 conversations, 60% classified and a unique leader.
`models_recorded` counts conversations by kind (`model`, `mixed`, `other`, `unknown`).
Model names are normalized locally from Claude Code, Cowork, Codex and Cursor events.
Missing metadata stays unknown. No tool, model or use data enters `bench`.

## `setup`

Best first; the first item is the lead card. At most 6.

```json
{"kind": "rule", "title": "Answer me in plain English, everywhere",
 "where": "All projects · all tools", "evidence": "asked 19× in 4 tools",
 "count": 19, "tools": 4, "why": "You asked for simple English 19 times. Save it once and stop asking.",
 "prompt": "Make plain English my default in every project ..."}
```

`kind` is one of `rule`, `automatic_check`, `saved_steps`, `project_note`. `prompt` is the
exact text to paste into the person's own AI. It must change something that lasts (global
instructions, a project note, a hook, a skill), never a one-chat instruction. Snippets of the
person's own messages may appear in `why`; they stay local.

## `tools`

```json
[{"key": "claude-code", "name": "Claude Code", "messages": 1469,
  "habits": ["say_what_you_need", "plan_first", "check_last_change", "exact_fixes",
             "rules", "saved_steps", "check_handoffs", "check_before_sharing"]}]
```

`habits` = which habits this tool's logs can show.

## `bench` (the compare record, `af.bench.v1`)

```json
{"schema": "af.bench.v1", "scoring_version": "2.1.0", "level": 2,
 "habits": {"say_what_you_need": 10, "plan_first": 70, "check_last_change": 30,
            "exact_fixes": 80, "rules": null, "saved_steps": null,
            "check_handoffs": null, "check_before_sharing": 50}}
```

Habit values are the rate rounded **down** to a multiple of 10 (0 to 90; 100% sends 90),
or `null` when the habit is not `enough`. Nothing else is sent. The template shows this
exact object in the consent dialog.
