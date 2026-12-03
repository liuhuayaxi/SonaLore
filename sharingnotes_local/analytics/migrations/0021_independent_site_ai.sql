CREATE TABLE site_ai_providers (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  base_url TEXT NOT NULL,
  model TEXT NOT NULL,
  api_type TEXT NOT NULL CHECK(api_type IN ('chat-completions','responses')),
  chat_limit_field TEXT NOT NULL CHECK(chat_limit_field IN ('auto','max_tokens','max_completion_tokens')),
  key_ciphertext TEXT NOT NULL,
  legacy_key_context TEXT NOT NULL DEFAULT '',
  priority INTEGER NOT NULL CHECK(priority BETWEEN 0 AND 999),
  created_at INTEGER NOT NULL
);
CREATE UNIQUE INDEX site_ai_single_primary ON site_ai_providers(priority) WHERE priority=0;
CREATE INDEX site_ai_providers_order ON site_ai_providers(priority,created_at,id);

INSERT INTO site_ai_providers
  (id,name,base_url,model,api_type,chat_limit_field,key_ciphertext,legacy_key_context,priority,created_at)
SELECT id,name,base_url,model,api_type,chat_limit_field,key_ciphertext,owner_id,priority,created_at
FROM site_ai_backups;
