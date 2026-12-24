CREATE TABLE wallets (
    user_id bigint PRIMARY KEY,
    balance_cents bigint NOT NULL DEFAULT 0 CHECK (balance_cents >= 0),
    currency text NOT NULL DEFAULT 'USD' CHECK (currency = 'USD')
);

CREATE TABLE orders (
    id bigint PRIMARY KEY,
    user_id bigint NOT NULL REFERENCES wallets(user_id),
    amount_cents bigint NOT NULL CHECK (amount_cents > 0),
    status text NOT NULL DEFAULT 'CREATED'
        CHECK (status IN ('CREATED', 'PAID', 'CANCELED', 'ISSUED')),
    UNIQUE (user_id, id, amount_cents)
);

CREATE TABLE topups (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id bigint NOT NULL REFERENCES wallets(user_id),
    amount_cents bigint NOT NULL CHECK (amount_cents > 0),
    currency text NOT NULL DEFAULT 'USD' CHECK (currency = 'USD'),
    status text NOT NULL DEFAULT 'PENDING'
        CHECK (status IN ('PENDING', 'SUCCEEDED', 'FAILED')),
    request_key text NOT NULL CHECK (btrim(request_key) <> ''),
    provider_session_id text UNIQUE CHECK (btrim(provider_session_id) <> ''),
    UNIQUE (user_id, request_key),
    UNIQUE (user_id, id, amount_cents)
);

CREATE FUNCTION require_zero_balance() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'wallet must start at zero' USING ERRCODE = '23514';
END;
$$;

CREATE TRIGGER zero_initial_balance BEFORE INSERT ON wallets
    FOR EACH ROW WHEN (NEW.balance_cents <> 0) EXECUTE FUNCTION require_zero_balance();

CREATE FUNCTION reject_amount_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'amount is immutable' USING ERRCODE = '23514';
END;
$$;

CREATE TRIGGER fixed_order_price BEFORE UPDATE ON orders
    FOR EACH ROW WHEN (NEW.amount_cents IS DISTINCT FROM OLD.amount_cents)
    EXECUTE FUNCTION reject_amount_change();
CREATE TRIGGER fixed_topup_amount BEFORE UPDATE ON topups
    FOR EACH ROW WHEN (NEW.amount_cents IS DISTINCT FROM OLD.amount_cents)
    EXECUTE FUNCTION reject_amount_change();

CREATE TABLE ledger_entries (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id bigint NOT NULL,
    kind text NOT NULL,
    delta_cents bigint NOT NULL,
    order_id bigint,
    topup_id uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    -- The magnitude must fit a positive BIGINT, including for purchases.
    amount_cents bigint GENERATED ALWAYS AS (abs(delta_cents)) STORED,
    CHECK (num_nonnulls(order_id, topup_id) = 1),
    CHECK ((kind = 'TOPUP' AND topup_id IS NOT NULL AND delta_cents > 0)
        OR (kind = 'PURCHASE' AND order_id IS NOT NULL AND delta_cents < 0)
        OR (kind = 'REFUND' AND order_id IS NOT NULL AND delta_cents > 0)),
    FOREIGN KEY (user_id, order_id, amount_cents)
        REFERENCES orders(user_id, id, amount_cents),
    FOREIGN KEY (user_id, topup_id, amount_cents)
        REFERENCES topups(user_id, id, amount_cents)
);

CREATE UNIQUE INDEX one_order_effect ON ledger_entries(kind, order_id)
    WHERE order_id IS NOT NULL;
CREATE UNIQUE INDEX one_topup_effect ON ledger_entries(kind, topup_id)
    WHERE topup_id IS NOT NULL;
CREATE INDEX ledger_history ON ledger_entries(user_id, created_at DESC, id DESC);

CREATE TABLE webhook_events (
    provider_event_id text PRIMARY KEY CHECK (btrim(provider_event_id) <> ''),
    provider_session_id text NOT NULL REFERENCES topups(provider_session_id),
    processed_status text NOT NULL CHECK (processed_status IN ('PENDING', 'SUCCEEDED', 'FAILED')),
    processed_at timestamptz NOT NULL DEFAULT now()
);
