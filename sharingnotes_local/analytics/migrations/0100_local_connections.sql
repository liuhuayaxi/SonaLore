CREATE TABLE local_connection_tokens (
  connection_id TEXT PRIMARY KEY REFERENCES mcp_connections(id) ON DELETE CASCADE,
  token_hash TEXT NOT NULL UNIQUE
);
