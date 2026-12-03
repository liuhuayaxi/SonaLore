CREATE TABLE site_ai_backups (
  id TEXT PRIMARY KEY,
  owner_id TEXT NOT NULL REFERENCES reader_users(id) ON DELETE CASCADE,
  name TEXT NOT NULL,
  base_url TEXT NOT NULL,
  model TEXT NOT NULL,
  api_type TEXT NOT NULL CHECK(api_type IN ('chat-completions','responses')),
  chat_limit_field TEXT NOT NULL CHECK(chat_limit_field IN ('auto','max_tokens','max_completion_tokens')),
  key_ciphertext TEXT NOT NULL,
  priority INTEGER NOT NULL CHECK(priority BETWEEN 1 AND 999),
  created_at INTEGER NOT NULL
);
CREATE INDEX site_ai_backups_order ON site_ai_backups(owner_id,priority,created_at,id);

ALTER TABLE site_ai_calls ADD COLUMN failover INTEGER NOT NULL DEFAULT 0 CHECK(failover IN (0,1));
DROP INDEX site_ai_calls_inflight;
CREATE INDEX site_ai_calls_inflight ON site_ai_calls(expires_at) WHERE state<>'released' AND expires_at>0;
