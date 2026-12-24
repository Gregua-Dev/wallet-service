ALTER TABLE topups ADD COLUMN checkout_url text CHECK (btrim(checkout_url) <> '');
