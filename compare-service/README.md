# Compare service

The backend behind "See how I rank" in the web app (`docs/app`). Your rank is the reward for
sharing, so the service makes each share come from a real account that you approved (a GitHub
account, which must also be 180+ days old, or a Google account), counted once, without ever keeping anyone's scores next to their
name. It can't prove two approved accounts aren't the same person; your approval is the guard.

## How fake shares are stopped

- **Sign in with GitHub or Google.** A popup does the sign-in (PKCE both ways). GitHub: no
  extra permissions, only your public profile is read. Google: only `openid email`, so the
  service learns the account id and a verified email (the owner needs the email to know who
  to approve). Both use the same callback URL. Its last page hands a one-use, 60-second ticket to the site's tab, which only that
  tab can redeem. The session token lives in the tab's memory for an hour. No cookies.
- **Real, aged accounts.** A GitHub account must be 180+ days old (checked against GitHub's exact
  creation time, rounded up to the next whole week, never early) and approved. Default
  `ENROLLMENT=invite`: you approve accounts (`POST /admin/approve`). `open` auto-approves
  aged GitHub accounts up to `DAILY_APPROVALS` a day; that's a weaker guarantee. Google
  doesn't share an account's age, so Google accounts always wait for your approval, in both
  modes. Each release is
  labelled `invite`, `open` or `mixed` from how its own accounts were approved.
- **Each account counts once, ever**, checked and counted in one atomic step inside the
  Durable Object. After that its rank stays unlocked. Deleting the account doesn't reset it:
  a short note (account number, the week it shared, any block) stays for good.
- **A person check on every share.** Cloudflare Turnstile, checked on the server. With no
  `TURNSTILE_SECRET` the service refuses shares. Each solved check is spent in the same step
  as the vote, so one check can't count for two accounts. A retry after a lost reply gets the
  receipt (`already: true`) instead of an error.
- **Bounded influence.** Someone with A approved accounts controls A of the n accounts in a
  cohort. `node compare-service/simulate.mjs` prints the numbers.

## How one person's score stays private

- **Scores never sit next to an account.** A share adds 1 to a few counters for its week and
  is thrown away. The account row keeps only the week number it last shared.
- **Disjoint cohorts.** Unreleased shares from the last 12 closed weeks are pooled. When the
  pool reaches `MIN_N` (200), it's published and those counters are zeroed, so a share is in
  at most one overall release and at most one habit release (shares that wait more than 12
  weeks expire unreleased). The two can come from different cohorts. No two releases of the
  same kind overlap, so they can't be subtracted. Because an account counts once, ever, a
  person's total exposure is up to one overall release plus one habit release, which is
  exactly what the 19% figure below measures. That is per account: one person with several
  approved accounts has more. (Letting an account count again would add up too: two
  overall releases of the same range already give 23.5%.)
- **The habit release's timing gives nothing extra away.** A habit cohort closes once
  `HABIT_MIN` shares are waiting, with or without habits. The number with habits gets its
  own noise (eps 0.1), and the habit ranking is shown only if that noisy number is at least
  `MIN_N` (200), so a ranking is never built from noise alone. The cohort is used up either
  way, so it's never looked at twice. Whether it's shown depends only on the noisy count. The noisy habit counts are still a small clue to whether one
  share had habits; that clue is included in the simulation. Without this design, the
  release timing alone could reveal it, and if that tracks the score the guess rises to about
  32%. With it, every split simulated comes out at about 19% at most.
- **Crash-safe and on time.** A release's counter changes, the new release and the weekly
  mark are one storage transaction. A daily cron (00:15 UTC) cleans up expired keys, in
  pages, on its own marker, and publishes a ready cohort on the first day of each week, even
  if nobody visits. A failed run is simply retried.
- **Noise.** These published counts get two-sided geometric noise: the overall bands (eps
  0.5), each habit's bands (eps 0.075; a habit cohort closes once `HABIT_MIN`, 1,000,
  shares are waiting) and the number of habit shares (eps 0.1). The overall release size, its week,
  its approval label and the next check date are exact. In the worst case (all
  five habits in the same band as the overall score, the attacker knows every other vote),
  the best possible guess of a person's 10-point range is right about 19% of the time on
  average, against 10% for a blind guess.

  **What that figure covers, exactly.** One share from one account, in up to one overall
  release and one habit release. The
  attacker knows every other vote and who took part, but starts with no clue about the
  target's score (all ten ranges equally likely). It is an average over noise draws; some
  draws make the top guess likelier. It does not cover:
  - side knowledge that already narrows the score, including facts the service shows, such as
    the exact size and week of each release, approval labels, or (for the owner) who shared
    when. If an attacker knows the target shared in week A only when scoring low, the exact
    sizes reveal the week, and one ranking then gives about 31%.
  - one person sharing the same range from two approved accounts, seen in two overall
    releases: about 23.5%. Approval is the guard against that, not the noise. In a simulated 200-account cohort with bell-shaped scores, the noise moves the overall rank
by 5 points or less, 95% of the time (compared with the same rank from exact band counts).
- **Rank data only for sharers.** `GET /rank-data` needs a session of an account that has
  shared. The rank is computed in the browser (`docs/app/rank.js`).
- **Public:** only the size and week of the last release, and the next check date.
- **Settings are checked.** Noise can be set stronger than the defaults, never weaker. A
  broken setting stops the service (503) instead of quietly weakening a promise.

## What's stored (Durable Object keys)

| Key | Holds |
|---|---|
| `user:<id>` | id is the GitHub id, or `g:` + the Google id; provider; login (GitHub user name, or Google email), the week it turns 180 days old (GitHub; for Google the joined week), joined week, status, who approved it (you or auto), last share week |
| `cool:<id>` | after you delete an account that shared or was blocked: the week it shared and the block, kept for good |
| `sess:<hash>` / `tick:<hash>` / `state:<id>` | sign-in in progress; expire in 1 h / 60 s / 5 min |
| `human:<hash>` | a spent person check; until the end of the next day |
| `week:<n>` | counters for shares made that week, until released (overall and habit pools separately) |
| `release:overall` / `release:habits` | the latest published releases |
| `checked`, `swept`, `hour`, `approvals:<day>` | bookkeeping numbers |

Never stored: scores next to an account, GitHub or Google tokens, emails of GitHub accounts, IP addresses, account
creation dates, or when anyone shared (only the week). Sign-ins and sessions keep an exact
expiry time until they're deleted; spent person checks keep only a day.
Request logging is off.

**The honest limit.** Durable Object storage keeps 30 days of point-in-time recovery. With
the owner's Cloudflare login, someone could compare storage before and after one share and
see which counters went up for which account. Only the owner can do that; the consent
notice says so.

## Endpoints

| | |
|---|---|
| `GET /auth/start?provider&challenge&origin` | popup: sends you to GitHub (default) or Google (`provider=google`) |
| `GET /auth/callback` | popup: hands the ticket to the site's tab |
| `POST /auth/redeem` | ticket + browser secret -> session |
| `POST /submit` | share once (Bearer session, Turnstile token, the record) |
| `GET /rank-data` | releases, for accounts with an active share |
| `GET /stats` | public: last release size and week, next check |
| `POST /account/delete` | deletes your account row and signs you out everywhere (your past counts stay; they were never stored with the account) |
| `GET /admin/users`, `POST /admin/approve` `{"id", "status"}` | owner only (`ADMIN_TOKEN`); `id` as the user list shows it |

## Set up

1. Create a GitHub OAuth app. Callback URL: `<service URL>/auth/callback`. Put its client
   id in `wrangler.toml`.
1. Create a Google OAuth client (Google Cloud console, type "Web application", scopes
   `openid` and `email`). Authorized redirect URI: `<service URL>/auth/callback`. Put its
   client id in `wrangler.toml` as `GOOGLE_CLIENT_ID`.
2. Create a Turnstile widget for `feloguarin.github.io`.
3. `npx wrangler secret put GITHUB_CLIENT_SECRET`, `GOOGLE_CLIENT_SECRET`, `TURNSTILE_SECRET`, `ADMIN_TOKEN`.
4. `npx wrangler deploy`, then set `COMPARE_URL` and `TURNSTILE_SITEKEY` in
   `docs/app/index.html`.

## Test

```bash
node compare-service/test_worker.mjs     # every property, plus attack simulations
node compare-service/simulate.mjs        # the full simulation numbers as JSON
```

## Still to do before launch

- Legal review of the privacy notice and terms.
- Recruit the first invite cohort (200 people).
