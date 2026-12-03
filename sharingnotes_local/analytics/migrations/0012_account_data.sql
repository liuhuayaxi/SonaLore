-- Only supported data kinds can be stored. Removed features have no storage path.
CREATE TABLE reader_items (
  user_id TEXT NOT NULL REFERENCES reader_users(id) ON DELETE CASCADE,
  kind TEXT NOT NULL CHECK(kind IN ('progress','pdf','annotation','conflict','preference')),
  item_key TEXT NOT NULL,
  value TEXT NOT NULL CHECK(json_valid(value)),
  revision INTEGER NOT NULL DEFAULT 1,
  updated_at INTEGER NOT NULL,
  PRIMARY KEY(user_id,kind,item_key),
  CHECK(kind NOT IN ('annotation','conflict') OR
    COALESCE(json_type(value,'$.ciphertext')='text' AND json_extract(value,'$.ciphertext') LIKE 'v1.%',0))
);
CREATE TABLE reader_mutations (
  user_id TEXT NOT NULL REFERENCES reader_users(id) ON DELETE CASCADE,
  mutation_id TEXT NOT NULL,
  token TEXT NOT NULL,
  PRIMARY KEY(user_id,mutation_id)
);
CREATE TABLE reader_study_events (
  user_id TEXT NOT NULL REFERENCES reader_users(id) ON DELETE CASCADE,
  event_id TEXT NOT NULL,
  day TEXT NOT NULL,
  milliseconds INTEGER NOT NULL CHECK(milliseconds>0),
  PRIMARY KEY(user_id,event_id)
);
CREATE TABLE reader_credentials (
  user_id TEXT PRIMARY KEY REFERENCES reader_users(id) ON DELETE CASCADE,
  ai_config TEXT NOT NULL DEFAULT '{}',
  ai_ciphertext TEXT NOT NULL DEFAULT '',
  school_ciphertext TEXT NOT NULL DEFAULT '',
  legacy_ai_ciphertext TEXT NOT NULL DEFAULT '',
  revision INTEGER NOT NULL DEFAULT 0,
  updated_at INTEGER NOT NULL
);
INSERT INTO reader_items(user_id,kind,item_key,value,updated_at)
  SELECT p.user_id,'progress',j.key,j.value,p.updated_at
  FROM reader_preferences p,json_each(p.progress) j
  WHERE length(j.key)=20 AND json_type(j.value)='object';
INSERT INTO reader_study_events(user_id,event_id,day,milliseconds)
  SELECT p.user_id,'legacy:'||j.key,j.key,CAST(j.value AS INTEGER)
  FROM reader_preferences p,json_each(p.study) j WHERE j.value>0;
INSERT INTO reader_credentials(user_id,legacy_ai_ciphertext,updated_at)
  SELECT user_id,ai_ciphertext,updated_at FROM reader_preferences;
DROP TABLE reader_preferences;
