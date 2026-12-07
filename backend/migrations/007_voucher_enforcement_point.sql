ALTER TABLE vouchers
    ADD COLUMN IF NOT EXISTS enforcement_point TEXT;
