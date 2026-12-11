-- AI Fluency compare service, D1 schema.
-- Apply with:  npx wrangler d1 migrations apply ai-fluency-compare --remote
--
-- What is kept, and why:
--   accounts       one row per sign-in account. `subject` is a keyed hash (HMAC with the
--                  ID_PEPPER secret) of the provider's user id. No email, name or login.
--   contributions  one row per account per month: the rounded record the report shows
--                  before sharing. A new share in the same month replaces the old one.
--   releases       frozen monthly totals, published as open data. Built once a month is over.
--   signins, tickets, sessions   short-lived sign-in bookkeeping, swept daily.

CREATE TABLE accounts (
  id            TEXT PRIMARY KEY,               -- random contributor id
  provider      TEXT NOT NULL CHECK (provider IN ('github', 'google')),
  subject       TEXT NOT NULL,                  -- HMAC(ID_PEPPER, provider:user id)
  joined_month  TEXT NOT NULL,                  -- YYYY-MM, nothing finer
  UNIQUE (provider, subject)
);

CREATE TABLE contributions (
  account_id            TEXT NOT NULL,
  month                 TEXT NOT NULL,          -- YYYY-MM
  scoring_version       TEXT NOT NULL,
  level                 INTEGER NOT NULL CHECK (level BETWEEN 1 AND 5),
  say_what_you_need     INTEGER,                -- 0, 10, ... 90, or NULL (not enough examples)
  plan_first            INTEGER,
  check_last_change     INTEGER,
  exact_fixes           INTEGER,
  rules                 INTEGER,
  saved_steps           INTEGER,
  check_handoffs        INTEGER,
  check_before_sharing  INTEGER,
  PRIMARY KEY (account_id, month)
);
CREATE INDEX contributions_month ON contributions (month, scoring_version);

CREATE TABLE releases (
  month            TEXT NOT NULL,
  scoring_version  TEXT NOT NULL,
  body             TEXT NOT NULL,               -- the published JSON
  PRIMARY KEY (month, scoring_version)
);

CREATE TABLE signins (
  state      TEXT PRIMARY KEY,
  provider   TEXT NOT NULL,
  challenge  TEXT NOT NULL,
  back       TEXT NOT NULL,                     -- the page to return to
  pkce       TEXT NOT NULL,
  exp        INTEGER NOT NULL
);

CREATE TABLE tickets (
  hash        TEXT PRIMARY KEY,
  account_id  TEXT NOT NULL,
  challenge   TEXT NOT NULL,
  exp         INTEGER NOT NULL
);

CREATE TABLE sessions (
  token_hash  TEXT PRIMARY KEY,
  account_id  TEXT NOT NULL,
  exp         INTEGER NOT NULL
);
CREATE INDEX sessions_account ON sessions (account_id);
