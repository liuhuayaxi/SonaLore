-- Sealed sentence embedding of a completed turn, filled lazily on recall.
ALTER TABLE reader_ai_turns ADD COLUMN embedding_ciphertext TEXT NOT NULL DEFAULT '';
