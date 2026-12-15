-- 105: receiver handover / 回单签收 (B63 / D-36).
--
-- A handover is "the receiver signed for this loaded outbound order". It is
-- independent of the loading confirmation: loading is the driver's step, the
-- handover is the *other* side's receipt. D-36 deliberately keeps it simple:
--
--   * received_by is free text (a dock or shipyard clerk has no account here),
--   * received_at defaults to now but may be back-filled,
--   * no electronic signature: the photo of the signed paper *is* the signature,
--   * repeated back-fill is allowed (a blurred first photo can be replaced by
--     adding another handover); "the current handover" is the newest row, so no
--     UNIQUE constraint is created.
--
-- Schema changes:
--
--   1. shipyard_photos.ticket_id loses NOT NULL and gains outbound_order_id,
--      because a handover photo is order-level, not ticket-level. One photo
--      must still hang off *something*: the CHECK "ticket_id IS NOT NULL OR
--      outbound_order_id IS NOT NULL" makes a floating photo impossible.
--      Read paths only ever look at the photo table itself (no JOIN to the
--      ticket), so a NULL ticket_id cannot break them.
--   2. shipyard_photo_kind gains 'HANDOVER'. D-35 is thereby extended: a
--      handover photo is "evidence that has to prove itself", so it is
--      watermarked like the three exception photos.
--   3. new table shipyard_outbound_handovers.
--
-- The D-35 append-only guard lives in 104. That function lists the immutable
-- columns explicitly, so the new anchor column is pinned by its own small
-- trigger instead of by rewriting 104's body -- re-running 104 (the photo
-- governance test does exactly that) must not silently un-freeze a column.
--
-- Re-running this migration must be safe (IF [NOT] EXISTS / OR REPLACE).

SET lock_timeout = '5s';
SET statement_timeout = '120s';

BEGIN;

-- 1) a photo may hang off an order instead of a ticket ---------------------

ALTER TABLE shipyard_photos
    ALTER COLUMN ticket_id DROP NOT NULL;

ALTER TABLE shipyard_photos
    ADD COLUMN IF NOT EXISTS outbound_order_id UUID
        REFERENCES shipyard_outbound_orders(outbound_order_id)
        ON DELETE RESTRICT;

DO $$
BEGIN
    ALTER TABLE shipyard_photos
        DROP CONSTRAINT IF EXISTS shipyard_photo_anchor;
    ALTER TABLE shipyard_photos
        ADD CONSTRAINT shipyard_photo_anchor
        CHECK (ticket_id IS NOT NULL OR outbound_order_id IS NOT NULL);
END $$;

COMMENT ON COLUMN shipyard_photos.outbound_order_id IS
    'D-36: order-level photo (HANDOVER). ticket_id is NULL for these rows.';

-- Order-scoped photo lookup ("the handover photos of this order").
CREATE INDEX IF NOT EXISTS ix_shipyard_photo_outbound_order
    ON shipyard_photos (outbound_order_id, created_at)
    WHERE outbound_order_id IS NOT NULL;

-- D-35: the anchor of an evidence row is immutable. Kept separate from 104's
-- guard on purpose (see the header comment).
CREATE OR REPLACE FUNCTION shipyard_photos_outbound_anchor_immutable()
RETURNS trigger AS $$
BEGIN
    IF NEW.outbound_order_id IS DISTINCT FROM OLD.outbound_order_id THEN
        RAISE EXCEPTION
            'shipyard_photos.outbound_order_id is immutable (D-35/D-36)'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS shipyard_photos_outbound_anchor ON shipyard_photos;
CREATE TRIGGER shipyard_photos_outbound_anchor
    BEFORE UPDATE ON shipyard_photos
    FOR EACH ROW EXECUTE FUNCTION shipyard_photos_outbound_anchor_immutable();

-- 2) 'HANDOVER' photo kind -------------------------------------------------

DO $$
BEGIN
    ALTER TABLE shipyard_photos
        DROP CONSTRAINT IF EXISTS shipyard_photo_kind;
    ALTER TABLE shipyard_photos
        ADD CONSTRAINT shipyard_photo_kind
        CHECK (photo_kind IN (
            'PALLET', 'GROUP', 'AREA', 'DIFFERENCE', 'LOADING', 'EXCEPTION',
            'HANDOVER'
        ));
END $$;

-- 3) the handover record ---------------------------------------------------

CREATE TABLE IF NOT EXISTS shipyard_outbound_handovers (
    handover_id      UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    warehouse_id     INT NOT NULL REFERENCES warehouses(warehouse_id),
    outbound_order_id UUID NOT NULL
                         REFERENCES shipyard_outbound_orders(outbound_order_id)
                         ON DELETE RESTRICT,
    received_by      VARCHAR(100) NOT NULL,
    received_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    note             VARCHAR(500),
    -- Optional: a handover can be recorded without a photo (D-36 lists the
    -- photo as evidence, not as a prerequisite).
    photo_id         UUID REFERENCES shipyard_photos(photo_id)
                         ON DELETE RESTRICT,
    created_by       VARCHAR(100) NOT NULL,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT shipyard_outbound_handover_received_by
        CHECK (btrim(received_by) <> ''),
    CONSTRAINT shipyard_outbound_handover_note
        CHECK (note IS NULL OR btrim(note) <> '')
);

COMMENT ON TABLE shipyard_outbound_handovers IS
    'D-36: receiver signature per loaded outbound order. Append-only by policy; '
    'the newest received_at is the current one (repeat back-fill is allowed).';

-- Detail page: "the handovers of this order, newest first".
CREATE INDEX IF NOT EXISTS ix_shipyard_outbound_handover_order
    ON shipyard_outbound_handovers (outbound_order_id, received_at DESC);

-- Warehouse-scoped listings of recent handovers.
CREATE INDEX IF NOT EXISTS ix_shipyard_outbound_handover_warehouse
    ON shipyard_outbound_handovers (warehouse_id, created_at);

COMMIT;
