# Compare service

The tiny backend behind the "See how I rank" button on the web app (`docs/app`).
It stores one anonymous record per share and returns sorted score lists, so the
page can work out a percentile in the browser.

What it stores is rebuilt field by field from an allow-list (`clean()` in
`worker.js`): scores, level, builder type, tools used, and rough usage ranges.
It never reads IPs, headers or cookies, and request logging is off.

## Deploy (about 5 minutes, free tier is plenty)

```bash
cd compare-service
npx wrangler login
npx wrangler kv namespace create BENCH   # paste the id into wrangler.toml
npx wrangler deploy                      # prints https://ai-fluency-compare.<you>.workers.dev
```

Then set `COMPARE_URL` in `docs/app/index.html` to that URL and push.

## Test

```bash
node compare-service/test_worker.mjs
```

Known v1 limits: two shares landing in the same instant can overwrite each other's
update to the summary (each record is still stored and can be recounted), and there
is no rate limit yet, so one person could stuff the numbers.
