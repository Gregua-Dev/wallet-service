\set ON_ERROR_STOP on
BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY;
SELECT user_id, balance_cents FROM wallets WHERE balance_cents < 0;

SELECT w.user_id, w.balance_cents, coalesce(sum(l.delta_cents), 0) AS ledger_cents
FROM wallets w LEFT JOIN ledger_entries l USING (user_id)
GROUP BY w.user_id
HAVING w.balance_cents <> coalesce(sum(l.delta_cents), 0);

SELECT kind, order_id, topup_id, count(*) AS effects
FROM ledger_entries
GROUP BY kind, order_id, topup_id
HAVING count(*) > 1;
COMMIT;
