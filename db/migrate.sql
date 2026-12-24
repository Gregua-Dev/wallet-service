\set ON_ERROR_STOP on
BEGIN;
SELECT pg_advisory_xact_lock(73510482);
CREATE TABLE IF NOT EXISTS schema_migrations (
    version integer PRIMARY KEY,
    applied_at timestamptz NOT NULL DEFAULT now()
);

SELECT NOT EXISTS (SELECT FROM schema_migrations WHERE version = 1) AS apply_wallet \gset
\if :apply_wallet
    \ir migrations/001_wallet.sql
    INSERT INTO schema_migrations(version) VALUES (1);
\endif
SELECT NOT EXISTS (SELECT FROM schema_migrations WHERE version = 2) AS apply_owner \gset
\if :apply_owner
    \ir migrations/002_order_owner.sql
    INSERT INTO schema_migrations(version) VALUES (2);
\endif
SELECT NOT EXISTS (SELECT FROM schema_migrations WHERE version = 3) AS apply_checkout \gset
\if :apply_checkout
    \ir migrations/003_checkout.sql
    INSERT INTO schema_migrations(version) VALUES (3);
\endif
COMMIT;
