# AI Fluency

AI Fluency reads your local coding assistant logs and shows one change to try in your next session. Open any of the four evidence cards to see the counts, which logs support them, and where the evidence runs out.

[Example report](https://feloguarin.github.io/ai-fluency/example/) · [Website](https://feloguarin.github.io/ai-fluency/)

## Make your report

Run this in a terminal or ask your coding assistant to run it. Requires Python 3.8 or later.

```sh
curl -fsSL https://github.com/Feloguarin/ai-fluency/releases/latest/download/insight.py | python3 - --source all -o ~/ai_fluency_report.html
```

<details>
<summary>On Windows (PowerShell)</summary>

```powershell
curl.exe -fsSL https://github.com/Feloguarin/ai-fluency/releases/latest/download/insight.py -o $env:TEMP/insight.py; if ($LASTEXITCODE -eq 0) { python $env:TEMP/insight.py --source all -o $HOME/ai_fluency_report.html }
```
</details>

To install the `/ai-fluency` skill in Claude Code:

```sh
curl -fsSL https://raw.githubusercontent.com/Feloguarin/ai-fluency/main/install.sh | bash
```

Supported tools include Claude Code, Claude desktop (Cowork), Codex, Cursor, Google Antigravity and Vercel fx.

## What the report measures

| 4D area | Evidence from the logs |
|---|---|
| Delegation | Recorded planning before large edits, with human input shown separately |
| Description | An explicit finish line in the first human request for a task |
| Discernment | Checks after the final edit, with recorded human requests and failed checks shown separately |
| Diligence | Passing checks before a recorded push or publish command in the same task |

These are four observable workflow behaviors inspired by the [AI Fluency Framework](https://www-cdn.anthropic.com/b383cf6baddbfc72fdf8b0ed533a518e2872d531.pdf). Planning decisions made outside the log, whether someone actually reviewed the work, and AI disclosure are beyond what these signals measure. See the [report data contract](docs/v2/report-data.md) for details.

## Privacy and history

The report is a local HTML file. It requires no account and sends no log data. If you contributed rounded numbers from an earlier report, you can [manage that data](https://feloguarin.github.io/ai-fluency/compare/data/).

AI Fluency keeps a local archive of Claude Code sessions at `~/.claude/insight-archive` so the report can cover more than the tool's retention window. Use `--no-archive` to skip adding to the archive. Use an explicit transcript path to analyze only those files.

## Development

```sh
python3 insight.py --source all --no-open
python3 insight.py --json
python3 tools/build_engine.py
python3 tools/build_engine.py --check
python3 -m unittest discover -s tests
node compare-service/test_worker.mjs
```

The Python engine uses the standard library and packages the HTML, CSS and JavaScript from `report/` into one runnable file. The browser worker runs the same engine through Pyodide. The build also generates the example report from synthetic transcripts. Historical data exports and their flags are listed under `python3 insight.py --help`.

[Project audit and follow-up plan](docs/4d-audit.md) · [Changelog](CHANGELOG.md) · [MIT License](LICENSE)
