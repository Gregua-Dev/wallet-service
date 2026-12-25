TRUNCATE wallets CASCADE;
INSERT INTO wallets(user_id) VALUES (1),(2);
WITH credits AS (
    INSERT INTO topups(user_id,request_key,amount_cents,status)
    VALUES (1,'seed',10000000,'SUCCEEDED'),(2,'seed',10000000,'SUCCEEDED')
    RETURNING id,user_id,amount_cents
)
INSERT INTO ledger_entries(user_id,kind,delta_cents,topup_id)
SELECT user_id,'TOPUP',amount_cents,id FROM credits;
UPDATE wallets SET balance_cents=10000000;
INSERT INTO orders(id,user_id,amount_cents)
SELECT i, 1 + (i-1)%2, 100 FROM generate_series(1, %s::int) i;
