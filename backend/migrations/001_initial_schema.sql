CREATE TABLE IF NOT EXISTS experiments (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    experiment_name VARCHAR(200) NOT NULL,
    mechanism VARCHAR(40) NOT NULL
        CHECK (mechanism IN (
            'centralized',
            'exclusive_partition',
            'voucher'
        )),
    configuration JSONB NOT NULL DEFAULT '{}'::jsonb,
    random_seed BIGINT,
    status VARCHAR(20) NOT NULL DEFAULT 'created'
        CHECK (status IN (
            'created',
            'running',
            'completed',
            'failed'
        )),
    started_at TIMESTAMPTZ,
    completed_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK (
        completed_at IS NULL
        OR started_at IS NULL
        OR completed_at >= started_at
    )
);

CREATE TABLE IF NOT EXISTS quota_accounts (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    owner_id VARCHAR(100) NOT NULL UNIQUE,
    total_quota_bytes BIGINT NOT NULL CHECK (total_quota_bytes >= 0),
    available_quota_bytes BIGINT NOT NULL CHECK (available_quota_bytes >= 0),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK (available_quota_bytes <= total_quota_bytes)
);

CREATE TABLE IF NOT EXISTS delegations (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    delegation_ref UUID NOT NULL UNIQUE,
    delegator_id VARCHAR(100) NOT NULL,
    delegatee_id VARCHAR(100) NOT NULL,
    allocated_quota_bytes BIGINT NOT NULL
        CHECK (allocated_quota_bytes > 0),
    consumed_quota_bytes BIGINT NOT NULL DEFAULT 0
        CHECK (consumed_quota_bytes >= 0),
    status VARCHAR(20) NOT NULL DEFAULT 'active'
        CHECK (status IN (
            'active',
            'revocation_pending',
            'revoked',
            'expired'
        )),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    expires_at TIMESTAMPTZ NOT NULL,
    revoked_at TIMESTAMPTZ,
    CHECK (delegator_id <> delegatee_id),
    CHECK (consumed_quota_bytes <= allocated_quota_bytes)
);

CREATE INDEX IF NOT EXISTS idx_delegations_delegatee_status
    ON delegations (delegatee_id, status);

CREATE INDEX IF NOT EXISTS idx_delegations_expiry
    ON delegations (expires_at);

CREATE TABLE IF NOT EXISTS vouchers (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    voucher_ref UUID NOT NULL UNIQUE,
    delegation_id BIGINT NOT NULL REFERENCES delegations(id),
    value_bytes BIGINT NOT NULL CHECK (value_bytes > 0),
    redeemed_bytes BIGINT NOT NULL DEFAULT 0
        CHECK (redeemed_bytes >= 0),
    status VARCHAR(20) NOT NULL DEFAULT 'issued'
        CHECK (status IN (
            'issued',
            'partially_redeemed',
            'redeemed',
            'expired',
            'revoked'
        )),
    issued_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    expires_at TIMESTAMPTZ NOT NULL,
    CHECK (redeemed_bytes <= value_bytes)
);

CREATE INDEX IF NOT EXISTS idx_vouchers_delegation
    ON vouchers (delegation_id);

CREATE TABLE IF NOT EXISTS consumption_transactions (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    transaction_ref UUID NOT NULL UNIQUE,
    experiment_id BIGINT REFERENCES experiments(id),
    delegation_id BIGINT NOT NULL REFERENCES delegations(id),
    voucher_id BIGINT REFERENCES vouchers(id),
    enforcement_point VARCHAR(100) NOT NULL,
    requested_bytes BIGINT NOT NULL CHECK (requested_bytes > 0),
    authorized_bytes BIGINT NOT NULL DEFAULT 0
        CHECK (authorized_bytes >= 0),
    measured_bytes BIGINT CHECK (measured_bytes >= 0),
    outcome VARCHAR(30) NOT NULL
        CHECK (outcome IN (
            'approved',
            'partially_approved',
            'rejected',
            'failed'
        )),
    request_started_at TIMESTAMPTZ NOT NULL,
    authorization_completed_at TIMESTAMPTZ,
    latency_ms DOUBLE PRECISION CHECK (latency_ms >= 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK (authorized_bytes <= requested_bytes)
);

CREATE INDEX IF NOT EXISTS idx_transactions_experiment
    ON consumption_transactions (experiment_id);

CREATE INDEX IF NOT EXISTS idx_transactions_delegation
    ON consumption_transactions (delegation_id);

CREATE INDEX IF NOT EXISTS idx_transactions_enforcement_point
    ON consumption_transactions (enforcement_point);

CREATE TABLE IF NOT EXISTS audit_events (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    experiment_id BIGINT REFERENCES experiments(id),
    delegation_id BIGINT REFERENCES delegations(id),
    event_type VARCHAR(60) NOT NULL,
    actor_id VARCHAR(100),
    enforcement_point VARCHAR(100),
    details JSONB NOT NULL DEFAULT '{}'::jsonb,
    occurred_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_audit_events_experiment_time
    ON audit_events (experiment_id, occurred_at);

CREATE TABLE IF NOT EXISTS coordination_messages (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    experiment_id BIGINT NOT NULL REFERENCES experiments(id),
    mechanism VARCHAR(40) NOT NULL
        CHECK (mechanism IN (
            'centralized',
            'exclusive_partition',
            'voucher'
        )),
    source_component VARCHAR(100) NOT NULL,
    destination_component VARCHAR(100) NOT NULL,
    message_type VARCHAR(60) NOT NULL,
    payload_bytes BIGINT CHECK (payload_bytes >= 0),
    duration_ms DOUBLE PRECISION CHECK (duration_ms >= 0),
    occurred_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_coordination_experiment
    ON coordination_messages (experiment_id);

CREATE TABLE IF NOT EXISTS revocation_events (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    experiment_id BIGINT REFERENCES experiments(id),
    delegation_id BIGINT NOT NULL REFERENCES delegations(id),
    requested_at TIMESTAMPTZ NOT NULL,
    processed_at TIMESTAMPTZ,
    last_authorization_at TIMESTAMPTZ,
    propagation_delay_ms DOUBLE PRECISION
        CHECK (propagation_delay_ms >= 0),
    additional_authorized_bytes BIGINT NOT NULL DEFAULT 0
        CHECK (additional_authorized_bytes >= 0),
    details JSONB NOT NULL DEFAULT '{}'::jsonb
);

CREATE TABLE IF NOT EXISTS reconciliation_runs (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    experiment_id BIGINT REFERENCES experiments(id),
    started_at TIMESTAMPTZ NOT NULL,
    completed_at TIMESTAMPTZ,
    records_examined BIGINT NOT NULL DEFAULT 0
        CHECK (records_examined >= 0),
    duplicate_vouchers_detected BIGINT NOT NULL DEFAULT 0
        CHECK (duplicate_vouchers_detected >= 0),
    overshoot_bytes BIGINT NOT NULL DEFAULT 0
        CHECK (overshoot_bytes >= 0),
    status VARCHAR(20) NOT NULL DEFAULT 'running'
        CHECK (status IN ('running', 'completed', 'failed')),
    details JSONB NOT NULL DEFAULT '{}'::jsonb
);

CREATE INDEX IF NOT EXISTS idx_reconciliation_experiment
    ON reconciliation_runs (experiment_id, started_at);


