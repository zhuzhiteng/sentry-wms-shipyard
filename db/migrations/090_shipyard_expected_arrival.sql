-- 090: expected arrival date for shipyard inbound manifests.
--
-- The arrival date is entered by the operator when a manifest is imported so
-- the miniprogram can show how overdue a pending cargo ticket is. Historical
-- manifests may legitimately carry a past date, so no ordering rule applies.
-- Re-running this migration must be safe.

SET lock_timeout = '5s';
SET statement_timeout = '120s';

BEGIN;

ALTER TABLE shipyard_inbound_manifests
    ADD COLUMN IF NOT EXISTS expected_arrival_date DATE;

CREATE INDEX IF NOT EXISTS ix_shipyard_inbound_manifest_arrival
    ON shipyard_inbound_manifests (warehouse_id, expected_arrival_date);

COMMIT;
