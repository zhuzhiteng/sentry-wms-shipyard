"""Migration 094 adds the shipyard cycle count tables."""

import os
from pathlib import Path

import psycopg2

MIGRATION_PATH = (
    Path(__file__).resolve().parents[2]
    / "db"
    / "migrations"
    / "094_shipyard_counts.sql"
)
SCHEMA_PATH = Path(__file__).resolve().parents[2] / "db" / "schema.sql"

SESSION_COLUMNS = {
    "count_id": ("uuid", "NO"),
    "warehouse_id": ("integer", "NO"),
    "zone_id": ("integer", "NO"),
    "status": ("character varying", "NO"),
    "note": ("character varying", "YES"),
    "created_by": ("character varying", "NO"),
    "created_at": ("timestamp with time zone", "NO"),
    "submitted_by": ("character varying", "YES"),
    "submitted_at": ("timestamp with time zone", "YES"),
    "resolved_by": ("character varying", "YES"),
    "resolved_at": ("timestamp with time zone", "YES"),
}

LINE_COLUMNS = {
    "line_id": ("uuid", "NO"),
    "count_id": ("uuid", "NO"),
    "ticket_id": ("uuid", "NO"),
    "bin_id": ("integer", "NO"),
    "location_path_snapshot": ("character varying", "NO"),
    "expected_quantity": ("numeric", "NO"),
    "counted_quantity": ("numeric", "YES"),
    "variance_quantity": ("numeric", "YES"),
    "note": ("character varying", "YES"),
}


def _apply_migration(connection):
    connection.cursor().execute(MIGRATION_PATH.read_text(encoding="utf-8"))


def test_count_tables_are_created_and_idempotent():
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
                   'shipyard_count_sessions', 'shipyard_count_lines'
               )
            """
        )
        columns: dict[str, dict[str, tuple[str, str]]] = {}
        for table_name, column_name, data_type, is_nullable in cursor.fetchall():
            columns.setdefault(table_name, {})[column_name] = (
                data_type,
                is_nullable,
            )
        assert columns["shipyard_count_sessions"] == SESSION_COLUMNS
        assert columns["shipyard_count_lines"] == LINE_COLUMNS

        cursor.execute(
            """
            SELECT indexname, indexdef
              FROM pg_indexes
             WHERE schemaname = 'public'
               AND indexname IN (
                   'ix_shipyard_count_session_warehouse',
                   'ix_shipyard_count_line_count'
               )
            """
        )
        index_defs = dict(cursor.fetchall())
        assert "(warehouse_id, status, created_at)" in (
            index_defs["ix_shipyard_count_session_warehouse"]
        )
        assert "(count_id)" in index_defs["ix_shipyard_count_line_count"]

        cursor.execute(
            """
            SELECT conname, pg_get_constraintdef(oid)
              FROM pg_constraint
             WHERE conrelid IN (
                 'shipyard_count_sessions'::regclass,
                 'shipyard_count_lines'::regclass
             )
            """
        )
        constraints = dict(cursor.fetchall())
        status_check = constraints["shipyard_count_session_status"]
        for value in ("DRAFT", "SUBMITTED", "APPROVED", "CANCELLED"):
            assert f"'{value}'" in status_check
        assert "UNIQUE (count_id, ticket_id)" in (
            constraints["uq_shipyard_count_line_ticket"]
        )
        assert "expected_quantity >= (0)::numeric" in (
            constraints["shipyard_count_line_expected"]
        )

        # Lines cascade with their session; tickets are protected.
        cursor.execute(
            """
            SELECT confdeltype
              FROM pg_constraint
             WHERE conname IN (
                 'shipyard_count_lines_count_id_fkey',
                 'shipyard_count_lines_ticket_id_fkey'
             )
             ORDER BY conname
            """
        )
        assert [row[0] for row in cursor.fetchall()] == ["c", "r"]

        # ADJUSTMENT was already allowed by 084: 094 must not touch the ledger.
        cursor.execute(
            """
            SELECT pg_get_constraintdef(oid)
              FROM pg_constraint
             WHERE conname = 'shipyard_stock_ledger_source_type'
            """
        )
        ledger_check = cursor.fetchone()[0]
        assert "'ADJUSTMENT'" in ledger_check
        assert "'RESTOCK'" in ledger_check

        # A count surplus may exceed what was received (D-15), so the ticket
        # keeps only the non-negative floor.
        cursor.execute(
            """
            SELECT pg_get_constraintdef(oid)
              FROM pg_constraint
             WHERE conname = 'shipyard_cargo_ticket_on_hand_quantity'
            """
        )
        on_hand_check = cursor.fetchone()[0]
        assert "on_hand_quantity >= (0)::numeric" in on_hand_check
        assert "received_quantity" not in on_hand_check
    finally:
        connection.close()


def test_schema_sql_declares_the_same_tables():
    schema = SCHEMA_PATH.read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS shipyard_count_sessions (" in schema
    assert "CREATE TABLE IF NOT EXISTS shipyard_count_lines (" in schema
    assert (
        "CREATE INDEX IF NOT EXISTS ix_shipyard_count_session_warehouse\n"
        "    ON shipyard_count_sessions (warehouse_id, status, created_at);"
    ) in schema
    assert (
        "CREATE INDEX IF NOT EXISTS ix_shipyard_count_line_count\n"
        "    ON shipyard_count_lines (count_id);"
    ) in schema
    assert "CHECK (status IN ('DRAFT', 'SUBMITTED', 'APPROVED', 'CANCELLED'))" in schema
    assert "UNIQUE (count_id, ticket_id)" in schema
