\set ON_ERROR_STOP on
BEGIN;
DO $$
BEGIN
    IF EXISTS (SELECT FROM ledger_entries) OR EXISTS (SELECT FROM topups)
       OR EXISTS (SELECT FROM orders WHERE status <> 'CREATED')
       OR EXISTS (SELECT FROM wallets WHERE balance_cents <> 0) THEN
        RAISE EXCEPTION 'fixture requires an empty demo database';
    END IF;
END;
$$;

WITH funds AS (
    INSERT INTO topups(user_id, amount_cents, status, request_key)
    VALUES (1, 10000, 'SUCCEEDED', 'test-funds'), (2, 10000, 'SUCCEEDED', 'test-funds')
    RETURNING id, user_id, amount_cents
), credits AS (
    INSERT INTO ledger_entries(user_id, kind, delta_cents, topup_id)
    SELECT user_id, 'TOPUP', amount_cents, id FROM funds
    RETURNING user_id, delta_cents
)
UPDATE wallets w SET balance_cents = c.delta_cents FROM credits c WHERE w.user_id = c.user_id;
COMMIT;
