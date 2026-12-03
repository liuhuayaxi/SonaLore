CREATE TABLE reader_ai_early_stops (
  user_id TEXT NOT NULL REFERENCES reader_users(id) ON DELETE CASCADE,
  thread_id TEXT NOT NULL,
  turn_id TEXT NOT NULL,
  expires_at INTEGER NOT NULL,
  PRIMARY KEY(user_id,thread_id,turn_id)
);
CREATE INDEX reader_ai_early_stops_expiry ON reader_ai_early_stops(expires_at);
