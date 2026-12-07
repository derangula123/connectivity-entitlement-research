ALTER TABLE quota_partitions
ADD COLUMN IF NOT EXISTS status VARCHAR(20)
NOT NULL DEFAULT 'active'
CHECK (status IN ('pending', 'active', 'failed'));