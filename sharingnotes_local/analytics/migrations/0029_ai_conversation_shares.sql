CREATE TABLE reader_ai_shares (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL,
  thread_id TEXT NOT NULL,
  key_ciphertext TEXT NOT NULL,
  snapshot_ciphertext TEXT NOT NULL,
  UNIQUE(user_id, thread_id),
  FOREIGN KEY(user_id, thread_id) REFERENCES reader_ai_threads(user_id, id) ON DELETE CASCADE
);
