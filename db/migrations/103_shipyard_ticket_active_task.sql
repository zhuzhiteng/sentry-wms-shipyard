-- 103: one *active* task per ticket (一票一活跃任务, B54 / D-33).
--
-- `uq_shipyard_outbound_task_ticket` made a ticket's task row unique for ever,
-- so a ticket that came back to stock (return to stock, reversal restock) could
-- never be allocated again. D-33 keeps the guard for live work only: a ticket
-- may have any number of finished tasks (REVERSED / RETURNED) but at most one
-- PENDING / OUTBOUND / EXCEPTION task. Returning a ticket also marks its task
-- RETURNED, so the history stays readable and nothing is silently scrapped.
--
-- The same lifetime over-constraint existed one table further down:
-- `uq_shipyard_outbound_confirmation_pallet` allowed a pallet in one outbound
-- confirmation for ever, so re-shipping the returned pallets failed. It is
-- dropped; the primary key (confirmation_id, pallet_id) still forbids scanning
-- the same pallet twice inside one confirmation.
--
-- Re-running this migration must be safe (IF EXISTS / IF NOT EXISTS).

SET lock_timeout = '5s';
SET statement_timeout = '120s';

BEGIN;

DO $$
BEGIN
    ALTER TABLE shipyard_outbound_tasks
        DROP CONSTRAINT IF EXISTS uq_shipyard_outbound_task_ticket;
    ALTER TABLE shipyard_outbound_tasks
        DROP CONSTRAINT IF EXISTS shipyard_outbound_task_status;
    ALTER TABLE shipyard_outbound_tasks
        ADD CONSTRAINT shipyard_outbound_task_status
        CHECK (status IN (
            'PENDING', 'OUTBOUND', 'EXCEPTION', 'REVERSED', 'RETURNED'
        ));
    -- Same over-constraint one table further down: a pallet that shipped, came
    -- back and ships again needs a second confirmation row. Within one
    -- confirmation the primary key (confirmation_id, pallet_id) still holds.
    ALTER TABLE shipyard_outbound_confirmation_pallets
        DROP CONSTRAINT IF EXISTS uq_shipyard_outbound_confirmation_pallet;
END $$;

CREATE UNIQUE INDEX IF NOT EXISTS uq_shipyard_outbound_task_active_ticket
    ON shipyard_outbound_tasks (ticket_id)
    WHERE status IN ('PENDING', 'OUTBOUND', 'EXCEPTION');

COMMIT;
