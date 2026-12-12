# AI Fluency

**A free, private report on how you work with AI coding tools.**

It reads the session history your AI tools already keep on your computer and shows you your
level, your 8 habits, and the one change that would help you most. Nothing is uploaded.

**[See an example report](https://feloguarin.github.io/ai-fluency/example/)** ·
**[Website](https://feloguarin.github.io/ai-fluency/)**

<p align="center"><img src="review/recap/after.png" alt="Example report showing Level 2 and two goals for Level 3" width="720"></p>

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

## What's new in V2 (December 2026)

- **A level from 1 to 5** instead of a 0 to 100 score, with exactly what's missing for the next one.
- **8 habits** that top AI builders share, counted over whole tasks, not single messages.
- **Real checks only.** Running tests, a build, the app or the page counts. Just re-reading the code doesn't.
- **"Do this next"**: ready-to-paste text that makes your AI set up a rule, an automatic check or saved steps for good.
- **Your mix of work** shows which tasks you bring to each tool and model when logs identify them.
- **Your own results** compare how often final checks passed with and without a complete opening request or a plan. Each group needs ten known results across three sessions. Task difficulty and check types can vary.
- **Your next five tasks** gives you a prompt and a baseline. Run the command again on another day to see how the last five clear cases compare with the previous report.
- **Compare** gives you a five-task exercise right away. After a month closes with at least 25 contributors on the same scoring version, it can also show published group counts. Small groups stay hidden.

See the [changelog](CHANGELOG.md) for older releases.

---

## What the report shows

| What you use AI for | What to try next |
|---|---|
| ![Conversation mix](review/recap/uses.png) | ![Five-task exercise](review/recap/next.png) |
| ![Tools and uses](review/recap/tools.png) | ![Personal comparison](review/recap/personal.png) |

These examples use synthetic data. [Watch the walkthrough](review/recap/after.mp4).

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

A habit only counts once it has at least 20 examples. With less, the report says "not enough
yet" and your level reads "at least".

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
