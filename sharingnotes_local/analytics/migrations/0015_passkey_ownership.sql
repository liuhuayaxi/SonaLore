-- Existing credentials have no attributable owner. Keep their records for
-- audit while permitting only newly registered, owner-bound credentials.
ALTER TABLE passkeys ADD COLUMN user_id TEXT REFERENCES reader_users(id);
ALTER TABLE auth_challenges ADD COLUMN user_id TEXT REFERENCES reader_users(id);
CREATE INDEX passkeys_user_id ON passkeys(user_id);
