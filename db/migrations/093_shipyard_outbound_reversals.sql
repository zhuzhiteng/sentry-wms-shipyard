-- 093: outbound reversals (出库撤销) for shipyard whole-ticket turnover.
--
-- A reversal is the operator-facing record created when one outbound task is
-- cancelled on the floor: the task moves OUTBOUND -> REVERSED, the ticket
-- becomes EXCEPTION (待处置) and inventory is *not* touched. The reversal row
-- keeps the reason, who reversed it and the later resolution (restock or
-- return to the customer). Reversing an outbound task is only allowed once
-- per task, hence UNIQUE (task_id).
--
-- The same migration adds the RESTOCK ledger source type (restocking a
-- reversed ticket) and the REVERSED task status. Re-running it must be safe.

SET lock_timeout = '5s';
SET statement_timeout = '120s';

BEGIN;

CREATE TABLE IF NOT EXISTS shipyard_outbound_reversals (
    reversal_id        UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    warehouse_id       INT NOT NULL
                           REFERENCES warehouses(warehouse_id),
    ticket_id          UUID NOT NULL
                           REFERENCES shipyard_cargo_tickets(ticket_id)
                           ON DELETE RESTRICT,
    task_id            UUID NOT NULL
                           REFERENCES shipyard_outbound_tasks(task_id)
                           ON DELETE RESTRICT,
    outbound_order_id  UUID NOT NULL
                           REFERENCES shipyard_outbound_orders(outbound_order_id)
                           ON DELETE RESTRICT,
    reason             VARCHAR(500) NOT NULL,
    reversed_by        VARCHAR(100) NOT NULL,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    status             VARCHAR(16) NOT NULL DEFAULT 'ACTIVE',
    resolved_by        VARCHAR(100),
    resolved_at        TIMESTAMPTZ,
    note               VARCHAR(500),
    CONSTRAINT uq_shipyard_outbound_reversal_task UNIQUE (task_id),
    CONSTRAINT shipyard_outbound_reversal_status
        CHECK (status IN ('ACTIVE', 'RESTOCKED', 'RETURNED')),
    CONSTRAINT shipyard_outbound_reversal_reason
        CHECK (length(btrim(reason)) > 0),
    CONSTRAINT shipyard_outbound_reversal_resolution
        CHECK ((status = 'ACTIVE') = (resolved_at IS NULL))
);

CREATE INDEX IF NOT EXISTS ix_shipyard_outbound_reversal_ticket
    ON shipyard_outbound_reversals (ticket_id, created_at);

CREATE INDEX IF NOT EXISTS ix_shipyard_outbound_reversal_warehouse
    ON shipyard_outbound_reversals (warehouse_id, status, created_at);

-- RESTOCK: a reversed ticket whose stock was put back on the floor. The
-- constraint is dropped first because 084 created it inline with the table.
DO $$
BEGIN
    ALTER TABLE shipyard_stock_ledger
        DROP CONSTRAINT IF EXISTS shipyard_stock_ledger_source_type;
    ALTER TABLE shipyard_stock_ledger
        ADD CONSTRAINT shipyard_stock_ledger_source_type
        CHECK (source_type IN (
            'RECEIPT', 'OUTBOUND', 'ADJUSTMENT', 'RESTOCK'
        ));
END $$;

-- REVERSED: an outbound task whose outbound confirmation was undone.
DO $$
BEGIN
    ALTER TABLE shipyard_outbound_tasks
        DROP CONSTRAINT IF EXISTS shipyard_outbound_task_status;
    ALTER TABLE shipyard_outbound_tasks
        ADD CONSTRAINT shipyard_outbound_task_status
        CHECK (status IN ('PENDING', 'OUTBOUND', 'EXCEPTION', 'REVERSED'));
END $$;

COMMIT;
