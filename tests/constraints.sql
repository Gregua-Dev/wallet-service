\set ON_ERROR_STOP on
-- Run only on a fresh demo database. Identity sequences can advance on rollback.
BEGIN;
DO $$
BEGIN
    IF (SELECT count(*) FROM wallets WHERE balance_cents = 0) <> 2
        OR (SELECT count(*) FROM orders WHERE status = 'CREATED') <> 6
        OR EXISTS (SELECT FROM ledger_entries) THEN
        RAISE EXCEPTION 'expected fresh demo seed';
    END IF;
END;
$$;

CREATE FUNCTION pg_temp.expect_error(stmt text, expected text) RETURNS void
LANGUAGE plpgsql AS $$
BEGIN
    EXECUTE stmt;
    RAISE EXCEPTION 'unexpected success: %', stmt;
EXCEPTION WHEN OTHERS THEN
    IF SQLSTATE <> expected THEN RAISE; END IF;
END;
$$;

SELECT pg_temp.expect_error(stmt, code) FROM (VALUES
    ('INSERT INTO wallets VALUES (3, 1)', '23514'),
    ('UPDATE wallets SET balance_cents = -1', '23514'),
    ('UPDATE wallets SET currency = ''EUR''', '23514'),
    ('UPDATE orders SET amount_cents = 1 WHERE id = 101', '23514'),
    ('INSERT INTO orders VALUES (301, 1, 0)', '23514'),
    ('INSERT INTO orders VALUES (302, 1, 9223372036854775808)', '22003'),
    ('INSERT INTO orders VALUES (303, 1, 1, ''PENDING'')', '23514')
) AS cases(stmt, code);

INSERT INTO topups (id, user_id, amount_cents, request_key, provider_session_id)
VALUES ('00000000-0000-0000-0000-000000000001', 1, 8000, 'demo', 'session');
INSERT INTO topups (user_id, amount_cents, request_key)
VALUES (2, 8000, 'demo'), (2, 8000, 'other');
INSERT INTO webhook_events VALUES ('event', 'session', 'SUCCEEDED');

SELECT pg_temp.expect_error($$INSERT INTO topups(user_id, amount_cents, request_key)
    VALUES (1, 20, 'demo')$$, '23505');
SELECT pg_temp.expect_error($$UPDATE topups SET provider_session_id = 'session'
    WHERE user_id = 2$$, '23505');
SELECT pg_temp.expect_error($$INSERT INTO webhook_events VALUES ('event', 'session', 'FAILED')$$, '23505');

INSERT INTO ledger_entries(user_id, kind, delta_cents, order_id, topup_id)
VALUES (1, 'TOPUP', 8000, NULL, '00000000-0000-0000-0000-000000000001'),
       (1, 'PURCHASE', -8000, 101, NULL),
       (1, 'REFUND', 8000, 101, NULL);

SELECT pg_temp.expect_error(
    'INSERT INTO ledger_entries(user_id, kind, delta_cents, order_id, topup_id) VALUES ' || tuple, code)
FROM (VALUES
    ($$(1,'PURCHASE',-8000,101,NULL)$$, '23505'),
    ($$(1,'REFUND',8000,101,NULL)$$, '23505'),
    ($$(1,'TOPUP',8000,NULL,'00000000-0000-0000-0000-000000000001')$$, '23505'),
    ($$(1,'REFUND',-8000,102,NULL)$$, '23514'),
    ($$(1,'PURCHASE',8000,102,NULL)$$, '23514'),
    ($$(1,'TOPUP',8000,102,NULL)$$, '23514'),
    ($$(1,'PURCHASE',-8000,NULL,NULL)$$, '23514'),
    ($$(1,'REFUND',8000,102,'00000000-0000-0000-0000-000000000001')$$, '23514'),
    ($$(2,'PURCHASE',-8000,102,NULL)$$, '23503'),
    ($$(1,'PURCHASE',-1,102,NULL)$$, '23503'),
    ($$(1,'PURCHASE',-9223372036854775808,102,NULL)$$, '22003')
) AS cases(tuple, code);
ROLLBACK;
