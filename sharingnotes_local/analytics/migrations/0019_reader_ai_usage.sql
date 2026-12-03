-- Personal API usage sent through the reader. Only daily totals are stored.
CREATE TABLE reader_ai_usage_days (
  user_id TEXT NOT NULL REFERENCES reader_users(id) ON DELETE CASCADE,
  day TEXT NOT NULL,
  calls INTEGER NOT NULL DEFAULT 0 CHECK(calls>=0),
  tokens INTEGER NOT NULL DEFAULT 0 CHECK(tokens>=0),
  missing_token_calls INTEGER NOT NULL DEFAULT 0 CHECK(missing_token_calls>=0),
  PRIMARY KEY(user_id,day)
);
CREATE INDEX site_ai_calls_user_day ON site_ai_calls(user_id,day) WHERE state<>'released';
