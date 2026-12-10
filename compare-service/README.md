# Compare service

The tiny backend behind the "See how I rank" button on the web app (`docs/app`).

## What it keeps

**Counts, never rows.** A share is one record: the overall score and the five habit
scores (`ai-fluency-share/2`). Habit scores come as all five or none, so a missing habit
can't hint at which tools someone uses. Any other field makes the record invalid. The
record adds 1 to a few 10-point bins and is then discarded. No ids, IP addresses, headers,
cookies or timestamps are stored, and request logging is off. Besides the counts, the
service keeps the current release, the totals behind it, the week it last checked, and
one number for "submissions this hour".

**Storage history.** Durable Object storage keeps 30 days of point-in-time recovery.
Anyone with access to the Cloudflare account could restore an older copy of the counters
and compare it with today's. That needs the account owner's login; nothing public can do
it. If that's not acceptable for your deployment, move the counters to a store without
history.

## What it publishes

**A frozen release, not live numbers.** Once a week the service checks whether at least
**50** new submissions (`MIN_N`) arrived since the last release. Only then does it
publish a new one; otherwise the old one stays. So any two releases differ by 50 or more
people, and nobody can compare before and after to work out one person's score.

- Each release adds fresh random noise to every 10-point bin (two-sided geometric, about
  plus or minus 2 per bin) before bins are merged. The service can't check that each
  share comes from a different person, so without noise someone could send 49 known fake
  scores next to one real one and read it off. With noise they can only guess its range.
- Each habit's bins update only when 50 or more new records carried habit scores.
- Neighbouring bins are merged until every published bin holds at least **25** (`K`),
  counted after noise.
- Before the first release, `/stats` shows only a rough count, rounded down to 10.
- The page computes your approximate percentile in your browser from those bins.

## Abuse limits

Checks that store nothing, in the front Worker:

- `POST /submit` only from origins in `ALLOWED_ORIGINS` (set in `wrangler.toml`), and only
  as `application/json`. That also makes browsers ask permission first, so another
  website can't post on a visitor's behalf.
- Bodies over 2,000 bytes are refused before they are read in full.
- An optional Cloudflare rate limit (`LIMITER`, 5 a minute per connection). Cloudflare
  keeps that count for one minute; the service never sees or stores it.

And one in the Durable Object: at most 300 submissions an hour from everyone combined.
These slow down floods; they can't stop a determined person from sending fake scores.
The 50-new-people rule and the 25-per-bin floor limit how much any small group can move
the published bins.

## Why a Durable Object

All writes go through one Durable Object (`Bench`), which handles one request at a time.
Two shares arriving together can't overwrite each other, which a single KV key could.

## Deploy (free tier is plenty)

```bash
cd compare-service
npx wrangler login
npx wrangler deploy        # prints https://ai-fluency-compare.<you>.workers.dev
```

Then set `COMPARE_URL` in `docs/app/index.html` to that URL and push.

## Test

```bash
node compare-service/test_worker.mjs
```

## Still to do before launch

- Counters for working types, twins and habit pairs (see `docs/PLAN_v2.md`), all with the 25-person floor.
- The v2 record (`af.bench.v1` in `docs/PLAN_v2.md`) once the engine measures final checks.
- Legal review of the privacy notice and terms.
- Decide whether one-share-per-person needs real proof (for example a signed-in or
  invite-only pilot). Without it, the noise above is the protection against floods.
