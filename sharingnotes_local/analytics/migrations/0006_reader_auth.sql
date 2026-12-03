CREATE TABLE reader_users(id TEXT PRIMARY KEY,username TEXT NOT NULL,name TEXT NOT NULL,can_stats INTEGER NOT NULL DEFAULT 0,is_owner INTEGER NOT NULL DEFAULT 0,created_at INTEGER NOT NULL,last_login INTEGER NOT NULL);
CREATE INDEX reader_users_username ON reader_users(username);
CREATE TABLE reader_sessions(token_hash TEXT PRIMARY KEY,user_id TEXT NOT NULL REFERENCES reader_users(id),expires_at INTEGER NOT NULL);
CREATE INDEX reader_sessions_expires ON reader_sessions(expires_at);
CREATE TABLE reader_login_limits(key TEXT PRIMARY KEY,attempts INTEGER NOT NULL,expires_at INTEGER NOT NULL);
