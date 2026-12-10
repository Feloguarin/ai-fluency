# Working on this repo

## Tests after every change

After your last change in a turn, run the tests and show the result to the user:

```sh
python3 -m unittest discover -s tests
node compare-service/test_worker.mjs
cmp insight.py docs/app/engine/insight.py   # the two engine copies must match
```

A Stop hook (`.claude/hooks/run-tests.sh`) runs these automatically when a turn changed files.
If they fail, fix them before you finish.
