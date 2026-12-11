# Compare service

The backend behind "Compare with others". After someone agrees to the plain terms in their report,
they sign in with Google or GitHub, their rounded numbers are saved for the month, and the
compare page tells their story against everyone who shared. One Cloudflare Worker, one D1
database, no other services.

## What is kept

| Table | What | Who can see it |
|---|---|---|
| `accounts` | A random contributor id, the provider (`google` or `github`), a keyed hash of the provider's account id, and the month you joined | Nobody outside the service |
| `contributions` | One row per account per month: scoring version, level 1 to 5, and each of the 8 habits rounded down to a step of 10% (or empty when the report had too few examples) | You (download), and nobody else |
| `releases` | Frozen monthly group totals | Everyone (open data, CC BY 4.0) |
| `signins` | A sign-in in progress, for up to 10 minutes: random state, the provider, the page to return to, the page's challenge hash and the service's own PKCE verifier for Google or GitHub | Nobody |
| `tickets` | A one-use ticket for up to 60 seconds: its hash, the account id and the challenge hash | Nobody |
| `sessions` | A signed-in browser for up to 90 days: a hash of its token and the account id | Nobody |

Expired rows in those three tables are swept daily. There are no other counters: the only
rate limit is Cloudflare's edge limiter (10 tries a minute per connection), which forgets each
count after a minute.

- **No email, name or user name.** Google is asked for the `openid` scope only, so it never
  sends an email or name. GitHub is asked for no scope, and only the numeric account id is
  read. That id is stored as `HMAC(ID_PEPPER, "provider:id")`. Without the `ID_PEPPER` secret,
  a leaked table can't be matched back to accounts, even by hashing every GitHub id.
- **One row per account per month.** Sharing again in the same month replaces that row. A
  new month adds a new row, which is how change over time can be studied.
- **Delete and download.** `GET /me/export` returns everything kept about you. `POST
  /me/delete` removes your account, every row you saved and every session, in one step.
  Months already published stay as published: they are group totals, frozen when the month
  ended.
- **No messages, code, file names, tool names, dates or times** reach the service. The record
  is checked field by field (`clean()` in `worker.js`), and anything else is refused.

## What is published

When a month is over (daily cron, or the first read after it), its totals are built once from
that month's rows and frozen. For each scoring version:

- `n`: how many people shared that month (only published when it is 25 or more).
- `level`: how many people at each level.
- `habits`: for each habit, how many people in each 20-point group (0-19, 20-39, 40-59,
  60-79, 80-100), plus "none". Rows keep 10% steps; publishing groups shows real numbers
  with fewer people. Only one grouping is ever published, so two tables can't be subtracted.
- No table crosses two habits: a cross table could be subtracted from the habit totals to
  work out a hidden group.

Every shown cell is 0 or at least `MIN_GROUP` (25). Smaller cells are hidden. When exactly one
cell would be hidden, the next smallest is hidden too, so the hidden one can't be worked out
from the total. Single rows are never published.

`GET /data/index.json` lists every published month, `GET /data/<YYYY-MM>.json` returns one,
and `GET /story?v=<scoring version>` returns the newest month for one version. All three are
public and can be read from any site. Each person's place is worked out in their own browser
from these totals and their own record; the service never computes or stores a rank.

### Why there is no random noise anymore

The first design threw each share away and added random noise to every count, because nothing
was kept and the totals had to protect people on their own. Now rows are kept, so people can
delete them and the data can be studied, and the protection comes from what is published:
frozen monthly totals that never overlap (so they can't be subtracted), groups of 25 or more,
hidden small cells, and one row per account per month. Noise would make every small launch
month unreadable for little gain on rounded habit numbers. If row-level research access is
ever offered, it needs a separate agreement and review.

## The limits, said plainly

- **One person can make several Google or GitHub accounts.** Each one counts once a month.
  Cloudflare's rate limit and the effort of making accounts are the only brakes. With few
  people, a handful of fake accounts can move the totals; this is a pilot.
- **The owner holds the database.** Rows are linked to a contributor id, not a person, but
  whoever holds both the database and the `ID_PEPPER` secret could check whether a given
  account id has shared. Keep the secret out of anything else.
- **Cloudflare runs the service.** Request logs are switched off in `wrangler.toml`.

## Sign-in

Sign-in is a full-page trip, not a popup, so it works on phones and with strict browsers:

1. The compare page keeps a random verifier in its own tab storage and sends only its hash
   (the challenge) to `GET /auth/start?provider=…&challenge=…&back=<page>`. `back` must be on
   an `ALLOWED_ORIGINS` site.
2. The service sends the browser to Google or GitHub (with PKCE), then gets the account id back
   on `/auth/callback/<provider>`.
3. The service sends the browser back to the page with a one-use, 60-second ticket in the
   `#fragment`, which browsers never send to a server. Only the tab holding the verifier can
   redeem it (`POST /auth/redeem`), for a 90-day session token. The page keeps the token in
   localStorage, so later visits skip sign-in. Only a hash of the token is stored.

`docs/compare/join.js` is the page side. It exposes `AIF_JOIN(rec, provider)`, `AIF_RESUME(rec)`,
`AIF_STORY(version)`, `AIF_EXPORT()`, `AIF_DELETE()` and `AIF_SIGNOUT()`.

## Paths

| Path | Who | What |
|---|---|---|
| `GET /auth/start`, `GET /auth/callback/github`, `GET /auth/callback/google` | Anyone | Sign-in |
| `POST /auth/redeem` | Site pages | Ticket plus verifier, for a session |
| `POST /contribute` | Signed in | Save this month's record |
| `GET /me`, `GET /me/export`, `POST /me/delete`, `POST /auth/signout` | Signed in | Your account |
| `GET /data/index.json`, `GET /data/<YYYY-MM>.json`, `GET /story` | Anyone | Open data |
| `GET /admin/summary` | Owner (`ADMIN_TOKEN`) | Counts per month, nothing per person |

Site pages means a request whose `Origin` is in `ALLOWED_ORIGINS`. POSTs must be JSON, at most
4,000 bytes, and are rate limited per connection at Cloudflare's edge. Starting a sign-in is
limited the same way, before anything is saved.

## Set up

1. `npx wrangler d1 create ai-fluency-compare`, then put the id in `wrangler.toml`.
2. `npx wrangler d1 migrations apply ai-fluency-compare --remote`
3. Secrets: `ID_PEPPER` (32+ random characters; never change it, or every account counts as
   new), `GITHUB_CLIENT_SECRET`, `GOOGLE_CLIENT_SECRET`, `ADMIN_TOKEN`.
4. `npx wrangler deploy`. Note the service address it prints.
5. GitHub OAuth app: callback `<service address>/auth/callback/github`. Put its client id in
   `GITHUB_CLIENT_ID`.
6. Google Cloud: an OAuth client of type "Web application", redirect URI
   `<service address>/auth/callback/google`, scope `openid` only. Put its client id in
   `GOOGLE_CLIENT_ID`. A sign-in option with no keys sends people back with "This sign-in
   option isn't switched on yet."
7. Set the compare page's `AIF_COMPARE.API` to the service address.

The service refuses to start without `DB` and a 32+ character `ID_PEPPER`, with `MIN_GROUP`
under 25, or with a scoring version it can't read.

## Tests

`node compare-service/test_worker.mjs` runs the service on an in-memory SQLite database with
fake Google and GitHub, and runs `docs/compare/join.js` in a fake browser tab against it.
