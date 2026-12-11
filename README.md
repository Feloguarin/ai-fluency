# AI Fluency

**A private report on how you work with AI coding tools.**

AI Fluency reads the session history your AI tools already keep on your computer, and turns
it into one simple report: a score, your working style, what you do well, and the one or two
changes that would help you most. Your history never leaves your computer.

## Get your report

### Option 1: one command (finds your AI logs for you)

Open a terminal and paste this:

```bash
curl -fsSL https://raw.githubusercontent.com/Feloguarin/ai-fluency/main/insight.py | python3 - --source all -o ~/ai_fluency_report.html
```

It looks for every AI tool on your computer by itself (Claude Code, Codex, Cursor and the
rest), builds one report, and opens it in your browser. It takes about a minute or less, and
nothing is uploaded. Needs Python 3.8+ (already on most Macs and Linux machines).

### Option 2: inside Claude Code (adds personal advice)

```bash
curl -fsSL https://raw.githubusercontent.com/Feloguarin/ai-fluency/main/install.sh | bash
```

Then, in Claude Code, type `/ai-fluency`. It also finds your logs by itself, and then Claude
rewrites a few of **your own past prompts** to show you exactly what "better" looks like. It
runs in your own Claude Code session, so there's no extra API key.

### Option 3: in the browser (no terminal)

Open **[feloguarin.github.io/ai-fluency/app](https://feloguarin.github.io/ai-fluency/app/)**
and choose your AI log folders. The page shows where each tool keeps them. You have to pick
the folders yourself here, because browsers aren't allowed to look through your files on
their own. Your logs stay in the browser tab.

---

## What's new (December 2026)

- **Build your report in the browser**, with nothing to install.
- **Works with two more tools:** Google Antigravity and Vercel `fx`.
- **Fixes:** no more crash on Windows, and prompts written in Spanish or Portuguese (and PHP
  projects) are now scored correctly.
- **Coming next:** a new, simpler report design, and an optional, anonymous way to see how
  your habits compare with other builders.

See the [changelog](CHANGELOG.md) for older releases.

---

## What you get

- **A score from 0 to 100**, with a plain label (from *Operator* up to *Expert*).
- **Your working style**, for example *Architect* (plans first) or *Sprinter* (fast and direct).
- **Four skills**, each with one next step:
  - **Delegation:** choosing what to hand to the AI.
  - **Description:** saying clearly what you want.
  - **Discernment:** checking what comes back.
  - **Diligence:** owning the result before it ships.
- **Your top things to improve**, tied to real moments from your own sessions.
- **How much data the report is based on**, so you know how much to trust it.

---

## Works with

| Tool | Supported |
|---|---|
| Claude Code | Yes |
| Claude desktop app (Cowork) | Yes |
| Codex, including the ChatGPT desktop app | Yes |
| Cursor | Yes |
| Google Antigravity | Yes (new) |
| Vercel `fx` | Yes (new) |

If you use several tools, you still get **one score and one profile** that covers all of them.
If a tool can't show a habit (for example, Codex doesn't log when it reads a file), that
habit is marked "not measurable" instead of counting against you.

---

## Your data stays private

- Everything runs on your computer, or inside your own browser tab.
- Your session history is only read, never changed.
- No account, no tracking, no uploads.
- Files that hold your real prompts are kept out of git, so you can't commit them by accident.

---

## How the score works, in short

- **It rewards doing things well, not doing more.** Every number is a rate (for example, "how
  often you run the tests after changing code"), so using the AI more hours doesn't raise it.
- **It's careful with little data.** With only a few sessions, scores stay close to the middle
  and are labeled "low data". They settle as you use your tools more.
- **It ignores noise.** Tool output, pasted walls of text, and idle time aren't counted as you.
- **The math is fixed.** The numbers come from plain code, not from an AI's opinion. In the
  Claude Code version, Claude only adds advice on top; it never changes a score.

<details>
<summary><b>More detail on the score</b></summary>

The four skills come from five things the engine measures:

| Measure | Weight | What it looks at |
|---|---|---|
| Briefing | 24% | How clearly you frame requests (goal, limits, what "done" means) |
| Verification | 22% | Running tests, a build, or the app after a round of changes |
| Context-setting | 22% | Looking at a file before changing it |
| Iteration | 18% | Correcting precisely instead of just saying "no" |
| Toolcraft | 14% | Using a healthy range of tools |

Each measure is a rate run through `min(1, rate / target)`, then pulled toward 50 when there
are few chances to observe it. Your **score** rates you and the AI working together. Your
**working style** is built from a separate view that gives less weight to habits the AI does
on its own (like reading files and running tests), so it reflects how *you* drive.

The five working styles: Autonomous Agent, Architect, Debugger, Collaborator, Sprinter. Close
matches are shown as a blend.

The full method is in an appendix at the bottom of every report. The four skills are adapted from
Anthropic's *AI Fluency: Frameworks & Foundations* course; see
[`reference/ai-fluency-framework.md`](reference/ai-fluency-framework.md).

</details>

---

## Keep more than 30 days of history

Claude Code deletes sessions older than 30 days by default. Two ways to keep more:

1. **Tell Claude Code to keep a year.** Add this to `~/.claude/settings.json`:
   ```json
   { "cleanupPeriodDays": 365 }
   ```
2. **Let AI Fluency save a copy.** Each time it runs, it copies your sessions to a private
   folder (`~/.claude/insight-archive`), so your history keeps growing. Keep this folder to
   yourself: a shared folder would mix several people into one report.

---

## For developers

<details>
<summary><b>Run from source, command-line options, and project layout</b></summary>

`insight.py` is one file that uses only Python's standard library. Nothing to install:

```bash
git clone https://github.com/Feloguarin/ai-fluency.git
cd ai-fluency
python3 insight.py                 # analyze ~/.claude/projects, then write + open the report
```

Pick a source:

```bash
python3 insight.py --source all              # one combined report across every tool found
python3 insight.py --source claude-desktop   # Cowork (Claude desktop)
python3 insight.py --source codex            # Codex CLI and the ChatGPT desktop app
python3 insight.py --source cursor           # Cursor
python3 insight.py --source antigravity      # Google Antigravity
python3 insight.py --source fx               # Vercel fx
```

Other options:

```bash
python3 insight.py --json                       # numbers as JSON
python3 insight.py /path/to/transcripts         # analyze a specific folder or .jsonl file
python3 insight.py --archive ~/my-archive       # keep history in your own private folder
python3 insight.py --no-archive                 # don't copy anything new
python3 insight.py --no-open                    # don't open the browser
python3 insight.py --quiet                      # no terminal summary
python3 insight.py --evidence ev.json           # write the cleaned evidence bundle
python3 insight.py --analysis an.json --analysis-evidence ev.json   # merge a Claude analysis
```

Where each tool keeps its history:

| Source | Location |
|---|---|
| `claude-code` | `~/.claude/projects/**/*.jsonl` |
| `claude-desktop` | Cowork `audit.jsonl` sessions |
| `codex` | `~/.codex/sessions/**/rollout-*.jsonl` (never touches `auth.json` or `config.toml`) |
| `cursor` | `state.vscdb`, copied safely and opened read-only |
| `antigravity` | `~/.gemini/antigravity*/brain/*/.system_generated/logs/transcript.jsonl` |
| `fx` | `~/.fx/sessions/<id>/` |

Project layout:

```
insight.py                 the engine: read, clean, score, write the report
docs/app/                  the in-browser version (runs insight.py in the page via WebAssembly)
compare-service/           the optional anonymous comparison service (not switched on yet)
benchmark_extract.py       research tools: measure outcomes (tests passed, edits kept)
benchmark_analyze.py         and which habits go with better results
.claude/skills/            the /ai-fluency skill
.claude/workflows/         the Claude analysis steps (Sonnet explores, Opus writes advice)
reference/                 the AI Fluency framework the advice is based on
tests/                     standard-library tests
```

Run the tests:

```bash
python3 -m unittest discover -s tests
node compare-service/test_worker.mjs
```

</details>

---

## License

MIT. See [LICENSE](LICENSE).
