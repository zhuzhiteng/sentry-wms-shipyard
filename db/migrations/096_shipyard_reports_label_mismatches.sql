-- 096: shipyard label mismatches (错件记录, D-23) and exception-line attribution
-- (厂家 / 船号, D-22 + D-19).
--
-- D-23: a rejected receipt leaves no trace today, so the "错件率" report has no
-- source. Every visit to the "吊牌字段与票货不一致" branch now inserts one row
-- here (best-effort -- the receipt is still rejected exactly as before).
--
-- D-22: exception aging wants the manufacturer, which the 095 lines did not
-- carry; the two columns are backfilled at creation time only.
--
-- Re-running this migration must be safe (IF NOT EXISTS everywhere).

SET lock_timeout = '5s';
SET statement_timeout = '120s';

BEGIN;

ALTER TABLE shipyard_receipt_exception_lines
    ADD COLUMN IF NOT EXISTS manufacturer_name VARCHAR(200),
    ADD COLUMN IF NOT EXISTS ship_no VARCHAR(64);

CREATE TABLE IF NOT EXISTS shipyard_label_mismatches (
    mismatch_id       UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    warehouse_id      INT NOT NULL REFERENCES warehouses(warehouse_id),
    ticket_id         UUID NOT NULL
                          REFERENCES shipyard_cargo_tickets(ticket_id),
    manifest_id       UUID NOT NULL
                          REFERENCES shipyard_inbound_manifests(manifest_id),
    ship_no           VARCHAR(64),
    manufacturer_name VARCHAR(200),
    scanned_fields    JSONB NOT NULL DEFAULT '{}'::jsonb,
    expected_fields   JSONB NOT NULL DEFAULT '{}'::jsonb,
    actor             VARCHAR(100) NOT NULL,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS ix_shipyard_label_mismatch_warehouse
    ON shipyard_label_mismatches (warehouse_id, created_at);

CREATE INDEX IF NOT EXISTS ix_shipyard_label_mismatch_manufacturer
    ON shipyard_label_mismatches (manufacturer_name, created_at);

COMMIT;
