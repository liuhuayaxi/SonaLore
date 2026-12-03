CREATE TABLE reader_ai_threads (
  user_id TEXT NOT NULL REFERENCES reader_users(id) ON DELETE CASCADE,
  id TEXT NOT NULL,
  note_id TEXT NOT NULL,
  metadata_ciphertext TEXT NOT NULL CHECK(metadata_ciphertext LIKE 'v1.%'),
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL,
  PRIMARY KEY(user_id,id)
);
CREATE INDEX reader_ai_threads_recent ON reader_ai_threads(user_id,updated_at DESC,id DESC);
CREATE TABLE reader_ai_turns (
  sequence INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id TEXT NOT NULL,
  thread_id TEXT NOT NULL,
  id TEXT NOT NULL,
  question_ciphertext TEXT NOT NULL CHECK(question_ciphertext LIKE 'v1.%'),
  answer_ciphertext TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL CHECK(status IN ('pending','completed','failed','stopped')),
  error_code TEXT NOT NULL DEFAULT '',
  request_token TEXT NOT NULL,
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL,
  UNIQUE(user_id,thread_id,id),
  FOREIGN KEY(user_id,thread_id) REFERENCES reader_ai_threads(user_id,id) ON DELETE CASCADE
);
CREATE INDEX reader_ai_turns_thread ON reader_ai_turns(user_id,thread_id,sequence DESC);
