-- 107: recorder label mismatches at recognition time (识别阶段即记错件, B70 / D-47).
--
-- The mismatch record used to be written only when a receipt confirmation was
-- rejected. Field work is stopped earlier: the OCR recognition endpoint
-- already blocks the pallet when a label disagrees, so the rejected pallet
-- never reached the receipt endpoint and the quality report under-counted.
--
-- Schema changes:
--
--   1. ``photo_id`` (nullable, FK shipyard_photos ON DELETE RESTRICT): the
--      photo that triggered the mismatch. Recognition happens before receipt,
--      so there is no receipt to point at yet. Historical rows stay NULL;
--   2. ``recognition_id`` (nullable, FK shipyard_label_recognitions): the OCR
--      recognition row that produced the comparison;
--   3. a partial unique index on ``photo_id`` (WHERE photo_id IS NOT NULL):
--      one photo records at most one mismatch, so re-recording the same photo
--      is a no-op rather than a duplicate;
--   4. an index ``(ticket_id, created_at)`` for comparing the mismatch
--      timeline with ``shipyard_receipts.received_at``.
--
-- No receipt sequence is introduced (D-47): the ticket timeline is matched by
-- timestamp, not by an arrival number.
--
-- Re-running this migration must be safe (IF [NOT] EXISTS / DO blocks).

SET lock_timeout = '5s';
SET statement_timeout = '120s';

BEGIN;

ALTER TABLE shipyard_label_mismatches
    ADD COLUMN IF NOT EXISTS photo_id UUID,
    ADD COLUMN IF NOT EXISTS recognition_id UUID;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
         WHERE conname = 'shipyard_label_mismatches_photo_id_fkey'
    ) THEN
        ALTER TABLE shipyard_label_mismatches
            ADD CONSTRAINT shipyard_label_mismatches_photo_id_fkey
            FOREIGN KEY (photo_id) REFERENCES shipyard_photos(photo_id)
            ON DELETE RESTRICT;
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
         WHERE conname = 'shipyard_label_mismatches_recognition_id_fkey'
    ) THEN
        ALTER TABLE shipyard_label_mismatches
            ADD CONSTRAINT shipyard_label_mismatches_recognition_id_fkey
            FOREIGN KEY (recognition_id)
            REFERENCES shipyard_label_recognitions(recognition_id);
    END IF;
END $$;

CREATE UNIQUE INDEX IF NOT EXISTS uq_shipyard_label_mismatch_photo
    ON shipyard_label_mismatches (photo_id)
    WHERE photo_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS ix_shipyard_label_mismatch_ticket
    ON shipyard_label_mismatches (ticket_id, created_at);

COMMENT ON COLUMN shipyard_label_mismatches.photo_id IS
    'D-47：触发错件的吊牌照片；历史行可为 NULL';
COMMENT ON COLUMN shipyard_label_mismatches.recognition_id IS
    'D-47：产生本次比对的识别记录';
COMMENT ON INDEX uq_shipyard_label_mismatch_photo IS
    'D-47：同一张照片只记一条错件（部分唯一索引）';

COMMIT;
