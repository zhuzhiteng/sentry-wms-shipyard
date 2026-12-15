-- 094: shipyard cycle counts (盘点) sessions and lines.
--
-- A count is raised for one first-level zone: `shipyard_count_lines` snapshots
-- every countable ticket of that zone (IN_STOCK / PARTIAL with stock on hand)
-- and its book quantity (`expected_quantity`). Operators record
-- `counted_quantity` while the session is DRAFT, SUBMIT locks the detail, and
-- APPROVE turns each difference into an ADJUSTMENT stock ledger row (the
-- ledger already allows ADJUSTMENT, so no constraint change is needed here).
-- Cancelling a DRAFT/SUBMITTED session never writes a ledger row.
--
-- Re-running this migration must be safe (IF NOT EXISTS everywhere).

SET lock_timeout = '5s';
SET statement_timeout = '120s';

BEGIN;

CREATE TABLE IF NOT EXISTS shipyard_count_sessions (
    count_id      UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    warehouse_id  INT NOT NULL REFERENCES warehouses(warehouse_id),
    zone_id       INT NOT NULL REFERENCES zones(zone_id),
    status        VARCHAR(16) NOT NULL DEFAULT 'DRAFT',
    note          VARCHAR(500),
    created_by    VARCHAR(100) NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    submitted_by  VARCHAR(100),
    submitted_at  TIMESTAMPTZ,
    resolved_by   VARCHAR(100),
    resolved_at   TIMESTAMPTZ,
    CONSTRAINT shipyard_count_session_status
        CHECK (status IN ('DRAFT', 'SUBMITTED', 'APPROVED', 'CANCELLED')),
    CONSTRAINT shipyard_count_session_submitted
        CHECK (status = 'DRAFT' OR status = 'CANCELLED'
               OR submitted_at IS NOT NULL),
    CONSTRAINT shipyard_count_session_resolved
        CHECK (status IN ('DRAFT', 'SUBMITTED') OR resolved_at IS NOT NULL)
);

CREATE INDEX IF NOT EXISTS ix_shipyard_count_session_warehouse
    ON shipyard_count_sessions (warehouse_id, status, created_at);

CREATE TABLE IF NOT EXISTS shipyard_count_lines (
    line_id                 UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    count_id                UUID NOT NULL
                                REFERENCES shipyard_count_sessions(count_id)
                                ON DELETE CASCADE,
    ticket_id               UUID NOT NULL
                                REFERENCES shipyard_cargo_tickets(ticket_id)
                                ON DELETE RESTRICT,
    bin_id                  INT NOT NULL REFERENCES bins(bin_id),
    location_path_snapshot  VARCHAR(255) NOT NULL,
    expected_quantity       NUMERIC(18,3) NOT NULL,
    counted_quantity        NUMERIC(18,3),
    variance_quantity       NUMERIC(18,3),
    note                    VARCHAR(500),
    CONSTRAINT uq_shipyard_count_line_ticket UNIQUE (count_id, ticket_id),
    CONSTRAINT shipyard_count_line_expected
        CHECK (expected_quantity >= 0)
);

CREATE INDEX IF NOT EXISTS ix_shipyard_count_line_count
    ON shipyard_count_lines (count_id);

-- A count surplus (盘盈) can leave more stock on hand than was ever received;
-- 084's ticket CHECK forbade that and would turn the legitimate D-15
-- adjustment into a 500. The count is the authoritative physical correction,
-- so keep only the non-negative floor (盘亏 still must not go negative).
DO $$
BEGIN
    ALTER TABLE shipyard_cargo_tickets
        DROP CONSTRAINT IF EXISTS shipyard_cargo_ticket_on_hand_quantity;
    ALTER TABLE shipyard_cargo_tickets
        ADD CONSTRAINT shipyard_cargo_ticket_on_hand_quantity
        CHECK (on_hand_quantity >= 0);
END $$;

COMMIT;
