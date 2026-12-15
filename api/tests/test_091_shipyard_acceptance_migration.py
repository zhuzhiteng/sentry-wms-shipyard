"""Migration 091 adds the shipyard acceptance sheet archive."""

import os
from pathlib import Path

import psycopg2

MIGRATION_PATH = (
    Path(__file__).resolve().parents[2]
    / "db"
    / "migrations"
    / "091_shipyard_acceptance_sheets.sql"
)
SCHEMA_PATH = Path(__file__).resolve().parents[2] / "db" / "schema.sql"

EXPECTED_COLUMNS = {
    "sheet_id": ("uuid", "NO"),
    "warehouse_id": ("integer", "NO"),
    "manifest_id": ("uuid", "YES"),
    "delivery_note_no": ("character varying", "YES"),
    "supplier": ("character varying", "YES"),
    "delivered_by": ("character varying", "YES"),
    "project_no": ("character varying", "YES"),
    "buyer": ("character varying", "YES"),
    "po_no": ("character varying", "YES"),
    "urgent": ("boolean", "NO"),
    "parsed": ("jsonb", "NO"),
    "ocr_status": ("character varying", "NO"),
    "file_name": ("character varying", "NO"),
    "content_type": ("character varying", "NO"),
    "file_size": ("bigint", "NO"),
    "file_sha256": ("character", "NO"),
    "file_bytes": ("bytea", "NO"),
    "uploaded_by": ("character varying", "NO"),
    "created_at": ("timestamp with time zone", "NO"),
}


def _apply_migration(connection):
    connection.cursor().execute(MIGRATION_PATH.read_text(encoding="utf-8"))


def test_acceptance_sheet_table_columns_and_migration_is_idempotent():
    connection = psycopg2.connect(os.environ["DATABASE_URL"])
    connection.autocommit = True
    try:
        # Both runs must succeed: re-applying the migration is a no-op.
        _apply_migration(connection)
        _apply_migration(connection)

        cursor = connection.cursor()
        cursor.execute(
            """
            SELECT column_name, data_type, is_nullable
              FROM information_schema.columns
             WHERE table_schema = 'public'
               AND table_name = 'shipyard_acceptance_sheets'
            """
        )
        columns = {
            name: (data_type, is_nullable)
            for name, data_type, is_nullable in cursor.fetchall()
        }
        assert columns == EXPECTED_COLUMNS

        cursor.execute(
            """
            SELECT indexname
              FROM pg_indexes
             WHERE schemaname = 'public'
               AND tablename = 'shipyard_acceptance_sheets'
            """
        )
        indexes = {name for (name,) in cursor.fetchall()}
        assert {
            "ix_shipyard_acceptance_sheet_created",
            "ix_shipyard_acceptance_sheet_manifest",
            "uq_shipyard_acceptance_sheet_sha256",
        } <= indexes

        cursor.execute(
            """
            SELECT indexdef
              FROM pg_indexes
             WHERE schemaname = 'public'
               AND indexname = 'uq_shipyard_acceptance_sheet_sha256'
            """
        )
        indexdef = cursor.fetchone()[0]
        assert "UNIQUE" in indexdef
        assert "(warehouse_id, file_sha256)" in indexdef

        cursor.execute(
            """
            SELECT conname
              FROM pg_constraint
             WHERE conrelid = 'shipyard_acceptance_sheets'::regclass
            """
        )
        constraints = {name for (name,) in cursor.fetchall()}
        assert {
            "shipyard_acceptance_sheet_ocr_status",
            "shipyard_acceptance_sheet_content_type",
            "shipyard_acceptance_sheet_file_size",
            "shipyard_acceptance_sheet_sha256",
        } <= constraints

        cursor.execute(
            """
            SELECT confdeltype
              FROM pg_constraint
             WHERE conname = 'shipyard_acceptance_sheets_manifest_id_fkey'
            """
        )
        assert cursor.fetchone() == ("n",)  # ON DELETE SET NULL
    finally:
        connection.close()


def test_schema_sql_declares_the_same_table_and_indexes():
    schema = SCHEMA_PATH.read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS shipyard_acceptance_sheets (" in schema
    assert (
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_shipyard_acceptance_sheet_sha256\n"
        "    ON shipyard_acceptance_sheets (warehouse_id, file_sha256);"
    ) in schema
    assert (
        "CREATE INDEX IF NOT EXISTS ix_shipyard_acceptance_sheet_created\n"
        "    ON shipyard_acceptance_sheets (warehouse_id, created_at);"
    ) in schema
    assert (
        "CREATE INDEX IF NOT EXISTS ix_shipyard_acceptance_sheet_manifest\n"
        "    ON shipyard_acceptance_sheets (manifest_id);"
    ) in schema
