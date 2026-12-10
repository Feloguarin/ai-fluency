#!/usr/bin/env bash
# Stop hook: when Claude finishes a turn that changed the repo, run every test
# suite and show the result. On failure, Claude is sent back once to fix it.
cd "${CLAUDE_PROJECT_DIR:-$(git rev-parse --show-toplevel)}" || exit 0

input=$(cat)
already_blocked=$(printf '%s' "$input" | jq -r '.stop_hook_active // false' 2>/dev/null)

# Skip a clean checkout, and turns that changed nothing since the last run.
[ -z "$(git status --porcelain 2>/dev/null)" ] && exit 0
command -v jq >/dev/null 2>&1 || exit 0
stamp=.claude/.last-test-run
fingerprint=$( { git diff HEAD; git ls-files --others --exclude-standard -z | xargs -0 shasum 2>/dev/null; } | shasum | cut -d' ' -f1 )
[ -f "$stamp" ] && [ "$(cat "$stamp")" = "$fingerprint" ] && exit 0

py_out=$(python3 -m unittest discover -s tests 2>&1); py_rc=$?
if command -v node >/dev/null 2>&1; then
  node_out=$(node compare-service/test_worker.mjs 2>&1); node_rc=$?; node_msg="compare-service: all checks passed"
else
  node_out=""; node_rc=0; node_msg="compare-service: skipped (Node isn't installed)"
fi
cmp -s insight.py docs/app/engine/insight.py; sync_rc=$?

py_count=$(printf '%s\n' "$py_out" | grep -Eo 'Ran [0-9]+ tests?' | tail -1)

if [ $py_rc -eq 0 ] && [ $node_rc -eq 0 ] && [ $sync_rc -eq 0 ]; then
  echo "$fingerprint" > "$stamp"
  msg="Tests passed · Python: ${py_count:-ran} OK · ${node_msg} · engine copies in sync"
  jq -n --arg m "$msg" '{systemMessage: $m}'
  exit 0
fi

fail=""
[ $py_rc -ne 0 ] && fail+="Python tests FAILED:\n$(printf '%s\n' "$py_out" | tail -40)\n\n"
[ $node_rc -ne 0 ] && fail+="compare-service tests FAILED:\n$(printf '%s\n' "$node_out" | tail -20)\n\n"
[ $sync_rc -ne 0 ] && fail+="insight.py and docs/app/engine/insight.py differ (they must be identical).\n"
fail=$(printf '%b' "$fail")
summary="Tests failed ·$([ $py_rc -ne 0 ] && echo ' Python')$([ $node_rc -ne 0 ] && echo ' compare-service')$([ $sync_rc -ne 0 ] && echo ' engine-sync')"

if [ "$already_blocked" = "true" ]; then
  # Already sent Claude back once this turn; just report, don't loop.
  jq -n --arg m "$summary" --arg d "$fail" '{systemMessage: ($m + "\n" + $d)}'
else
  jq -n --arg m "$summary" --arg d "$fail" \
    '{decision: "block", reason: ("The project tests failed after your last change. Fix them, rerun, and show the user the final test result.\n\n" + $d), systemMessage: $m}'
fi
exit 0
