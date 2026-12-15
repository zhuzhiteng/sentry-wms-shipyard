-- 102: returns to stock (退回入库, B53 / D-27). A loaded outbound order may take
-- a whole ticket back into the warehouse: the ticket becomes IN_STOCK again and
-- one positive RETURN ledger row restores its on_hand_quantity. The outbound
-- order, its loading confirmation, the outbound task and the pallet statuses
-- are deliberately untouched -- the movement is ticket-level only.
--
-- Re-running this migration must be safe (IF NOT EXISTS / DROP ... IF EXISTS).

SET lock_timeout = '5s';
SET statement_timeout = '120s';

BEGIN;

DO $$
BEGIN
    ALTER TABLE shipyard_stock_ledger
        DROP CONSTRAINT IF EXISTS shipyard_stock_ledger_source_type;
    ALTER TABLE shipyard_stock_ledger
        ADD CONSTRAINT shipyard_stock_ledger_source_type
        CHECK (source_type IN (
            'RECEIPT', 'OUTBOUND', 'ADJUSTMENT', 'RESTOCK', 'RETURN'
        ));
END $$;

CREATE TABLE IF NOT EXISTS shipyard_outbound_returns (
    return_id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    warehouse_id       INT NOT NULL REFERENCES warehouses(warehouse_id),
    outbound_order_id  UUID NOT NULL
                           REFERENCES shipyard_outbound_orders(outbound_order_id)
                           ON DELETE RESTRICT,
    ticket_id          UUID NOT NULL
                           REFERENCES shipyard_cargo_tickets(ticket_id)
                           ON DELETE RESTRICT,
    quantity           NUMERIC(18,3) NOT NULL,
    reason             VARCHAR(500) NOT NULL,
    idempotency_key    VARCHAR(128) NOT NULL,
    returned_by        VARCHAR(100) NOT NULL,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    -- One return per ticket per order: a second one is a caller mistake, not a
    -- second movement.
    CONSTRAINT uq_shipyard_outbound_return_ticket
        UNIQUE (outbound_order_id, ticket_id),
    CONSTRAINT uq_shipyard_outbound_return_key
        UNIQUE (outbound_order_id, idempotency_key),
    CONSTRAINT shipyard_outbound_return_quantity CHECK (quantity > 0),
    CONSTRAINT shipyard_outbound_return_reason
        CHECK (length(btrim(reason)) > 0)
);

CREATE INDEX IF NOT EXISTS ix_shipyard_outbound_return_warehouse
    ON shipyard_outbound_returns (warehouse_id, created_at);

COMMIT;
