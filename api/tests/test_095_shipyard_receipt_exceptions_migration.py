"""Migration 095 adds the shipyard receipt exception tables (B30)."""

import os
from pathlib import Path

import psycopg2

MIGRATION_PATH = (
    Path(__file__).resolve().parents[2]
    / "db"
    / "migrations"
    / "095_shipyard_receipt_exceptions.sql"
)
SCHEMA_PATH = Path(__file__).resolve().parents[2] / "db" / "schema.sql"

EXCEPTION_COLUMNS = {
    "exception_id": ("uuid", "NO"),
    "warehouse_id": ("integer", "NO"),
    "manifest_id": ("uuid", "NO"),
    "status": ("character varying", "NO"),
    "resolution": ("character varying", "YES"),
    "note": ("character varying", "YES"),
    "created_by": ("character varying", "NO"),
    "created_at": ("timestamp with time zone", "NO"),
    "closed_by": ("character varying", "YES"),
    "closed_at": ("timestamp with time zone", "YES"),
}

LINE_COLUMNS = {
    "line_id": ("uuid", "NO"),
    "exception_id": ("uuid", "NO"),
    "line_kind": ("character varying", "NO"),
    "delivery_note_no": ("character varying", "YES"),
    "material_code": ("character varying", "YES"),
    "item_spec": ("text", "YES"),
    "planned_quantity": ("numeric", "YES"),
    "accepted_quantity": ("numeric", "YES"),
    "rejected_quantity": ("numeric", "YES"),
    "rejected_reason": ("character varying", "YES"),
    "received_quantity": ("numeric", "YES"),
    "inbound_line_id": ("uuid", "YES"),
    "ticket_id": ("uuid", "YES"),
    "shortage_status": ("character varying", "YES"),
    # B34 / mig 096 added the D-22 attribution columns; 095 itself is unchanged
    # and still idempotent, so the table now carries these two extra columns.
    "manufacturer_name": ("character varying", "YES"),
    "ship_no": ("character varying", "YES"),
}


def _apply_migration(connection):
    connection.cursor().execute(MIGRATION_PATH.read_text(encoding="utf-8"))


def test_receipt_exception_tables_are_created_and_idempotent():
    connection = psycopg2.connect(os.environ["DATABASE_URL"])
    connection.autocommit = True
    try:
        # Both runs must succeed: re-applying the migration is a no-op.
        _apply_migration(connection)
        _apply_migration(connection)

        cursor = connection.cursor()
        cursor.execute(
            """
            SELECT table_name, column_name, data_type, is_nullable
              FROM information_schema.columns
             WHERE table_schema = 'public'
               AND table_name IN (
                   'shipyard_receipt_exceptions',
                   'shipyard_receipt_exception_lines'
               )
            """
        )
        columns: dict[str, dict[str, tuple[str, str]]] = {}
        for table_name, column_name, data_type, is_nullable in cursor.fetchall():
            columns.setdefault(table_name, {})[column_name] = (
                data_type,
                is_nullable,
            )
        assert columns["shipyard_receipt_exceptions"] == EXCEPTION_COLUMNS
        assert columns["shipyard_receipt_exception_lines"] == LINE_COLUMNS

        cursor.execute(
            """
            SELECT indexname, indexdef
              FROM pg_indexes
             WHERE schemaname = 'public'
               AND indexname IN (
                   'ix_shipyard_receipt_exception_warehouse',
                   'uq_shipyard_receipt_exception_line_key',
                   'ix_shipyard_receipt_exception_line_exception'
               )
            """
        )
        index_defs = dict(cursor.fetchall())
        assert "(warehouse_id, status, created_at)" in (
            index_defs["ix_shipyard_receipt_exception_warehouse"]
        )
        assert "(exception_id, line_kind)" in (
            index_defs["ix_shipyard_receipt_exception_line_exception"]
        )
        # The D-19 row key must survive NULL columns, so it is a COALESCE index.
        unique_key = index_defs["uq_shipyard_receipt_exception_line_key"]
        assert "CREATE UNIQUE INDEX" in unique_key
        for column in (
            "exception_id",
            "line_kind",
            "delivery_note_no",
            "material_code",
            "item_spec",
            "ticket_id",
        ):
            assert column in unique_key
        assert unique_key.count("COALESCE") == 4

        cursor.execute(
            """
            SELECT conname, pg_get_constraintdef(oid)
              FROM pg_constraint
             WHERE conrelid IN (
                 'shipyard_receipt_exceptions'::regclass,
                 'shipyard_receipt_exception_lines'::regclass
             )
            """
        )
        constraints = dict(cursor.fetchall())
        assert "UNIQUE (manifest_id)" in (
            constraints["uq_shipyard_receipt_exception_manifest"]
        )
        status_check = constraints["shipyard_receipt_exception_status"]
        assert "'OPEN'" in status_check
        assert "'CLOSED'" in status_check
        resolution_check = constraints["shipyard_receipt_exception_resolution"]
        for value in ("REPLENISHED", "ACCEPTED", "RETURNED", "ADJUSTED"):
            assert f"'{value}'" in resolution_check
        closed_check = constraints["shipyard_receipt_exception_closed"]
        assert "CLOSED" in closed_check
        assert "closed_at" in closed_check
        kind_check = constraints["shipyard_receipt_exception_line_kind"]
        assert "'MATERIAL'" in kind_check
        assert "'TICKET'" in kind_check

        # Lines die with their exception; the manifest and the ticket stay.
        cursor.execute(
            """
            SELECT conname, confdeltype
              FROM pg_constraint
             WHERE conname IN (
                 'shipyard_receipt_exceptions_manifest_id_fkey',
                 'shipyard_receipt_exception_lines_exception_id_fkey',
                 'shipyard_receipt_exception_lines_inbound_line_id_fkey',
                 'shipyard_receipt_exception_lines_ticket_id_fkey'
             )
             ORDER BY conname
            """
        )
        assert dict(cursor.fetchall()) == {
            "shipyard_receipt_exception_lines_exception_id_fkey": "c",
            "shipyard_receipt_exception_lines_inbound_line_id_fkey": "a",
            "shipyard_receipt_exception_lines_ticket_id_fkey": "a",
            "shipyard_receipt_exceptions_manifest_id_fkey": "a",
        }

        # The exception is paperwork: 095 must not touch the ledger or tickets.
        cursor.execute(
            """
            SELECT pg_get_constraintdef(oid)
              FROM pg_constraint
             WHERE conname = 'shipyard_stock_ledger_source_type'
            """
        )
        assert "ADJUSTMENT" in cursor.fetchone()[0]
    finally:
        connection.close()


def test_schema_sql_declares_the_same_receipt_exception_tables():
    schema = SCHEMA_PATH.read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS shipyard_receipt_exceptions (" in schema
    assert "CREATE TABLE IF NOT EXISTS shipyard_receipt_exception_lines (" in schema
    assert (
        "CREATE INDEX IF NOT EXISTS ix_shipyard_receipt_exception_warehouse\n"
        "    ON shipyard_receipt_exceptions (warehouse_id, status, created_at);"
    ) in schema
    assert (
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_shipyard_receipt_exception_line_key"
    ) in schema
    assert (
        "CREATE INDEX IF NOT EXISTS ix_shipyard_receipt_exception_line_exception\n"
        "    ON shipyard_receipt_exception_lines (exception_id, line_kind);"
    ) in schema
    assert "CHECK (status IN ('OPEN', 'CLOSED'))" in schema
    assert "CHECK (line_kind IN ('MATERIAL', 'TICKET'))" in schema
    assert "CONSTRAINT uq_shipyard_receipt_exception_manifest UNIQUE (manifest_id)" in schema
