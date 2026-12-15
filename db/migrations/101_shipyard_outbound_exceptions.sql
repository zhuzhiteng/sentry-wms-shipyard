-- 101: exception outbound (异常出库, B49 / D-31). A pallet whose label is lost or
-- damaged cannot be scanned, so a SHIPYARD_MANAGER may release those pallets
-- with three photos (physical PALLET, AREA and an EXCEPTION note) and a reason.
-- Normal pallets and exception pallets together must cover the whole ticket;
-- stock is still depleted once for the whole ticket through the existing path.
--
-- The three photo columns are NOT NULL on purpose: "release without physical
-- evidence" must be impossible, not merely discouraged (D-31).
--
-- Re-running this migration must be safe (IF NOT EXISTS / DROP ... IF EXISTS).

SET lock_timeout = '5s';
SET statement_timeout = '120s';

BEGIN;

DO $$
BEGIN
    ALTER TABLE shipyard_photos
        DROP CONSTRAINT IF EXISTS shipyard_photo_kind;
    ALTER TABLE shipyard_photos
        ADD CONSTRAINT shipyard_photo_kind
        CHECK (photo_kind IN (
            'PALLET', 'GROUP', 'AREA', 'DIFFERENCE', 'LOADING', 'EXCEPTION'
        ));
END $$;

CREATE TABLE IF NOT EXISTS shipyard_outbound_exception_pallets (
    exception_id      UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    confirmation_id   UUID NOT NULL
                          REFERENCES shipyard_outbound_confirmations(confirmation_id)
                          ON DELETE CASCADE,
    warehouse_id      INT NOT NULL REFERENCES warehouses(warehouse_id),
    ticket_id         UUID NOT NULL
                          REFERENCES shipyard_cargo_tickets(ticket_id)
                          ON DELETE RESTRICT,
    pallet_id         UUID NOT NULL
                          REFERENCES shipyard_pallet_units(pallet_id)
                          ON DELETE RESTRICT,
    tag_suffix        VARCHAR(32) NOT NULL,
    reason            VARCHAR(500) NOT NULL,
    physical_photo_id UUID NOT NULL
                          REFERENCES shipyard_photos(photo_id)
                          ON DELETE RESTRICT,
    area_photo_id     UUID NOT NULL
                          REFERENCES shipyard_photos(photo_id)
                          ON DELETE RESTRICT,
    note_photo_id     UUID NOT NULL
                          REFERENCES shipyard_photos(photo_id)
                          ON DELETE RESTRICT,
    created_by        VARCHAR(100) NOT NULL,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_shipyard_outbound_exception_pallet
        UNIQUE (confirmation_id, pallet_id),
    -- An all-blank reason is not a reason.
    CONSTRAINT shipyard_outbound_exception_reason
        CHECK (length(btrim(reason)) > 0),
    CONSTRAINT shipyard_outbound_exception_suffix
        CHECK (tag_suffix ~ '^[0-9]+-[0-9]+$'),
    -- Three distinct photos: the same picture cannot play two roles.
    CONSTRAINT shipyard_outbound_exception_photos_distinct
        CHECK (
            physical_photo_id <> area_photo_id
            AND physical_photo_id <> note_photo_id
            AND area_photo_id <> note_photo_id
        )
);

CREATE INDEX IF NOT EXISTS ix_shipyard_outbound_exception_warehouse
    ON shipyard_outbound_exception_pallets (warehouse_id, created_at);

CREATE INDEX IF NOT EXISTS ix_shipyard_outbound_exception_ticket
    ON shipyard_outbound_exception_pallets (ticket_id);

COMMIT;
