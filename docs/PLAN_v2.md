# AI Fluency v2: framework and next-PR plan

_Status: proposal, 2026-12-10. Debated by Claude (Opus 5.5), GPT (GPT-6.2 Sol, two rounds) and Gemini (Gemini 4 Neon via Antigravity, round 1 only; quota ran out before round 2)._

## The decision in one paragraph

Measure **8 practices** that top builders agree on, grouped into **3 loops** (Execute, Compound, Scale & Ship), shown through Anthropic's **4D** lens. Every number is a rate over task episodes with its evidence count, coverage and a 90% interval. The headline is a **criteria-based Level 1 to 5 (beta)** that says exactly what is missing for the next level, not a weighted blend. The report's action center turns patterns in the user's own logs into **rules, guardrails and skills** that the user's own AI drafts locally. Comparing with others is one click, sends one small allow-listed record, and the server keeps **counts, not rows**. Ship it as a stack of four PRs, starting with the one thing everyone agreed matters most: **verified final state**.

## Why change v1

v1 scores five dimensions (Briefing, Verification, Context, Iteration, Toolcraft) into a 0 to 100 blend. The debate found:

1. **Verification over-credits.** Re-reading an edited file counts as a check (`insight.py:2362`), and no adapter reads exit codes, so a failing test counts the same as a passing one.
2. **Briefing scores every prompt**, so normal "yes, go" turns drag it down. Only task-starting briefs should count.
3. **Nothing measures what 2026's best builders say matters most:** encoding lessons into rules and checks, reusing procedures, and scaling only with verification.
4. **A blended 0 to 100 hides failure modes** and shifts when a tool exposes more or fewer events.
5. **Bugs found on real logs:** Codex `# AGENTS.md instructions` blocks are counted as typed prompts (`insight.py`); Codex `<turn_aborted>` is dropped instead of becoming an interrupt; Antigravity `browser_subagent` is collapsed into a generic subagent instead of a browser check.
6. **The compare worker in draft PR #25 is not safe to launch.** It stores every submission forever as `rec:<uuid>`, updates one `stats` KV key with an unguarded read-modify-write, and serves public sorted score arrays that leak individual values by differencing.

## Where the practices come from

| Source | What they say that we measure |
|---|---|
| Anthropic 4D (Dakan, Feller) and AI Fluency Index (Feb 2026) | Clarify the goal, consult on approach, question reasoning, check facts: the behaviors visible in a log |
| Anthropic, "Persistent returns to expertise" (Jun 2026) | Experts frame precisely, ask for verification, run ~12 actions per prompt vs ~5; verified success 28 to 33% vs 15% |
| Anthropic, "Measuring agent autonomy" (Feb 2026) | Experts auto-approve AND interrupt more; do not penalize auto-approve |
| Boris Cherny | Parallel sessions, plan mode first, CLAUDE.md as team memory, "give Claude a way to verify its work", anything done daily becomes a command |
| Andrej Karpathy | Context engineering, small chunks on a leash, success criteria instead of steps, verifiability decides what to automate |
| Lauren Tan (@poteto) | Trust before parallel; make the mistake impossible to write (lint, type, test); keep the prose layer thin |
| Simon Willison | Tests first, design the agentic loop, YOLO only in a sandbox, spec yourself |
| Hashimoto, Huntley, Yegge, Ronacher, Steinberger | Engineer the harness, backpressure, specs, land the plane, automation minimalism, just talk to it |
| Claude Code, Codex, Antigravity official guidance | "Correct it twice, put it in CLAUDE.md"; "repeat a prompt, make it a skill"; "IMPORTANT means it should be a hook"; `/learn` |

Where practitioners disagree (how many agents, plan mode as a feature, reading every line, long vs fresh sessions), the framework scores the **behavior**, never the feature or the volume.

## The framework

### Three loops, eight practices

| Loop (report name) | Practice | Report name | 4D | Operational definition (spec) |
|---|---|---|---|---|
| Execute (While you work) | **P1 Frame the task** | Say what you need | Description | In the initiating brief (and any linked spec read before work), record deliverable, context or constraint, and an observable done-check. Task-start prompts only. |
| Execute (While you work) | **P2 Plan consequential work** | Plan before big changes | Delegation | For tasks that look consequential before action (3+ files or 6+ edits), a linked approach (plan tool, spec or plan file, or a discuss-first turn) before the first material change. |
| Execute (While you work) | **P3 Verify the final state** | Check after the last change | Discernment | A relevant completed check after the last material change and before completion or release; report requested, attempted, passed, failed, unknown separately. |
| Execute (While you work) | **P4 Steer precisely** | Say exactly what to fix | Description | After a mismatch, a correction that names the target and the desired change, or a deliberate reset (`/clear`, `/rewind`, fresh session) instead of a third failed correction. |
| Compound (Habits that carry over) | **P5 Prevent recurrence** | Turn repeat fixes into rules | Diligence | A recurring correction linked to a scoped rule or check that holds on later matching tasks; recurrence measured only over later opportunities. |
| Compound (Habits that carry over) | **P6 Reuse procedures** | Reuse saved steps | Delegation | A recurring task (same trigger and deliverable) later run through a matching skill, command, script or workflow. |
| Scale & Ship (Handing off and sharing) | **P7 Verify delegated work** | Check work you hand off | Delegation | A delegation (subagent, background, parallel or long autonomous run) with scope and stop condition, a joined result, final-state verification and failures resolved. Concurrency, duration and approval mode carry no weight on their own. |
| Scale & Ship (Handing off and sharing) | **P8 Review and control release** | Check before you share it | Diligence | At a push, publish or deploy: verification of the released revision, and for consequential changes a second review and its disposition. |

**Plain language rule.** The report, landing page and consent dialog use only the report names and everyday words: "check" (not verify), "likely range" (not 90% interval), "hand work to AI" (not delegate), "saved steps" (not skill), "automatic check" (not guardrail or hook), "what the logs could tell us" (not coverage). The P-codes and technical names stay in code and this spec.

"Keep context clean" was dropped as a scored practice (its measurable parts live in P4, P5 and P7) and stays as a local diagnostic. Sandbox use, dead automation and rule-file size are local advisories, never scored: logs can't see them reliably, and the browser app can't see the repo.

### Scoring rules

- **Unit:** task episodes (reuse `benchmark_extract.py`), not prompts or sessions. Ambiguous boundaries and truncated tails are `unknown`.
- **Every practice is `x / n`** with coverage `n / (n + u)` and a 90% interval (project-week block bootstrap when there are enough blocks, otherwise Wilson). No shrink toward 50.
- **Attribution:** five provenance classes are recorded (human-explicit, human-harnessed, inherited harness, agent default, unknown). The private report shows the observed workflow rate and the human-attributable rate separately.
- **Stratify** by work type (code / knowledge / explore) and pre-action scope. Code-only practices never penalize knowledge work.
- **Minimum evidence:** a practice needs 20 determinate episodes and 80% coverage to count toward a level or a comparison.

### The headline: Level 1 to 5 (beta, criteria-based)

| Level | Requirements (same habit numbers the report shows) |
|---|---|
| 1 Starting | Default |
| 2 Developing | Any two practices at 25% or more |
| 3 Proficient | P3 at least 55%, P1 at least 30%, P4 at least 60% |
| 4 Advanced | Level 3, plus P3 at least 70%, P8 at least 60%, and P5 or P6 evidenced |
| 5 Expert | Level 4, plus P7 at least 60%, and both P5 and P6 evidenced |

A requirement that lacks evidence shows "insufficient evidence", and the level reads "at least N". Thresholds are unvalidated starting points; recalibrate on labeled fixtures and the first released benchmark. **GPT's dissent, recorded:** ship only the P3 score as a headline and defer levels until they are validated across adapters. We keep the level because the owner wants a score, but mark it beta and publish the criteria on the page.

### Prescriptions (the action center)

The deterministic engine finds candidates and evidence ids. The user's own AI reads only those local snippets, names the pattern, checks existing config and drafts the smallest change. Nothing is auto-installed.

| Kind | Trigger (pilot thresholds) | False-positive controls | Output |
|---|---|---|---|
| **Rule** (CLAUDE.md, AGENTS.md, GEMINI.md, .cursor/rules from one canonical source) | Same correction or stated preference in 2+ sessions on 2+ days; boosted when it spans 2+ tools ("memory drift") | 3+ content tokens; suppress if a rule file changed after the last occurrence and it hasn't recurred; suppress opposing variants | 1 to 2 line imperative rule with scope |
| **Guardrail** (hook, lint, type, test, pre-commit) | A rule that recurs after being written down, or a mechanically checkable target (formatting, punctuation, imports), or 3+ coding tasks ending unverified | No guardrails for taste ("more concise"); top 3 only | Exact hook or lint config plus a test case reproducing the past violation |
| **Skill** (SKILL.md, slash command, workflow) | A recurring procedure: same trigger and deliverable in 3+ tasks on 2+ days, with ordered action classes or a repeated multistep brief | A repeated preference is a rule, not a skill; exclude families already backed by a procedure | SKILL.md following the authoring rules (name 64 chars max, third-person "what and when" description, under 500 lines) plus one eval prompt from history |

### Benchmark data contract (PR 4)

One consented POST. Before sending, the person sees plain terms (what is shared, what never is, that it is saved with their account and can be deleted, and that only group totals are published), not the raw record. The record looks like this:

```json
{
  "schema": "af.bench.v1",
  "scoring_version": "2.0.0",
  "work_type": "coding",
  "level": 2,
  "habits": {
    "say_what_you_need": "10-20", "plan_first": "70-80",
    "check_last_change": "30-40", "exact_fixes": "80-90",
    "check_before_sharing": "50-60",
    "check_handoffs": null, "rules": null, "saved_steps": null
  },
  "suggestions": ["rule", "saved_steps", "automatic_check"],
  "uses": {"software": "30-40", "research": "10-20", "ideas_design": "10-20",
           "learning": "10-20", "operations": "0-10", "customers": "0-10"}
}
```

- **habits** are 10-point buckets; `null` when a habit has fewer than 20 examples. The server never stores the record as a row: it adds 1 to each habit's bucket counter, to the level counter, and to level x habit-bucket counters (so the compare report can show "people one level up"), then discards the record. Every published cell needs 25+ people; edge buckets merge until they do.
- **Story counters** (for the compare story, still counts only): the server works out a **working type** from the rounded habits (6 fixed rules, beta) and adds 1 to type x level x habit-bucket counters, so it can show "your twins" (same type, same level) and "your twins one level up". It also keeps coarse habit-pair counters (5 x 5 bands, e.g. plan x check) for the "surprising pattern" screen, and level x suggestion-type counters for the "top tip" podium. No new field is sent: all of this comes from the buckets already in the record.
- **uses** are the share of the user's conversations in each of 6 use-case families (below), rounded to 10s; only sent when the report shows the use-case screen. The server adds 1 to the counter of the user's top family (ties skipped) for the "what people use AI for" slide. Same 25-person floor.
- **work_type** is one enum (coding / knowledge / explore); tool family is not sent. **suggestions** come from a fixed small taxonomy (rule, automatic_check, saved_steps, project_note), at most 3, no counts, no security categories.
- **Today (branch `v2/fixes`):** the browser app sends the smaller interim record `ai-fluency-share/2` (`schema`, overall `score`, five v1 `dimensions`), and the worker is already the counts-only Durable Object described below. PR 4 switches the record to `af.bench.v1`.
- **Never sent:** prompt text, LLM-written names, paths, repo or org names, file names, commands, timestamps, ids, model names, volume.
- **Server (changed 2026-12-11, owner decision):** contributions are kept so the open database can grow. Sign-in with Google or GitHub; only the provider and a salted hash of the provider user id are stored, never email or name. Cloudflare D1 holds `accounts` (random contributor id, provider, hashed id) and `contributions` (contributor id, month, scoring_version, level, rounded habits; later work types, tool families, skill needs). One contribution per person per month; a resubmit that month replaces it. People can download or delete their data. Only monthly group totals (25+ people) are published; single rows are never public, and researcher access to rows would need a separate agreement. Replaces the earlier counts-only Durable Object design.
- **Releases:** fixed weekly snapshots; a cohort needs 50 submissions and a cell 25, with complementary suppression. The browser computes the user's rank band locally against the latest release.
- **Terms:** MIT for code; released aggregates under CC BY 4.0; a plain-language privacy notice and terms page, reviewed by a lawyer before launch. Public copy says "people who chose to share"; the spec counts opt-in submissions.

## The report (information design)

**Principle:** the report is a short lesson from a kind teacher. Each screen has one plain sentence (the finding), one big simple chart, and at most one line of advice. Small print carries the count and likely range so every claim stays checkable. No jargon.

**My report** (`report.html`), one screen each, and no chart type used twice in a row. Numbers in this section are example values from the prototype:

| # | Sentence | Chart |
|---|---|---|
| 0 | "You're at Level 2 of 5." | Raised (3D) staircase of 5 levels, you on step 2, step 3 dashed as next; a "Share my report" button |
| U | "Most of all, you use AI to build things." | Treemap: one box per use case, grouped and coloured by family, box size = conversations; unclear conversations left out and counted in the small print |
| 1 | "You tell the AI exactly what to fix." | Ring at 81% (39 of 48), coral tick at the Level 3 mark |
| 2 | "You plan before big changes." | Fork: 53 big changes split into a wide "planned first" road (37) and a thin "jumped in" road (16) |
| 3 | "Check the work after the AI's last change." | 58 squares: 22 filled, 10 dashed coral = Level 3 goal; below it, "what counts as a check" (ran the tests, opened the page or app, ran it and read the output; re-reading the code does not count) |
| 4 | "Give the AI the whole job in your first message." | Two example messages (made up, labelled): a typical one with 1 of 3 parts and a Level 3 one with all 3 parts highlighted: the goal, a limit, done when |
| 5 | "You let your AI work on its own for a long time." | A winding road as long as the longest solo run (372 steps), marked at the usual run (7) and the 1-in-10 run (78); the sentence links it to the 2 of 99 unattended runs that ended with a test |
| 6 | "One change makes the biggest difference." | Action card with where it's saved, the evidence and the text to copy; then 5 collapsed set-up items |
| 7 | "All 8 habits at a glance." | Habit flower: one petal per habit, petal area = rate, coral arcs = Level 3 goals, dashed petals = not enough yet |
| 8 | "See where you stand among other people." | Crowd with you in lime; consent dialog opens the compare report; "Share my report" again |

**Set-up items change the system, not one chat.** Each copy-ready prompt asks the user's AI to change something that lasts: global instructions for every tool (CLAUDE.md, AGENTS.md, rules files), a project note, a hook, or a reusable skill. Each shows where it's saved and the evidence (how often the user asked by hand). Current set: plain English everywhere (asked 19 times in 4 tools), no em dashes (3 times in 2 tools), checks for unattended runs (2 of 99 checked), a `/handoff` skill (4 times), a project note every tool reads (4 times in 3 tools).

**What you use AI for (use cases).** Modeled on the Databricks *State of AI Agents 2026* report (top 15 use cases in 5 families, from 20,000+ organizations), adapted to people: 15 specific use cases in 6 families (designed with GPT, spec in the session notes):
- Research & analysis: market research, trend forecasting, data analysis (Databricks: Market Intelligence & Strategic Analytics)
- Software work: feature building, bug fixing, code review
- Ideas & design: ideation & brainstorming, interface design
- Customer work: customer support replies, marketing copy, customer feedback review (Databricks: Customer Experience & Engagement)
- Operations & checks: process automation, policy checks (Databricks: Business Operations & Automation; Risk & Compliance)
- Learning & notes: learning & explanation, meeting summaries

Detection is local and explainable: whole phrases in English and Spanish in the first message (7 points each, cap 14) and later messages (5 each, cap 10), plus 1 point when a tool or file type agrees (web search for research, CSV for analysis, previews for design, cron or hooks for automation). The highest score at 5 or more wins; anything else is "no clear use". The screen shows only after 20 conversations with 60% or more classified.

**Share.** A "Share my report" button (hero and last screen) and "Share my card" on the compare card open one dialog: a card preview with a gentle 3D tilt, three proud headlines to pick from (for example "How I tell my AI exactly what to fix, 81% of the time"), an editable post with the top numbers and the link to make your own report (https://feloguarin.github.io/ai-fluency/), and Share, Post on X, LinkedIn (copies the post first) and Copy. Only what's in the post is shared, and only if the user posts it. Level is not used as a brag in the report share.

**Look (from the GPT design pass).** shadcn-style controls: one solid button per area, outline companions, visible focus rings, dialogs that become bottom sheets on phones. Depth only where it means something: the level staircase and the tips podium are raised blocks, and the share card tilts. Everything else stays flat.

Strengths come before gaps. Charts animate in as each screen scrolls into view (off for reduced motion). A thin progress bar shows how far you are. The GitHub star card appears once, after screen 6.

**Compare report** (`compare.html`), a separate story opened only after consent. Inspired by year-in-review stories: full-screen slides, each with its own colour and its own kind of picture, story bars at the top. Always tagged with the release week, number of people, and "made-up data" until a real release:

| # | Sentence | Chart |
|---|---|---|
| 0 | "1,240 people shared how they work with AI this week." | Big count-up number and a crowd of dots with you in the middle |
| 1 | "You're at Level 2, like 42 in 100 people." | 100 people icons stacked by level, your column lime |
| 2 | "You're a Director." | Six working types as shape glyphs with how common each is; yours highlighted |
| 2b | "You use AI to build. So do 38 in 100 people." | Bubble pack: share of people whose #1 use is each family; yours in lime |
| 3 | "Your fixes are clearer than 85 in 100 people's." | Bell curve, area behind you shaded, a flag at your spot; likely 78 to 91 |
| 4 | "212 people work just like you." | Constellation: your twins (same type, same level) linked to you, everyone else around them; 1 dot = 10 people |
| 5 | "Most planners also check. You don't yet." | Plan x check grid of people counts; dashed box around "plan a lot, check often"; your square marked; cells under 25 blank |
| 6 | "Your twins at Level 3 do one thing differently." | Slope chart, twins at Level 2 vs Level 3: only "check at the end" rises sharply; you marked |
| 7 | "Your #1 tip is the #1 tip at Level 2." | Raised (3D) podium of the most common tips at your level |
| 8 | "You and your AI, on one card." | A summary card: level, type, superpower, twins, next step; "Share my card" opens the share dialog |
| 9 | "This is all you shared." | Shared / never-shared chips; no take-back button, because nothing per person is kept |

Rigor rules for the story: every number is a count from released counters with the 25-person floor; patterns say "going together doesn't prove one causes the other"; "twins one level up" compares groups at one point in time and never claims anyone moved.

Palette: deep green `#00463c`, lime `#d4f57a` = you on dark (`#00463c` on white), gray = other people, coral = goals and "Level 3" (`#ff8a70` dark, `#d9482b` light), always labelled. Inter Tight 800 for sentences, Inter for text.

Dropped along the way: the flower chart, volume as a headline, dense dashboards with many charts per screen, and any crowd picture not marked as made-up.

## Next PR stack

| # | PR | Scope | Ships to users? |
|---|---|---|---|
| 1 | **Verified final state** (base: `main`) | Episode layer from `benchmark_extract.py`; result-aware checks (exit codes for Claude Code and Codex); delete read-after-edit credit; fix Codex AGENTS.md leak and `<turn_aborted>`; map Antigravity browser and plan events; P3 with coverage and outcome counts in the existing report; fixtures for missing results, failing and empty suites, edits after green | Yes, in the current report |
| 2 | **Practice profile + report v2 + browser parity** | P1 to P8, Level (beta), 4D lens, coverage by tool; new report layout (port the trust rules from `dev/v3-simplified`); move the Pyodide runner, folder picker and Web Worker from PR #25 onto this base so CLI and browser share one engine and renderer | Yes |
| 3 | **Prescriptions** | Deterministic candidate miner (rules, guardrails, skills) with evidence ids; `/ai-fluency` skill step where the user's AI drafts the files locally; action center in the report | Yes |
| 4 | **Compare + landing** | Consent flow; `af.bench.v1`; worker rewritten on a Durable Object with frozen releases; landing page that shows released distributions with an honest "not enough submissions yet" state; privacy notice and terms | Behind a flag until legal review and the first release |

### How existing branches relate

- **Draft PR #25:** keep the browser app (Pyodide engine, safe folder filtering); do not deploy its worker. Close it after PR 2 absorbs the app; its worker is replaced in PR 4.
- **Draft PR #24** (benchmark outcome fixes): merge first. PR 1 builds on its check detection.
- **`dev/v3-simplified`** (local, 29 commits, branched at v1.1.0): don't merge. Port its credibility rules into report v2 (honest headline, one lever, levels read off raw rates, say exactly what leaves the machine), then archive.
- **Issues #5 to #8:** re-check against PR 1 (basename matching and timezone affect episode linking).

## Open decisions for the owner

1. Keep the beta Level as the headline, or follow GPT and ship the P3 score alone first.
2. The project is the owner's alone. Pick the contact address for the privacy notice, and who reviews it and the terms before compare goes live.
3. Whether PR 4 waits for 50 opt-in submissions from a private pilot before the landing page shows any distribution.

## Already done on branch `v2/fixes` (in PR #25)

Part of PR 1 and PR 4, done early because they were bugs:

- Codex `# AGENTS.md instructions` blocks (and other injected headers) no longer count as typed messages.
- Re-reading the file you just edited no longer counts as a check. Tests, builds, and browser or screenshot checks (`BROWSER_CHECK_RE`) still do.
- Codex `turn_aborted` now records an interrupt; Antigravity `browser_subagent` keeps its name, counts as a browser check and as delegation.
- Compare worker rewritten as one Durable Object that stores only counts. A new release is published at most once a week and only after 50 or more new submissions, so two releases never differ by fewer than 50 submissions, and each release adds a little random noise to every bin; bins are merged until each holds 25. Without accounts the service can't prove one share per person; the consent notice says so. Habit scores are sent as all five or none. Floods are limited by a site-only origin check, JSON only, a 2 KB body cap, an optional Cloudflare rate limit and an hourly cap. The share record dropped tools, band, archetype and version (`ai-fluency-share/2`). The browser computes rank from released bins.
- The browser engine only runs Pyodide files that match pinned SHA-256 hashes, and can't reach any other address. Dropped Antigravity folders now reach their transcripts; Vercel fx keeps only its session files.
- Verified: regression tests in `tests/test_v2_fixes.py` and `tests/test_web_app.py`, the full Python suite, and `node compare-service/test_worker.mjs`.
