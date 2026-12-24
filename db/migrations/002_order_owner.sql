CREATE FUNCTION reject_order_transfer() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'order owner is immutable' USING ERRCODE = '23514';
END;
$$;

CREATE TRIGGER fixed_order_owner BEFORE UPDATE ON orders
    FOR EACH ROW WHEN (OLD.user_id IS DISTINCT FROM NEW.user_id)
    EXECUTE FUNCTION reject_order_transfer();
