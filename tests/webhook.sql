DO $$
BEGIN
    IF (SELECT count(*) FROM topups) <> 4 OR
       (SELECT count(*) FROM ledger_entries) <> 3 OR
       (SELECT sum(delta_cents) FROM ledger_entries) IS DISTINCT FROM 2750 OR
       (SELECT balance_cents FROM wallets WHERE user_id=1) IS DISTINCT FROM 2750 OR
       (SELECT balance_cents FROM wallets WHERE user_id=2) IS DISTINCT FROM 0 OR
       (SELECT count(*) FROM webhook_events WHERE provider_event_id LIKE 'evt_parallel_%') <> 4 OR
       EXISTS (
           SELECT t.id FROM topups t LEFT JOIN ledger_entries l ON l.topup_id=t.id
           GROUP BY t.id
           HAVING count(l.id) <> CASE WHEN t.status='SUCCEEDED' THEN 1 ELSE 0 END
               OR coalesce(sum(l.delta_cents),0) <> CASE WHEN t.status='SUCCEEDED' THEN t.amount_cents ELSE 0 END
       )
    THEN RAISE EXCEPTION 'unexpected credit or event count';
    END IF;
END $$;
SELECT status, count(DISTINCT t.id), count(l.id), coalesce(sum(delta_cents),0)
FROM topups t LEFT JOIN ledger_entries l ON l.topup_id=t.id GROUP BY status ORDER BY status;
