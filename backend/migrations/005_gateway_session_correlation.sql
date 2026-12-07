-- Migration 005: Add gateway session correlation and authorization phase to consumption_transactions
--
-- Preserves all existing records: new columns are nullable.
-- Enables end-to-end tracing between gateway session JSONL entries and DB authorizations.

ALTER TABLE consumption_transactions
ADD COLUMN IF NOT EXISTS session_id UUID,
ADD COLUMN IF NOT EXISTS auth_phase VARCHAR(30) DEFAULT 'payload';

CREATE INDEX IF NOT EXISTS idx_transactions_session_id
    ON consumption_transactions (session_id);
