-- 100: outbound manifest change records (B46 / D-29). A hand-typed manifest can
-- be derived from an existing one ("change order"). The new manifest stays an
-- independent PARSED manifest with its own number and digest; the parent/child
-- relation and the change reason live here instead of on the manifest row, so
-- the parent's number, digest, metadata and status are never rewritten.
--
-- child_manifest_id is UNIQUE: a manifest is derived from at most one parent,
-- which is what lets the detail payload look the parent up with one row.
--
-- Re-running this migration must be safe (IF NOT EXISTS everywhere).

SET lock_timeout = '5s';
SET statement_timeout = '120s';

BEGIN;

CREATE TABLE IF NOT EXISTS shipyard_outbound_manifest_changes (
    change_id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    warehouse_id        INT NOT NULL REFERENCES warehouses(warehouse_id),
    parent_manifest_id  UUID NOT NULL
                            REFERENCES shipyard_outbound_manifests(manifest_id)
                            ON DELETE RESTRICT,
    child_manifest_id   UUID NOT NULL
                            REFERENCES shipyard_outbound_manifests(manifest_id)
                            ON DELETE RESTRICT,
    change_reason       VARCHAR(500) NOT NULL,
    created_by          VARCHAR(100) NOT NULL,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_shipyard_outbound_manifest_change_child
        UNIQUE (child_manifest_id),
    -- An all-blank reason is not a reason (same rule as the temporary marker).
    CONSTRAINT shipyard_outbound_manifest_change_reason
        CHECK (length(btrim(change_reason)) > 0),
    -- Deriving a change order from itself would be a cycle of length one.
    CONSTRAINT shipyard_outbound_manifest_change_distinct
        CHECK (parent_manifest_id <> child_manifest_id)
);

CREATE INDEX IF NOT EXISTS ix_shipyard_outbound_manifest_change_parent
    ON shipyard_outbound_manifest_changes (parent_manifest_id, created_at);

CREATE INDEX IF NOT EXISTS ix_shipyard_outbound_manifest_change_warehouse
    ON shipyard_outbound_manifest_changes (warehouse_id, created_at);

COMMIT;
