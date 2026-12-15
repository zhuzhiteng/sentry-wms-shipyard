-- 097: ticket splits (D-25). One inbound line may now own several cargo
-- tickets: when the assigned bin cannot hold every pallet of a receipt, the
-- extra pallets become a new ticket with its own bin and a split record, and
-- the source ticket keeps only what stays behind.
--
-- The old "one ticket per inbound line" unique constraint is replaced by
-- (inbound_line_id, part_index); part_index starts at 1 for the original
-- ticket and increases per split.
--
-- Re-running this migration must be safe (IF NOT EXISTS / constraint probes).

SET lock_timeout = '5s';
SET statement_timeout = '120s';

BEGIN;

ALTER TABLE shipyard_cargo_tickets
    DROP CONSTRAINT IF EXISTS uq_shipyard_cargo_ticket_line;

ALTER TABLE shipyard_cargo_tickets
    ADD COLUMN IF NOT EXISTS part_index INT NOT NULL DEFAULT 1,
    ADD COLUMN IF NOT EXISTS split_from_ticket_id UUID
        REFERENCES shipyard_cargo_tickets(ticket_id);

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
          FROM pg_constraint
         WHERE conname = 'uq_shipyard_cargo_ticket_line_part'
           AND conrelid = 'shipyard_cargo_tickets'::regclass
    ) THEN
        ALTER TABLE shipyard_cargo_tickets
            ADD CONSTRAINT uq_shipyard_cargo_ticket_line_part
            UNIQUE (inbound_line_id, part_index);
    END IF;
END $$;

CREATE TABLE IF NOT EXISTS shipyard_ticket_splits (
    split_id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    warehouse_id         INT NOT NULL REFERENCES warehouses(warehouse_id),
    source_ticket_id     UUID NOT NULL
                             REFERENCES shipyard_cargo_tickets(ticket_id),
    new_ticket_id        UUID NOT NULL
                             REFERENCES shipyard_cargo_tickets(ticket_id),
    quantity             NUMERIC(18,3) NOT NULL,
    pallet_count         INT NOT NULL,
    source_balance_after NUMERIC(18,3) NOT NULL,
    reason               VARCHAR(500) NOT NULL,
    split_by             VARCHAR(100) NOT NULL,
    split_at             TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_shipyard_ticket_split_new UNIQUE (new_ticket_id),
    CONSTRAINT shipyard_ticket_split_quantity CHECK (quantity > 0),
    CONSTRAINT shipyard_ticket_split_pallets CHECK (pallet_count > 0),
    CONSTRAINT shipyard_ticket_split_balance CHECK (source_balance_after > 0)
);

CREATE INDEX IF NOT EXISTS ix_shipyard_ticket_split_source
    ON shipyard_ticket_splits (source_ticket_id, split_at);

CREATE INDEX IF NOT EXISTS ix_shipyard_ticket_split_warehouse
    ON shipyard_ticket_splits (warehouse_id, split_at);

COMMIT;
