-- 099: temporary storage marker on cargo tickets (B44 / D-28). A ticket can be
-- parked somewhere temporarily while its home bin is decided; the marker is
-- advisory only (no stock, ledger or status change), so it lives as two
-- nullable columns next to the put-away location.
--
-- Both columns are either empty or set together, and the reason must carry
-- visible text: an all-blank reason is not a reason.
--
-- Re-running this migration must be safe (IF NOT EXISTS everywhere).

SET lock_timeout = '5s';
SET statement_timeout = '120s';

BEGIN;

ALTER TABLE shipyard_cargo_tickets
    ADD COLUMN IF NOT EXISTS temporary_since TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS temporary_reason VARCHAR(500);

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
          FROM pg_constraint
         WHERE conname = 'shipyard_cargo_ticket_temporary_pair'
           AND conrelid = 'shipyard_cargo_tickets'::regclass
    ) THEN
        ALTER TABLE shipyard_cargo_tickets
            ADD CONSTRAINT shipyard_cargo_ticket_temporary_pair
            CHECK (
                (temporary_since IS NULL AND temporary_reason IS NULL)
                OR (
                    temporary_since IS NOT NULL
                    AND temporary_reason IS NOT NULL
                    AND btrim(temporary_reason) <> ''
                )
            );
    END IF;
END $$;

-- Only marked tickets are ever filtered on; a partial index keeps the rest
-- out of the way.
CREATE INDEX IF NOT EXISTS ix_shipyard_cargo_ticket_temporary
    ON shipyard_cargo_tickets (temporary_since)
    WHERE temporary_since IS NOT NULL;

COMMIT;
