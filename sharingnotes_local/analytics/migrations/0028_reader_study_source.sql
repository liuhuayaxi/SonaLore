ALTER TABLE reader_study_events ADD COLUMN source TEXT NOT NULL DEFAULT '' CHECK(source IN ('', 'ai'));
