# What can a coding log tell someone about their AI use?

The most useful question the old example could answer was buried under a level, a list of strengths and a target for the next level. On 24 synthetic sessions, nine edited tasks had no final check in the log. The old report called checking a strength because 13 of 22 clear tasks cleared its threshold. Two of the 13 checks failed. Seven had no detected request for a check. The new report leads with a prompt to rerun checks after edits and shows those distinctions on demand.

## Findings and decisions

| Area | Finding | Decision |
|---|---|---|
| Measurement | A plan tool call or test run could earn a personal level. A linked spec could supply words missing from a person's request. | Show recorded artifacts and detected human requests separately. Count explicit finish lines only in the opening request. |
| 4D mapping | A saved rule was treated as Diligence. The old eight habits mixed task setup, agent actions and human decisions. | Use one narrow behavior per area. Include eligibility, missing evidence and limits. A check before sharing covers one part of deployment responsibility. Transparency and ethical judgment remain outside the data. |
| Advice | The skill, level gaps and most frequent setup suggestion gave different priorities. | Use one action across the command line, skill and HTML. Offer none when evidence is thin or a gap is infrequent. The selection order and thresholds are product hypotheses. |
| Report and landing page | Chart-specific code, social post generation, a star prompt, and a second hand-coded demo repeated the same story. | Replace the slide sequence with a short report and expandable evidence. Generate the site example through the parser. |
| Compare | The study comparison equated coding task checks with fact-checking in chats. Percentile estimates used the midpoint of broad groups and omitted suppressed data. The demo invented user types. | Retire those comparisons and the new-report sharing entry point. Earlier links show published counts with hidden cells marked. Existing contributors can manage their data. |
| Runtime | Normal archived runs computed two scoring systems. The browser built a second share payload the page never read. | Bypass v1 scoring on normal paths and return only the HTML to the browser. Limit embedded data to the report view. Explicit legacy commands still work. |
| Dependencies and tests | The Python runtime already uses the standard library. The browser's pinned Pyodide and SQLite support real adapters. Tests for a dead payload, approximate ratios and cross-study rankings froze obsolete behavior. | Keep the runtime and adapter coverage. Replace obsolete assertions with evidence, privacy and entry-point tests. Run the comparison suite in CI. |

Claude argued for excluding unrequested agent checks. That would hide automated safeguards and could prompt people to duplicate them. The report counts the workflow event and separately identifies a preceding request cue. Claude's objections led to time-order tests, a minimum gap frequency and explicit attribution of plan artifacts. A missing cue can reflect phrasing, a standing instruction or missing logs.

The [4D framework](https://www-cdn.anthropic.com/b383cf6baddbfc72fdf8b0ed533a518e2872d531.pdf) describes broad competencies. The [data contract](v2/report-data.md) defines this project's narrower observations. English and Spanish phrase matching misses paraphrases. A share command does not prove publication. A failed check still shows an attempt to assess a result.

## Reproduce the reading-load benchmark

Run these commands from the repository root in a fresh temporary directory for the outputs.

```sh
audit_dir=$(mktemp -d)
python3 tools/report_example.py "$audit_dir/logs"
git show 53c7387:insight.py > "$audit_dir/base.py"
python3 "$audit_dir/base.py" "$audit_dir/logs" --no-open -o "$audit_dir/before.html"
python3 tools/build_engine.py --check
```

Open the baseline HTML and `docs/example/index.html` at 1280 × 960. Before expanding anything, measure the entire rendered page with `document.body.innerText.trim().split(/\s+/).length` and `document.documentElement.scrollHeight`. Both use the same 24 sessions. The public page labels the synthetic example.

| Default report | Before | After | Reduction |
|---|---:|---:|---:|
| Visible words, including below the fold | 713 | 128 | 82.0% |
| Page height in CSS pixels | 7,971 | 960 | 88.0% |

This measures reading load on one fixture. It says nothing about accuracy or time saved on real work. The [before](../review/4d/before.png), [after](../review/4d/after.png), [expanded evidence](../review/4d/evidence.png) and [phone](../review/4d/mobile.png) captures use synthetic data. Watch the [desktop](../review/4d/desktop.mp4) and [phone](../review/4d/phone.mp4) walkthroughs.

## Next changes, in order

1. Validate each detector against independently labeled, consented sessions across tools and languages. Sample at least 200 opportunities per signal, report precision, recall, disagreement and abstentions by source. Withhold advice for a signal below 80% precision. Include negations, background work, truncated sessions and offline checks.
2. Test whether people can name the change, find its evidence and identify an unknown in one minute. Compare against the old report on the same tasks. Track whether the action helps over two weeks with consenting participants. Revisit the fixed priority order and the 20% gap threshold using those results.
3. Move legacy scoring, setup mining and history behind explicit exports. Check compatibility with existing JSON consumers and the installer before retiring flags and goldens. Keep adapters, archive protections and analysis fingerprint tests. Compare the separate research extractor against the same labeled sessions before consolidating its episode logic.
4. Reconsider cohort sharing only with matched definitions, explicit consent, adequate group sizes and a transparent denominator. Keep access to deletion throughout migration.
