# AI Fluency

**A free, private report on how you work with AI coding tools.**

It reads the session history your AI tools already keep on your computer and shows you your
level, your 8 habits, and what to practice next. Nothing is uploaded.

**[See an example report](https://feloguarin.github.io/ai-fluency/example/)** ·
**[Website](https://feloguarin.github.io/ai-fluency/)**

<p align="center"><img src="docs/assets/report-level.png" alt="Report screen: You're at Level 2 of 5, shown as a staircase, with the two habits that stand between you and Level 3" width="720"></p>

---

## Get your report

### Option 1: one command (finds your AI logs for you)

Open a terminal and paste this:

```bash
curl -fsSL https://github.com/Feloguarin/ai-fluency/releases/latest/download/insight.py | python3 - --source all -o ~/ai_fluency_report.html
```

It finds every AI tool on your computer by itself, builds one report and opens it in your
browser. It takes about a minute. Needs Python 3.8+ (already on most Macs and Linux machines).

<details>
<summary>On Windows (PowerShell)</summary>

```powershell
curl.exe -fsSL https://github.com/Feloguarin/ai-fluency/releases/latest/download/insight.py -o $env:TEMP\insight.py; if ($LASTEXITCODE -eq 0) { python $env:TEMP\insight.py --source all -o $HOME\ai_fluency_report.html }
```

Needs Python 3 from python.org or the Microsoft Store.
</details>

### Option 2: ask your AI to do it

Paste this into Claude Code, Codex, Cursor, or any AI that can run commands:

```text
Please make my AI Fluency report. Run this command in my terminal, wait until it finishes,
then tell me the level it printed and open the report file it wrote:
curl -fsSL https://github.com/Feloguarin/ai-fluency/releases/latest/download/insight.py | python3 - --source all -o ~/ai_fluency_report.html
```

Or install it in Claude Code for good, so `/ai-fluency` can also write your set-up changes for you:

```bash
curl -fsSL https://raw.githubusercontent.com/Feloguarin/ai-fluency/main/install.sh | bash
```

---

The one-line command downloads the latest release each time. If you installed
the Claude Code skill before v2.1.0, run the installer above once more. The
updated skill checks GitHub for new releases before each report and uses the
installed copy if offline. The check sends no log data. Standalone copies of
`insight.py` and saved reports stay unchanged until you replace or regenerate them.

## What's new in V2 (December 2026)

- **A level from 1 to 5** instead of a 0 to 100 score, with exactly what's missing for the next one.
- **8 habits** that top AI builders share, counted over whole tasks, not single messages.
- **Real checks only.** Running tests, a build, the app or the page counts. Just re-reading the code doesn't.
- **What can I improve?** Practice on a recent task, try a follow-up and see how to check the result. Setup changes are optional.
- **What you use AI for**: building, research, design, learning and more.
- **A new report design**: one plain sentence and one picture per screen.
- **Compare**: see where you stand among people who chose to share. Until 25 people share in a month,
  you see how three of your habits compare with Anthropic's [AI Fluency Index](https://www.anthropic.com/research/AI-fluency-index).

See the [changelog](CHANGELOG.md) for older releases.

---

## What the report shows

| | |
|---|---|
| <img src="docs/assets/report-fixes.png" alt="Ring chart: 81% of fixes say exactly what to change, past the Level 3 mark" width="400"> | <img src="docs/assets/report-checks.png" alt="Squares: 22 of 58 coding tasks ended with a check, 32 of those 58 would meet the check target" width="400"> |
| **What you do well**, first. Each habit shows your count, like "39 of 48", and a likely range. | **Where you can grow**, with what counts and how far the next level is. |
| <img src="docs/assets/report-setup.png" alt="Do this next: a card with text to copy into your AI to save a rule" width="400"> | <img src="docs/assets/report-habits.png" alt="Flower chart of all 8 habits" width="400"> |
| **Do this next**: text you paste into your AI. It changes your set-up for good, and shows you first. | **All 8 habits** at a glance. |

*(Pictures use made-up example data.)*

---

## The 8 habits

| While you work | Habits that carry over | Handing off and sharing |
|---|---|---|
| **Say what you need**: the goal, a limit, and how you'll know it's done | **Turn repeat fixes into rules**: save what you keep correcting | **Check work you hand off**: check jobs you give to other AI helpers |
| **Plan before big changes**: a short plan before many files change | **Reuse saved steps**: run repeat jobs by name | **Check before you share it**: check right before you push or publish |
| **Check after the last change**: run the tests or the app after the AI's final edit | | |
| **Say exactly what to fix**: name the problem and the change | | |

They come from Anthropic's 4D AI Fluency framework and what Anthropic, OpenAI, Boris Cherny,
Andrej Karpathy, Lauren Tan, Simon Willison and Mitchell Hashimoto say works. How much you
use AI, hours, and number of agents are never scored.

### Levels (beta)

| Level | What it takes |
|---|---|
| 1 Starting | Everyone starts here |
| 2 Developing | Any 2 habits at 25% or more |
| 3 Proficient | Check after the last change 55%+, say what you need 30%+, say exactly what to fix 60%+ |
| 4 Advanced | Level 3, plus checks 70%+, check before you share it 60%+, and rules or saved steps |
| 5 Expert | Level 4, plus check work you hand off 60%+, and both rules and saved steps |

A habit needs 20 usable examples and at least 80% coverage. “At least Level 2” means
the report can confirm Level 2 and lacks evidence for a higher level. For example, even
100 fully briefed and checked coding tasks may contain no corrections to assess. Keep
good first answers. There is no reason to manufacture corrections.

Levels describe observed habits. A failing test still counts as running a check. The
report separates outcomes and suggests exercises you can try before changing your
settings. These thresholds have not been validated as a measure of expertise.
See the [level audit](docs/v2/level-audit.md) for worked examples and limitations.

---

## How it works

```mermaid
flowchart LR
  subgraph PC["Your computer"]
    L["Your AI logs<br/>Claude Code, Codex, Cursor,<br/>Cowork, Antigravity, fx"] --> E["AI Fluency engine<br/>(one Python file)"]
    E --> R["Your report<br/>level, 8 habits, next steps"]
  end
  R -. "only if you agree" .-> C["Compare<br/>level + habits rounded to 10s"]
```

1. **Read.** The engine reads your AI tools' logs. It never changes them.
2. **Clean up.** Tool output, pasted text and messages the AI wrote are not counted as yours.
3. **Count.** It splits your work into tasks and counts each habit as "x of n tasks".
4. **Show.** It writes one HTML report and opens it.

## Works with

| Tool | Supported |
|---|---|
| Claude Code | Yes |
| Claude desktop app (Cowork) | Yes |
| Codex, including the ChatGPT desktop app | Yes |
| Cursor | Yes |
| Google Antigravity | Yes |
| Vercel `fx` | Yes |

If a tool's logs can't show a habit, that habit is left out for that tool. It never counts as a zero.

## Your data stays private

- Everything runs on your computer.
- Keep the HTML and JSON private. They may include short excerpts of your requests. These excerpts stay out of Compare, progress history and share cards.
- The report makes no network calls. Your logs are only read, never changed.
- Your report needs no account. No tracking, no uploads.
- **Compare is optional.** Before anything is sent, a short notice says in plain words what's shared
  and what never is, and nothing is sent unless you agree. You sign in with Google or GitHub so each account counts
  once. Only your level and 8 habit scores, rounded to steps of 10%, are saved, linked to your account but not your
  name or email. Only group totals are published, once a month, and groups under 25 people are never shown.
  You can delete what you shared at any time on the
  [your data](https://feloguarin.github.io/ai-fluency/compare/data/) page (months already published stay as they are).

---

## Keep more than 30 days of history

Claude Code deletes sessions older than 30 days by default. Two ways to keep more:

1. **Tell Claude Code to keep a year.** Add this to `~/.claude/settings.json`:
   ```json
   { "cleanupPeriodDays": 365 }
   ```
2. **Let AI Fluency save a copy.** Each run copies your sessions to a private folder
   (`~/.claude/insight-archive`). Keep it to yourself: a shared folder would mix people up.

---

## For developers

<details>
<summary><b>Run from source, options, project layout, tests</b></summary>

`insight.py` is one file that uses only Python's standard library:

```bash
git clone https://github.com/Feloguarin/ai-fluency.git
cd ai-fluency
python3 insight.py --source all       # write and open the report
python3 insight.py --json             # the report data as JSON (af.report.v2)
python3 insight.py --source codex     # one tool: claude-code, claude-desktop, codex, cursor, antigravity, fx
python3 insight.py --no-archive       # don't copy sessions to the archive
python3 insight.py --no-open          # don't open the browser
```

Project layout:

```
insight.py                 the engine: read, clean, count, write the report (single file)
report/                    the report design (template, styles, script)
tools/build_engine.py      puts the report design inside insight.py and builds docs/example/
docs/index.html            the website
docs/app/                  the in-browser version (runs insight.py in the page with WebAssembly)
docs/compare/              the compare page
compare-service/           the optional compare service (Cloudflare Worker, counts only)
docs/v2/report-data.md     the report data format
docs/PLAN_v2.md            the V2 framework and how it was decided
tests/                     standard-library tests
```

After changing anything in `report/`, run `python3 tools/build_engine.py`.

Tests:

```bash
python3 -m unittest discover -s tests
node compare-service/test_worker.mjs
python3 tools/build_engine.py --check
```

</details>

## License

MIT. See [LICENSE](LICENSE).
