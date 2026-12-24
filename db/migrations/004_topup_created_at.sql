-- Legacy sessions have no reliable creation time.
ALTER TABLE topups ADD COLUMN created_at timestamptz;
ALTER TABLE topups ALTER COLUMN created_at SET DEFAULT clock_timestamp();
