# What does Level 2 mean?

The engine scores visible habits. A single number cannot tell whether someone understands
the work, whether a model did it for them or whether their final result was good.

## What we tested

On December 17, 2026 we compared the published v2.0.0 Python file with the checkout
using scoring version 2.1.0. The download matched the file tagged v2.0.0. We ran invented
Claude Code transcripts through the parser, task grouping, habit detection and level rules.
The following examples gave the same result on both versions.

| Simulated work | Result | Reason |
|---|---|---|
| 20 coding tasks, no complete briefs, checks or corrections | At least 1 | Too few qualifying habits |
| 20 full briefs, 20 precise corrections, 10 final checks | 2 | 50% checked, below the 55% goal |
| 100 full briefs, 100 final checks, no corrections | At least 2 | No evidence about corrections |
| 20 full briefs, 20 final checks, 19 precise corrections in 19 tasks | At least 2 | One short of the minimum sample |
| 20 tasks, 6 full briefs, 11 final checks, 12 precise fixes in 20 corrections | At least 3 | Exactly meets the three thresholds |
| Strong basic habits plus checked releases and evidence of rule reuse | At least 4 | The higher level also needs handoffs and saved steps |
| The previous case plus checked handoffs and repeated use of a saved command | 5 | All requirements met |

Run the current regression suite from the repository root with
`python3 -m unittest discover -s tests -p 'test_level_audit.py'`.
The tests use temporary files and require no personal history.

## Where the number can mislead

- Level 2 accepts any two habits at 25%. Level 3 requires three particular habits.
  Each needs 20 usable examples and at least 80% coverage. Someone with no need to
  correct an AI can lack evidence indefinitely. Count only natural opportunities.
- Version 2.0.0 used coding tasks to determine levels but showed some rates across
  all tasks. We added 60 explanation requests to 20 well-briefed, checked coding tasks
  with precise corrections. Both versions displayed 25% complete briefs. Version 2.0.0
  used the 100% coding rate and awarded at least Level 3. Version 2.1.0 used the
  displayed 25% and awarded Level 2.
- The final check habit measures whether someone ran a check. In two sets of 20 tasks
  with full briefs and precise corrections, changing every check from passing to failing
  changed the private outcome counts and left the level and Compare record unchanged.
  Detecting a failure can be useful. Resolving it is a different question.
- Compare stores the confirmed level without the “at least” qualifier. The public
  release index had no published groups on the audit date. These test cases establish
  reachability, not the frequency of Level 2 in actual users.
- These cases exercise one tool and a small set of English and Spanish phrases.
  They cannot establish accuracy across tools or languages. Missing manual checks,
  missed phrasing and agent defaults can all affect the apparent result.

## What would validate it?

With permission, ask volunteers to label a small random sample of their own tasks
locally. Compare those labels to the report, including misses and false alarms per tool
and language. Record separately whether they asked for a check, the AI did it on its
own, and the final result met the user's goal. Keep private text out of the comparison.

Then give volunteers fresh tasks a week after practice. Have reviewers who cannot see
the levels assess the work against agreed acceptance criteria. Check whether higher
levels predict better decisions on comparable tasks. Report the proportion of each
level that is only a lower bound before recalibrating thresholds.
