\set ON_ERROR_STOP on
BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY;

DO $audit$
DECLARE
    problem text;
    violations bigint := 0;
BEGIN
    FOR problem IN
        WITH balances AS (
            SELECT w.user_id, balance_cents, coalesce(sum(delta_cents), 0) AS ledger_cents
            FROM wallets w LEFT JOIN ledger_entries USING (user_id)
            GROUP BY w.user_id
        ), order_effects AS (
            SELECT o.user_id, o.id, o.status,
                   count(*) FILTER (WHERE kind = 'PURCHASE') AS purchases,
                   count(*) FILTER (WHERE kind = 'REFUND') AS refunds
            FROM orders o LEFT JOIN ledger_entries l ON l.order_id = o.id
            GROUP BY o.id
        ), topup_effects AS (
            SELECT t.user_id, t.id, t.status, count(l.id) AS credits
            FROM topups t LEFT JOIN ledger_entries l ON l.topup_id = t.id AND l.kind = 'TOPUP'
            GROUP BY t.id
        )
        SELECT format('negative balance: user_id=%s balance_cents=%s', user_id, balance_cents)
        FROM balances WHERE balance_cents < 0
        UNION ALL
        SELECT format('balance mismatch: user_id=%s balance_cents=%s ledger_cents=%s',
                      user_id, balance_cents, ledger_cents)
        FROM balances WHERE balance_cents <> ledger_cents
        UNION ALL
        SELECT format('duplicate effect: kind=%s source_id=%s count=%s',
                      kind, coalesce(order_id::text, topup_id::text), count(*))
        FROM ledger_entries
        GROUP BY kind, order_id, topup_id
        HAVING count(*) > 1
        UNION ALL
        SELECT format('user_id=%s order_id=%s status=%s PURCHASE=%s REFUND=%s expected=%s/%s',
                      user_id, id, status, purchases, refunds,
                      (status <> 'CREATED')::int, (status = 'CANCELED')::int)
        FROM order_effects
        WHERE purchases <> (status <> 'CREATED')::int OR refunds <> (status = 'CANCELED')::int
        UNION ALL
        SELECT format('user_id=%s topup_id=%s status=%s TOPUP=%s expected=%s',
                      user_id, id, status, credits, (status = 'SUCCEEDED')::int)
        FROM topup_effects
        WHERE credits <> (status = 'SUCCEEDED')::int
    LOOP
        RAISE WARNING '%', problem;
        violations := violations + 1;
    END LOOP;

    IF violations > 0 THEN
        RAISE EXCEPTION 'Wallet audit failed: % violation(s)', violations;
    END IF;
END
$audit$;
COMMIT;
