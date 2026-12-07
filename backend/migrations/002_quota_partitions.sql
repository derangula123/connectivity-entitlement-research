CREATE TABLE quota_partitions (
    id BIGSERIAL PRIMARY KEY,

    delegation_id BIGINT NOT NULL
        REFERENCES delegations(id) ON DELETE RESTRICT,

    enforcement_point VARCHAR(100) NOT NULL,

    allocated_quota_bytes BIGINT NOT NULL
        CHECK (allocated_quota_bytes > 0),

    consumed_quota_bytes BIGINT NOT NULL DEFAULT 0
        CHECK (consumed_quota_bytes >= 0),

    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,

    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,

    CONSTRAINT quota_partition_unique_point
        UNIQUE (delegation_id, enforcement_point),

    CONSTRAINT quota_partition_consumption_limit
        CHECK (consumed_quota_bytes <= allocated_quota_bytes)
);

CREATE INDEX idx_quota_partitions_delegation
    ON quota_partitions(delegation_id);
