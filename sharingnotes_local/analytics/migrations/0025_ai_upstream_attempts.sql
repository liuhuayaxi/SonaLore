-- One row per upstream attempt of a reader AI request. Diagnostic fields only:
-- no question, note text, answer or key is stored. request_id equals
-- site_ai_calls.attempt_id for site requests.
CREATE TABLE ai_upstream_attempts (
  request_id TEXT NOT NULL,
  attempt INTEGER NOT NULL CHECK(attempt>=0),
  kind TEXT NOT NULL CHECK(kind IN ('site','personal')),
  provider_id TEXT NOT NULL DEFAULT '',
  provider_name TEXT NOT NULL DEFAULT '',
  started_at INTEGER NOT NULL,
  duration_ms INTEGER NOT NULL,
  http_status INTEGER NOT NULL DEFAULT 0,
  first_text_ms INTEGER,
  chunks INTEGER NOT NULL DEFAULT 0,
  finished INTEGER NOT NULL DEFAULT 0 CHECK(finished IN (0,1)),
  exit_reason TEXT NOT NULL,
  PRIMARY KEY(request_id,attempt)
);
CREATE INDEX ai_upstream_attempts_recent ON ai_upstream_attempts(started_at);
