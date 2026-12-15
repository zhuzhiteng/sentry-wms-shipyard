-- 092: cargo ticket bin moves (区域改派) for shipyard inventory.
--
-- A move records that the put-away location of an in-stock ticket was
-- changed on the floor. The ticket keeps its quantities and status, no
-- stock ledger row is written, and pallets / outbound task snapshots are
-- untouched: the move table is the append-only trail of from/to locations
-- plus the operator's reason. Re-running this migration must be safe.

SET lock_timeout = '5s';
SET statement_timeout = '120s';

BEGIN;

CREATE TABLE IF NOT EXISTS shipyard_ticket_moves (
    move_id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    warehouse_id       INT NOT NULL
                           REFERENCES warehouses(warehouse_id),
    ticket_id          UUID NOT NULL
                           REFERENCES shipyard_cargo_tickets(ticket_id)
                           ON DELETE RESTRICT,
    from_bin_id        INT,
    to_bin_id          INT NOT NULL REFERENCES bins(bin_id),
    from_location_path VARCHAR(255),
    to_location_path   VARCHAR(255) NOT NULL,
    reason             VARCHAR(500) NOT NULL,
    moved_by           VARCHAR(100) NOT NULL,
    moved_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT shipyard_ticket_move_reason
        CHECK (length(btrim(reason)) > 0),
    CONSTRAINT shipyard_ticket_move_distinct_bins
        CHECK (from_bin_id IS NULL OR from_bin_id <> to_bin_id)
);

CREATE INDEX IF NOT EXISTS ix_shipyard_ticket_move_ticket
    ON shipyard_ticket_moves (ticket_id, moved_at);

CREATE INDEX IF NOT EXISTS ix_shipyard_ticket_move_warehouse
    ON shipyard_ticket_moves (warehouse_id, moved_at);

COMMIT;
