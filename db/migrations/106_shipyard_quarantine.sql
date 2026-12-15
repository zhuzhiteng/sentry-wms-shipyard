-- 106: rejected-quantity quarantine / 不合格隔离待检 (B66 / D-37, D-38).
--
-- Stock is ticket-level (one ticket = one material + lot + area + quantity), so
-- the rejected share of an arrival must become its *own* ticket: the good share
-- stays ``IN_STOCK`` and can ship, the bad share becomes ``QUARANTINED`` in a
-- quarantine zone and cannot be allocated. The split follows the D-25 rules
-- (new part_index, split_from_ticket_id, SUM(declared) conserved).
--
-- Why a new status is enough to keep bad stock out of shipping: every
-- allocation candidate query filters ``t.status IN ('IN_STOCK', 'PARTIAL')``,
-- so ``QUARANTINED`` drops out without touching a single allocation query.
--
-- Schema changes:
--
--   1. shipyard_cargo_tickets.status gains 'QUARANTINED';
--   2. two audit columns: when it was quarantined and why. ``quarantined_at``
--      is cleared when quality control passes the ticket back to stock;
--      ``quarantine_reason`` is kept as history in both exits;
--   3. a partial index for the quarantine list. NOTE: cargo tickets carry no
--      warehouse column of their own (the warehouse hangs off the inbound
--      manifest), so the index cannot be ``(warehouse_id, status)``; the list
--      joins bins anyway, so it is keyed by ``assigned_bin_id`` and filtered
--      to quarantined rows only;
--   4. shipyard_receipt_exceptions.resolution gains 'QUARANTINED' (D-37: the
--      fourth disposition next to REPLENISHED / ACCEPTED / RETURNED / ADJUSTED).
--
-- The quarantine split itself also plants one pallet row on the new ticket
-- (see quarantine_service): the bad share is one physical pallet, and the
-- REJECT exit marks it OUTBOUND when it leaves the warehouse.
--
-- Re-running this migration must be safe (IF [NOT] EXISTS / DO blocks).

SET lock_timeout = '5s';
SET statement_timeout = '120s';

BEGIN;

-- 1) the quarantine status --------------------------------------------------

DO $$
BEGIN
    ALTER TABLE shipyard_cargo_tickets
        DROP CONSTRAINT IF EXISTS shipyard_cargo_ticket_status;
    ALTER TABLE shipyard_cargo_tickets
        ADD CONSTRAINT shipyard_cargo_ticket_status
        CHECK (status IN (
            'EXPECTED', 'PARTIAL', 'IN_STOCK', 'ALLOCATED', 'OUTBOUND',
            'CANCELLED', 'EXCEPTION', 'QUARANTINED'
        ));
END $$;

-- 2) when / why it was quarantined -----------------------------------------

ALTER TABLE shipyard_cargo_tickets
    ADD COLUMN IF NOT EXISTS quarantined_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS quarantine_reason VARCHAR(500);

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
         WHERE conname = 'shipyard_cargo_ticket_quarantine_reason'
    ) THEN
        ALTER TABLE shipyard_cargo_tickets
            ADD CONSTRAINT shipyard_cargo_ticket_quarantine_reason
            CHECK (
                quarantine_reason IS NULL
                OR btrim(quarantine_reason) <> ''
            );
    END IF;
END $$;

-- 3) the quarantine list ---------------------------------------------------

CREATE INDEX IF NOT EXISTS ix_shipyard_cargo_ticket_quarantine
    ON shipyard_cargo_tickets (assigned_bin_id, created_at)
    WHERE status = 'QUARANTINED';

-- 4) 差异单处置值：隔离待检 ------------------------------------------------

DO $$
BEGIN
    ALTER TABLE shipyard_receipt_exceptions
        DROP CONSTRAINT IF EXISTS shipyard_receipt_exception_resolution;
    ALTER TABLE shipyard_receipt_exceptions
        ADD CONSTRAINT shipyard_receipt_exception_resolution
        CHECK (resolution IS NULL
               OR resolution IN ('REPLENISHED', 'ACCEPTED', 'RETURNED',
                                 'ADJUSTED', 'QUARANTINED'));
END $$;

COMMENT ON COLUMN shipyard_cargo_tickets.quarantined_at IS
    'D-38：进入隔离的时刻；质检合格回库时清空';
COMMENT ON COLUMN shipyard_cargo_tickets.quarantine_reason IS
    'D-38：不合格原因，两个出口都保留作历史';
COMMENT ON INDEX ix_shipyard_cargo_ticket_quarantine IS
    'D-38：隔离列表（票表无 warehouse_id，按隔离区 bin 走）';

COMMIT;
