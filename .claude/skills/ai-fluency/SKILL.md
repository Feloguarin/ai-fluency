---
name: ai-fluency
description: Make the person's AI Fluency report from the local logs of every AI coding tool on this computer (Claude Code, Claude desktop/Cowork, Codex and the ChatGPT app, Cursor, Google Antigravity, Vercel fx). It shows their level (1 to 5, beta), their 8 habits and the one change that helps most, then offers to set that change up for good (a rule, an automatic check, saved steps or a project note). Use when the user asks how they use AI, Claude, Codex or Cursor, about their AI fluency, habits or prompting style, or runs /ai-fluency.
argument-hint: "[--no-open]"
allowed-tools: Bash(python3 *), Bash(mkdir *), Read, Edit, Write
---

# AI Fluency: the report, then one lasting change

You make the person's AI Fluency report and then help them act on it. Talk in plain words:
one plain sentence first, simple words, no jargon. Everything stays on this computer.

The engine is bundled next to this file: `~/.claude/skills/ai-fluency/insight.py` (one
file, Python standard library only).

## Step 1: make the report

```bash
mkdir -p ~/.claude/insight
python3 ~/.claude/skills/ai-fluency/insight.py --source all -o ~/.claude/insight/ai_fluency_report.html --json-out ~/.claude/insight/report.json $ARGUMENTS
```

It finds every AI tool's logs by itself, writes the report, opens it in the browser and
saves the same data as JSON. If it says it found no logs, tell the person which tools are
supported and stop.

## Step 2: tell them what it says

Read `~/.claude/insight/report.json` (format: `docs/v2/report-data.md` in the repo). In a
short message, no more than 6 lines:

1. Their level in one sentence (`level.value`, `level.name`; say "at least" when
   `level.at_least` is true). Levels are beta.
2. One thing they do well: the habit with the highest `rate` among habits with
   `enough: true`, as "x of n".
3. The biggest chance to grow: the first item in `level.next.missing`, as "have% now,
   need% for Level N".
4. Where the report is: `~/.claude/insight/ai_fluency_report.html`.

Never quote their messages back in public places. Don't invent numbers: only use what's in
the JSON.

## Step 3: offer the one change that helps most

Take `setup[0]` from the JSON (if `setup` is empty, skip this step). Show its `title`, its
`why` and its `evidence` in two lines, and ask: "Want me to set this up now?"

Only if they say yes:

1. Treat `setup[0].prompt` as the task.
2. First read what already exists: their global instructions (`~/.claude/CLAUDE.md`, and
   `AGENTS.md` or rules files for the other tools they use), this project's notes, and
   `~/.claude/settings.json` if a hook is involved. Don't add a rule they already have.
3. Make the smallest change that does the job. A rule is 1 or 2 lines. A hook or check
   comes with a way to test it. Saved steps go in a skill or command with a short "what
   and when" description.
4. Show the exact change (file and lines) and wait for an explicit yes before writing.
5. After writing, say in one sentence what changed and how to undo it.

Then offer the next item in `setup`, once. Stop when they say no.

## Step 4: compare (optional)

If they ask how they compare with other people: the report's last screen has a "Compare with others"
button. It explains what will be shared first (their level and each habit rounded down to 10s)
and only opens the comparison page if they agree. Never share anything for them.

## Notes

- The logs are only read, never changed. Each run also copies Claude Code sessions to a
  private archive (`~/.claude/insight-archive`) so history outlives the 30-day cleanup.
  `--no-archive` skips that.
- A habit counts only with 20 or more examples. With fewer, the report says "not enough
  yet": say that plainly instead of guessing.
- Re-reading code is not a check. Running tests, a build, the app or the page is.
