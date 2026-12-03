-- In-place annotations: one personal annotation per AI thread, anchored to a
-- sentence or block of a published note. Quote, context and summary are
-- encrypted with the reader credential key; questions and answers stay in
-- reader_ai_turns. Anchor state ("can it be located") and resolved state
-- ("has the reader understood it") are independent.
ALTER TABLE reader_ai_threads ADD COLUMN kind TEXT NOT NULL DEFAULT 'chat' CHECK(kind IN ('chat','annotation'));
-- Per-answer metadata (verified sources, self-test payload), encrypted.
ALTER TABLE reader_ai_turns ADD COLUMN meta_ciphertext TEXT NOT NULL DEFAULT '';
CREATE TABLE reader_annotations (
  user_id TEXT NOT NULL REFERENCES reader_users(id) ON DELETE CASCADE,
  id TEXT NOT NULL,
  note_id TEXT NOT NULL,
  thread_id TEXT NOT NULL,
  anchor_ciphertext TEXT NOT NULL CHECK(anchor_ciphertext LIKE 'v1.%'),
  summary_ciphertext TEXT NOT NULL DEFAULT '',
  note_version TEXT NOT NULL,
  anchor_state TEXT NOT NULL DEFAULT 'anchored' CHECK(anchor_state IN ('anchored','orphaned')),
  resolved INTEGER NOT NULL DEFAULT 0 CHECK(resolved IN (0,1)),
  origin TEXT NOT NULL DEFAULT 'web' CHECK(origin IN ('web','mcp')),
  request_id TEXT NOT NULL,
  revision INTEGER NOT NULL DEFAULT 1,
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL,
  PRIMARY KEY(user_id,id),
  UNIQUE(user_id,thread_id),
  UNIQUE(user_id,request_id),
  FOREIGN KEY(user_id,thread_id) REFERENCES reader_ai_threads(user_id,id) ON DELETE CASCADE
);
CREATE INDEX reader_annotations_note ON reader_annotations(user_id,note_id,created_at);
CREATE INDEX reader_annotations_open ON reader_annotations(user_id,resolved,updated_at DESC);
-- A selection the reader explicitly shared with an external AI. Short-lived,
-- one row per browser tab.
CREATE TABLE reader_reading_contexts (
  user_id TEXT NOT NULL REFERENCES reader_users(id) ON DELETE CASCADE,
  tab_id TEXT NOT NULL,
  label TEXT NOT NULL,
  note_id TEXT NOT NULL,
  payload_ciphertext TEXT NOT NULL CHECK(payload_ciphertext LIKE 'v1.%'),
  created_at INTEGER NOT NULL,
  expires_at INTEGER NOT NULL,
  PRIMARY KEY(user_id,tab_id)
);
CREATE INDEX reader_reading_contexts_recent ON reader_reading_contexts(user_id,expires_at DESC);
-- Granted OAuth scopes per MCP connection, shown on the connections page.
ALTER TABLE mcp_connections ADD COLUMN scopes TEXT NOT NULL DEFAULT 'notes:read';
