-- 091: arrival acceptance sheets (到货验收单) for shipyard inbound.
--
-- An acceptance sheet is the photo of the supplier's paper acceptance
-- document handed over with a delivery. The original bytes are kept for
-- audit, the OCR raw lines are parsed best-effort into `parsed`, and the
-- row is linked to an inbound manifest when the sheet's delivery note
-- number matches exactly one live manifest of the same warehouse.
-- Re-running this migration must be safe.

SET lock_timeout = '5s';
SET statement_timeout = '120s';

BEGIN;

CREATE TABLE IF NOT EXISTS shipyard_acceptance_sheets (
    sheet_id         UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    warehouse_id     INT NOT NULL
                         REFERENCES warehouses(warehouse_id),
    manifest_id      UUID
                         REFERENCES shipyard_inbound_manifests(manifest_id)
                         ON DELETE SET NULL,
    delivery_note_no VARCHAR(128),
    supplier         VARCHAR(200),
    delivered_by     VARCHAR(100),
    project_no       VARCHAR(64),
    buyer            VARCHAR(100),
    po_no            VARCHAR(128),
    urgent           BOOLEAN NOT NULL DEFAULT FALSE,
    parsed           JSONB NOT NULL DEFAULT '{}'::jsonb,
    ocr_status       VARCHAR(16) NOT NULL,
    file_name        VARCHAR(255) NOT NULL,
    content_type     VARCHAR(128) NOT NULL,
    file_size        BIGINT NOT NULL,
    file_sha256      CHAR(64) NOT NULL,
    file_bytes       BYTEA NOT NULL,
    uploaded_by      VARCHAR(100) NOT NULL,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT shipyard_acceptance_sheet_ocr_status
        CHECK (ocr_status IN ('OK', 'FAILED')),
    CONSTRAINT shipyard_acceptance_sheet_content_type
        CHECK (content_type IN ('image/jpeg', 'image/png', 'image/webp')),
    CONSTRAINT shipyard_acceptance_sheet_file_size
        CHECK (file_size > 0 AND file_size <= 10485760),
    CONSTRAINT shipyard_acceptance_sheet_sha256
        CHECK (length(file_sha256) = 64)
);

CREATE INDEX IF NOT EXISTS ix_shipyard_acceptance_sheet_created
    ON shipyard_acceptance_sheets (warehouse_id, created_at);

CREATE INDEX IF NOT EXISTS ix_shipyard_acceptance_sheet_manifest
    ON shipyard_acceptance_sheets (manifest_id);

CREATE UNIQUE INDEX IF NOT EXISTS uq_shipyard_acceptance_sheet_sha256
    ON shipyard_acceptance_sheets (warehouse_id, file_sha256);

COMMIT;
