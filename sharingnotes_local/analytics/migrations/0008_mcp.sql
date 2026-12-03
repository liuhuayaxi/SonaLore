CREATE TABLE mcp_connections(id TEXT PRIMARY KEY,user_id TEXT NOT NULL REFERENCES reader_users(id),client_id TEXT NOT NULL,client_name TEXT NOT NULL,created_at INTEGER NOT NULL,expires_at INTEGER NOT NULL,revoked_at INTEGER);
CREATE INDEX mcp_connections_user ON mcp_connections(user_id,created_at);
CREATE TABLE mcp_consents(handle_hash TEXT PRIMARY KEY,user_id TEXT NOT NULL,client_id TEXT NOT NULL,client_name TEXT NOT NULL,expires_at INTEGER NOT NULL);
CREATE TABLE mcp_notes(id TEXT PRIMARY KEY,title TEXT NOT NULL,course TEXT NOT NULL,date TEXT NOT NULL,version TEXT NOT NULL,search_meta TEXT NOT NULL);
CREATE TABLE mcp_chunks(note_id TEXT NOT NULL REFERENCES mcp_notes(id) ON DELETE CASCADE,ordinal INTEGER NOT NULL,text TEXT NOT NULL,PRIMARY KEY(note_id,ordinal));
