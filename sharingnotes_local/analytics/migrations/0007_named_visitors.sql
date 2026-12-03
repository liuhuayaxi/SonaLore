ALTER TABLE reader_users ADD COLUMN stats_visitor TEXT;
CREATE UNIQUE INDEX reader_users_stats_visitor ON reader_users(stats_visitor) WHERE stats_visitor IS NOT NULL;
