\set ON_ERROR_STOP on
BEGIN;
INSERT INTO wallets(user_id) VALUES (1), (2)
ON CONFLICT (user_id) DO NOTHING;

INSERT INTO orders(id, user_id, amount_cents) VALUES
    (101, 1, 8000), (102, 1, 8000), (103, 1, 2000),
    (201, 2, 8000), (202, 2, 8000), (203, 2, 2000)
ON CONFLICT (id) DO NOTHING;
COMMIT;
