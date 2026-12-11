---
name: ai-fluency
description: Make a private report from local AI coding logs. Explain one change the person can try and the evidence for it. Use when asked about someone's AI fluency, prompting habits, checks, or how they work with coding assistants.
argument-hint: "[--no-open]"
allowed-tools: Bash(python3 *), Bash(mkdir *), Read
---

# AI Fluency

Make the report using the engine bundled next to this file.

```bash
mkdir -p ~/.claude/insight
python3 ~/.claude/skills/ai-fluency/insight.py --source all -o ~/.claude/insight/ai_fluency_report.html --json-out ~/.claude/insight/report.json $ARGUMENTS
```

If there are no transcripts, tell the person which tools are supported and stop.

Read `~/.claude/insight/report.json`. Use the `coaching` field and link to the report. If there is an action, say what to try and give the supporting count from its dimension, including any unclear cases. Offer the prompt as written. If the action is null, tell the person the logs did not support one clear next step and point them to the evidence cards. A recorded tool result does not establish that the user reviewed it.

Keep log data and examples local. Wait for an explicit yes before making any configuration change the person asks you to apply. The engine reads the logs and can preserve Claude Code sessions in a private archive. Pass `--no-archive` to skip adding to that archive.
