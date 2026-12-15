-- 095: shipyard receipt exceptions (收货差异单) headers and lines.
--
-- One exception per inbound manifest (D-19). Lines come in two kinds:
-- MATERIAL (delivery note x material code x spec, from the acceptance sheet)
-- and TICKET (one per cargo ticket, from the receipt confirmation). Re-sending
-- the same row key overwrites instead of accumulating. Closing stores the
-- resolution and freezes the exception; it never writes stock.
--
-- Re-running this migration must be safe (IF NOT EXISTS everywhere).

SET lock_timeout = '5s';
SET statement_timeout = '120s';

BEGIN;

CREATE TABLE IF NOT EXISTS shipyard_receipt_exceptions (
    exception_id  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    warehouse_id  INT NOT NULL REFERENCES warehouses(warehouse_id),
    manifest_id   UUID NOT NULL
                      REFERENCES shipyard_inbound_manifests(manifest_id),
    status        VARCHAR(16) NOT NULL DEFAULT 'OPEN',
    resolution    VARCHAR(24),
    note          VARCHAR(500),
    created_by    VARCHAR(100) NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    closed_by     VARCHAR(100),
    closed_at     TIMESTAMPTZ,
    CONSTRAINT uq_shipyard_receipt_exception_manifest UNIQUE (manifest_id),
    CONSTRAINT shipyard_receipt_exception_status
        CHECK (status IN ('OPEN', 'CLOSED')),
    CONSTRAINT shipyard_receipt_exception_resolution
        CHECK (resolution IS NULL
               OR resolution IN ('REPLENISHED', 'ACCEPTED', 'RETURNED',
                                 'ADJUSTED')),
    CONSTRAINT shipyard_receipt_exception_closed
        CHECK (status <> 'CLOSED'
               OR (resolution IS NOT NULL AND closed_at IS NOT NULL))
);

CREATE INDEX IF NOT EXISTS ix_shipyard_receipt_exception_warehouse
    ON shipyard_receipt_exceptions (warehouse_id, status, created_at);

CREATE TABLE IF NOT EXISTS shipyard_receipt_exception_lines (
    line_id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    exception_id        UUID NOT NULL
                            REFERENCES shipyard_receipt_exceptions(exception_id)
                            ON DELETE CASCADE,
    line_kind           VARCHAR(16) NOT NULL,
    delivery_note_no    VARCHAR(128),
    material_code       VARCHAR(128),
    item_spec           TEXT,
    planned_quantity    NUMERIC(18,3),
    accepted_quantity   NUMERIC(18,3),
    rejected_quantity   NUMERIC(18,3),
    rejected_reason     VARCHAR(500),
    received_quantity   NUMERIC(18,3),
    inbound_line_id     UUID
                            REFERENCES shipyard_inbound_lines(line_id),
    ticket_id           UUID REFERENCES shipyard_cargo_tickets(ticket_id),
    shortage_status     VARCHAR(24),
    CONSTRAINT shipyard_receipt_exception_line_kind
        CHECK (line_kind IN ('MATERIAL', 'TICKET'))
);

-- D-19 row key: delivery note + material code + spec for MATERIAL rows, the
-- ticket for TICKET rows. COALESCE keeps the NULL columns in the key; a plain
-- UNIQUE would treat every NULL as distinct and never deduplicate.
CREATE UNIQUE INDEX IF NOT EXISTS uq_shipyard_receipt_exception_line_key
    ON shipyard_receipt_exception_lines (
        exception_id,
        line_kind,
        COALESCE(delivery_note_no, ''),
        COALESCE(material_code, ''),
        COALESCE(item_spec, ''),
        COALESCE(ticket_id, '00000000-0000-0000-0000-000000000000'::uuid)
    );

CREATE INDEX IF NOT EXISTS ix_shipyard_receipt_exception_line_exception
    ON shipyard_receipt_exception_lines (exception_id, line_kind);

COMMIT;
