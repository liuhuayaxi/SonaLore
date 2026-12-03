CREATE TABLE reader_study_hours (
  user_id TEXT NOT NULL REFERENCES reader_users(id) ON DELETE CASCADE,
  hour_at INTEGER NOT NULL,
  note TEXT NOT NULL,
  opens INTEGER NOT NULL,
  focus_ms INTEGER NOT NULL,
  PRIMARY KEY(user_id, hour_at, note)
) WITHOUT ROWID;

INSERT INTO reader_study_hours(user_id, hour_at, note, opens, focus_ms)
SELECT u.id, CAST(v.at / 3600000 AS INTEGER), v.note,
       SUM(v.kind = 'note_open'), SUM(CASE WHEN v.kind = 'focus' THEN v.value ELSE 0 END)
FROM visitor_events v JOIN reader_users u ON u.stats_visitor = v.visitor
WHERE v.note <> '' AND v.kind IN ('note_open', 'focus')
GROUP BY u.id, CAST(v.at / 3600000 AS INTEGER), v.note;

-- A retried batch uses INSERT OR IGNORE on visitor_events, so each event
-- increments the report once while the original event ID is still retained.
CREATE TRIGGER summarize_reader_study AFTER INSERT ON visitor_events
WHEN NEW.note <> '' AND NEW.kind IN ('note_open', 'focus')
BEGIN
  INSERT INTO reader_study_hours(user_id, hour_at, note, opens, focus_ms)
  SELECT id, CAST(NEW.at / 3600000 AS INTEGER), NEW.note,
         NEW.kind = 'note_open', CASE WHEN NEW.kind = 'focus' THEN NEW.value ELSE 0 END
  FROM reader_users WHERE stats_visitor = NEW.visitor
  ON CONFLICT(user_id, hour_at, note) DO UPDATE SET
    opens = opens + excluded.opens, focus_ms = focus_ms + excluded.focus_ms;
END;

CREATE TABLE mcp_call_log (
  id INTEGER PRIMARY KEY,
  user_id TEXT NOT NULL REFERENCES reader_users(id) ON DELETE CASCADE,
  connection_id TEXT NOT NULL,
  tool TEXT NOT NULL,
  called_at INTEGER NOT NULL,
  succeeded INTEGER NOT NULL CHECK(succeeded IN (0, 1)),
  duration_ms INTEGER NOT NULL
);
CREATE INDEX mcp_call_log_user_time ON mcp_call_log(user_id, called_at DESC, id DESC);
CREATE INDEX mcp_call_log_expiry ON mcp_call_log(called_at);

CREATE TABLE mcp_call_hours (
  user_id TEXT NOT NULL REFERENCES reader_users(id) ON DELETE CASCADE,
  hour_at INTEGER NOT NULL,
  calls INTEGER NOT NULL,
  failures INTEGER NOT NULL,
  PRIMARY KEY(user_id, hour_at)
) WITHOUT ROWID;

CREATE TRIGGER summarize_mcp_calls AFTER INSERT ON mcp_call_log
BEGIN
  INSERT INTO mcp_call_hours(user_id, hour_at, calls, failures)
  VALUES(NEW.user_id, CAST(NEW.called_at / 3600000 AS INTEGER), 1, 1 - NEW.succeeded)
  ON CONFLICT(user_id, hour_at) DO UPDATE SET
    calls = calls + excluded.calls, failures = failures + excluded.failures;
END;
