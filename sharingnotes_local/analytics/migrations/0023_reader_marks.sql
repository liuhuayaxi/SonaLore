-- Personal notes and highlights use the same encrypted, account-owned anchors.
ALTER TABLE reader_annotations ADD COLUMN entry_kind TEXT NOT NULL DEFAULT 'annotation' CHECK(entry_kind IN ('annotation','note','highlight'));
