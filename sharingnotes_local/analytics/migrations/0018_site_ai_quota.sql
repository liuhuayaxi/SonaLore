CREATE TABLE site_ai_policy (
  id INTEGER PRIMARY KEY CHECK(id=1),
  enabled INTEGER NOT NULL DEFAULT 0 CHECK(enabled IN (0,1)),
  daily_calls INTEGER NOT NULL DEFAULT 5 CHECK(daily_calls>=0),
  daily_tokens INTEGER NOT NULL DEFAULT 100000 CHECK(daily_tokens>=0),
  cooldown_seconds INTEGER NOT NULL DEFAULT 15 CHECK(cooldown_seconds>=0),
  concurrency INTEGER NOT NULL DEFAULT 1 CHECK(concurrency>=1),
  site_calls INTEGER NOT NULL DEFAULT 40 CHECK(site_calls>=0),
  site_tokens INTEGER NOT NULL DEFAULT 800000 CHECK(site_tokens>=0),
  site_concurrency INTEGER NOT NULL DEFAULT 3 CHECK(site_concurrency>=1),
  input_limit INTEGER NOT NULL DEFAULT 24000 CHECK(input_limit>0),
  output_limit INTEGER NOT NULL DEFAULT 2000 CHECK(output_limit>0),
  chat_limit_field TEXT NOT NULL DEFAULT 'auto'
    CHECK(chat_limit_field IN ('auto','max_tokens','max_completion_tokens')),
  revision INTEGER NOT NULL DEFAULT 0,
  pause_reason TEXT NOT NULL DEFAULT ''
);
INSERT INTO site_ai_policy(id) VALUES(1);

CREATE TABLE site_ai_entitlements (
  user_id TEXT PRIMARY KEY REFERENCES reader_users(id) ON DELETE CASCADE,
  paused INTEGER NOT NULL CHECK(paused IN (0,1)),
  daily_calls INTEGER CHECK(daily_calls>=0),
  daily_tokens INTEGER CHECK(daily_tokens>=0),
  cooldown_seconds INTEGER CHECK(cooldown_seconds>=0),
  concurrency INTEGER CHECK(concurrency>=1),
  bonus_day TEXT NOT NULL,
  bonus_calls INTEGER NOT NULL CHECK(bonus_calls>=0),
  bonus_tokens INTEGER NOT NULL CHECK(bonus_tokens>=0),
  revision INTEGER NOT NULL
);

CREATE TABLE site_ai_calls (
  attempt_id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL,
  thread_id TEXT NOT NULL,
  turn_id TEXT NOT NULL,
  day TEXT NOT NULL,
  started_at INTEGER NOT NULL,
  expires_at INTEGER NOT NULL,
  state TEXT NOT NULL CHECK(state IN ('reserved','measured','estimated','released')),
  reserved_tokens INTEGER NOT NULL CHECK(reserved_tokens>0),
  tokens INTEGER NOT NULL CHECK(tokens>=0),
  outcome TEXT NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX site_ai_active_turn ON site_ai_calls(user_id,thread_id,turn_id) WHERE state<>'released';
CREATE INDEX site_ai_calls_day ON site_ai_calls(day,user_id);
CREATE INDEX site_ai_calls_recent ON site_ai_calls(user_id,started_at DESC) WHERE state<>'released';
CREATE INDEX site_ai_calls_inflight ON site_ai_calls(expires_at) WHERE state IN ('reserved','estimated');

CREATE TABLE site_ai_audit (
  id INTEGER PRIMARY KEY,
  actor_id TEXT NOT NULL,
  target_id TEXT,
  kind TEXT NOT NULL,
  at INTEGER NOT NULL,
  details TEXT NOT NULL CHECK(json_valid(details))
);

CREATE TRIGGER site_ai_pause_on_overrun AFTER UPDATE OF state ON site_ai_calls
WHEN NEW.state='measured' AND NEW.tokens>NEW.reserved_tokens
BEGIN
  UPDATE site_ai_policy SET enabled=0, pause_reason='provider_overrun', revision=revision+1 WHERE id=1;
  INSERT INTO site_ai_audit(actor_id,target_id,kind,at,details) VALUES(
    '',NEW.user_id,'provider_overrun',unixepoch()*1000,
    json_object('reserved',NEW.reserved_tokens,'measured',NEW.tokens)
  );
END;
