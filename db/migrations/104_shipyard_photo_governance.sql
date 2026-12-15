-- 104: photo governance -- retention columns, void columns, indexes and the
-- append-only guard (照片治理, B61 / D-35 + D-39 + D-40).
--
-- D-35: a photo is audit evidence. Its bytes are hashed at write time
-- (`file_sha256`) so a replaced photo is detectable, and the row must not be
-- silently rewritten or deleted: an accidental
-- `UPDATE shipyard_photos SET file_bytes = ...` would destroy the evidence
-- without leaving a trace. DELETE is therefore rejected in every case.
--
-- The application does update *metadata* on the same row (it binds an uploaded
-- photo to a receipt / pallet / outbound confirmation after the insert), so a
-- blanket "no UPDATE" trigger would break the whole photo workflow. The guard
-- pins the evidence columns and lets the binding columns move:
--
--   frozen  : photo_id, ticket_id, warehouse_id, photo_kind, file_name,
--             content_type, file_size, file_sha256, file_bytes, uploaded_by,
--             created_at
--   mutable : receipt_id, pallet_id, tag_suffix, outbound_task_id,
--             outbound_confirmation_id
--
-- Exactly two UPDATE paths may touch the frozen state, and each one is
-- one-shot:
--
--   (a) retention purge (D-39):  file_bytes non-null -> NULL, purged_at
--       NULL -> NOT NULL. The row, the hash and every other piece of metadata
--       stay, so "this ticket was photographed" is still provable while the
--       bytes stop costing space.
--   (b) mistaken upload (D-40):  voided_at NULL -> NOT NULL, optionally with
--       voided_by / void_reason. The bytes are NOT touched -- a voided photo is
--       still readable and its digest still matches; it is only marked as
--       "this upload was a mistake".
--
-- D-39: 90-day retention, configured by `SHIPYARD_PHOTO_RETENTION_DAYS`; the
-- purge itself is manual (supervisor/ADMIN + explicit confirmation).
--
-- Re-running this migration must be safe (IF [NOT] EXISTS / OR REPLACE).

SET lock_timeout = '5s';
SET statement_timeout = '120s';

BEGIN;

ALTER TABLE shipyard_photos
    ADD COLUMN IF NOT EXISTS purged_at TIMESTAMPTZ;
ALTER TABLE shipyard_photos
    ADD COLUMN IF NOT EXISTS voided_at TIMESTAMPTZ;
ALTER TABLE shipyard_photos
    ADD COLUMN IF NOT EXISTS voided_by VARCHAR(100);
ALTER TABLE shipyard_photos
    ADD COLUMN IF NOT EXISTS void_reason VARCHAR(500);

-- A purged photo keeps its row, its metadata and its hash; only the bytes are
-- gone, so the column can no longer be NOT NULL.
ALTER TABLE shipyard_photos
    ALTER COLUMN file_bytes DROP NOT NULL;

DO $$
BEGIN
    ALTER TABLE shipyard_photos
        DROP CONSTRAINT IF EXISTS shipyard_photo_purged_state;
    ALTER TABLE shipyard_photos
        ADD CONSTRAINT shipyard_photo_purged_state
        CHECK ((file_bytes IS NULL) = (purged_at IS NOT NULL));
END $$;

COMMENT ON COLUMN shipyard_photos.purged_at IS
    'D-39: retention purge timestamp. file_bytes is NULL exactly when this is set.';
COMMENT ON COLUMN shipyard_photos.voided_at IS
    'D-40: mistaken-upload marker. Bytes are kept; a voided photo stays readable.';

-- Retention scan: "not purged yet, older than the cutoff". Partial so the
-- index keeps shrinking as photos get purged.
CREATE INDEX IF NOT EXISTS ix_shipyard_photo_retention
    ON shipyard_photos (created_at)
    WHERE purged_at IS NULL;

-- "Marked as a mistaken upload" lists, without scanning the whole library.
CREATE INDEX IF NOT EXISTS ix_shipyard_photo_voided
    ON shipyard_photos (created_at)
    WHERE voided_at IS NOT NULL;

CREATE OR REPLACE FUNCTION shipyard_photos_append_only() RETURNS trigger AS $$
DECLARE
    is_purge boolean;
    is_void  boolean;
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION
            'shipyard_photos is append-only (D-35): DELETE is not allowed'
            USING ERRCODE = 'check_violation';
    END IF;

    -- (a) D-39: the only accepted shrink is "bytes -> NULL, stamped purged_at".
    is_purge := OLD.file_bytes IS NOT NULL
                AND NEW.file_bytes IS NULL
                AND NEW.purged_at IS NOT NULL
                AND OLD.purged_at IS NULL;

    -- (b) D-40: marking a mistaken upload, bytes and purge state untouched.
    is_void := OLD.voided_at IS NULL
               AND NEW.voided_at IS NOT NULL
               AND NEW.file_bytes IS NOT DISTINCT FROM OLD.file_bytes
               AND NEW.purged_at IS NOT DISTINCT FROM OLD.purged_at;

    IF NEW.photo_id IS DISTINCT FROM OLD.photo_id
       OR NEW.ticket_id IS DISTINCT FROM OLD.ticket_id
       OR NEW.warehouse_id IS DISTINCT FROM OLD.warehouse_id
       OR NEW.photo_kind IS DISTINCT FROM OLD.photo_kind
       OR NEW.file_name IS DISTINCT FROM OLD.file_name
       OR NEW.content_type IS DISTINCT FROM OLD.content_type
       OR NEW.file_size IS DISTINCT FROM OLD.file_size
       OR NEW.file_sha256 IS DISTINCT FROM OLD.file_sha256
       OR NEW.uploaded_by IS DISTINCT FROM OLD.uploaded_by
       OR NEW.created_at IS DISTINCT FROM OLD.created_at
    THEN
        RAISE EXCEPTION
            'shipyard_photos evidence columns are immutable (D-35)'
            USING ERRCODE = 'check_violation';
    END IF;

    IF NEW.file_bytes IS DISTINCT FROM OLD.file_bytes AND NOT is_purge THEN
        RAISE EXCEPTION
            'shipyard_photos.file_bytes may only be cleared by the retention purge (D-39)'
            USING ERRCODE = 'check_violation';
    END IF;

    IF NEW.purged_at IS DISTINCT FROM OLD.purged_at AND NOT is_purge THEN
        RAISE EXCEPTION
            'shipyard_photos.purged_at is write-once and only set by the purge (D-39)'
            USING ERRCODE = 'check_violation';
    END IF;

    IF (NEW.voided_at IS DISTINCT FROM OLD.voided_at
        OR NEW.voided_by IS DISTINCT FROM OLD.voided_by
        OR NEW.void_reason IS DISTINCT FROM OLD.void_reason)
       AND NOT is_void
    THEN
        RAISE EXCEPTION
            'shipyard_photos voided_at/voided_by/void_reason are write-once (D-40)'
            USING ERRCODE = 'check_violation';
    END IF;

    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS shipyard_photos_append_only ON shipyard_photos;
CREATE TRIGGER shipyard_photos_append_only
    BEFORE UPDATE OR DELETE ON shipyard_photos
    FOR EACH ROW EXECUTE FUNCTION shipyard_photos_append_only();

COMMIT;
