-- 098: unload a loaded outbound order (B41 / D-26). Loading used to be a
-- one-way door: shipyard_outbound_loading_confirmations allowed exactly one
-- row per order. Undoing it now means voiding that row (history is kept) so
-- the order can be loaded again, which requires the uniqueness to apply to
-- live rows only.
--
-- Two unique rules become partial indexes over the same columns:
--   * uq_shipyard_outbound_loading_order        (outbound_order_id)
--   * uq_shipyard_outbound_loading_idempotency  (outbound_order_id, idempotency_key)
-- A voided confirmation no longer blocks a new one, neither by order nor by
-- replayed idempotency key.
--
-- Re-running this migration must be safe (IF NOT EXISTS / DROP ... IF EXISTS).

SET lock_timeout = '5s';
SET statement_timeout = '120s';

BEGIN;

ALTER TABLE shipyard_outbound_loading_confirmations
    ADD COLUMN IF NOT EXISTS voided_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS voided_by VARCHAR(100),
    ADD COLUMN IF NOT EXISTS void_reason VARCHAR(500);

-- Dropping the constraint also drops its backing index, so the partial index
-- below can reuse the name. Both DROPs are no-ops on a re-run.
ALTER TABLE shipyard_outbound_loading_confirmations
    DROP CONSTRAINT IF EXISTS uq_shipyard_outbound_loading_order;

ALTER TABLE shipyard_outbound_loading_confirmations
    DROP CONSTRAINT IF EXISTS uq_shipyard_outbound_loading_idempotency;

CREATE UNIQUE INDEX IF NOT EXISTS uq_shipyard_outbound_loading_order
    ON shipyard_outbound_loading_confirmations (outbound_order_id)
    WHERE voided_at IS NULL;

CREATE UNIQUE INDEX IF NOT EXISTS uq_shipyard_outbound_loading_idempotency
    ON shipyard_outbound_loading_confirmations (outbound_order_id, idempotency_key)
    WHERE voided_at IS NULL;

COMMIT;
