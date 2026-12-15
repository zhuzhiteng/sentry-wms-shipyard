"""Migration 093 adds outbound reversals and the RESTOCK ledger type."""

import os
from pathlib import Path

import psycopg2

MIGRATION_PATH = (
    Path(__file__).resolve().parents[2]
    / "db"
    / "migrations"
    / "093_shipyard_outbound_reversals.sql"
)
SCHEMA_PATH = Path(__file__).resolve().parents[2] / "db" / "schema.sql"

EXPECTED_COLUMNS = {
    "reversal_id": ("uuid", "NO"),
    "warehouse_id": ("integer", "NO"),
    "ticket_id": ("uuid", "NO"),
    "task_id": ("uuid", "NO"),
    "outbound_order_id": ("uuid", "NO"),
    "reason": ("character varying", "NO"),
    "reversed_by": ("character varying", "NO"),
    "created_at": ("timestamp with time zone", "NO"),
    "status": ("character varying", "NO"),
    "resolved_by": ("character varying", "YES"),
    "resolved_at": ("timestamp with time zone", "YES"),
    "note": ("character varying", "YES"),
}


def _apply_migration(connection):
    connection.cursor().execute(MIGRATION_PATH.read_text(encoding="utf-8"))


def test_reversal_table_and_status_extensions_are_idempotent():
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
               AND table_name = 'shipyard_outbound_reversals'
            """
        )
        columns = {
            name: (data_type, is_nullable)
            for name, data_type, is_nullable in cursor.fetchall()
        }
        assert columns == EXPECTED_COLUMNS

        cursor.execute(
            """
            SELECT indexdef
              FROM pg_indexes
             WHERE schemaname = 'public'
               AND indexname IN (
                   'ix_shipyard_outbound_reversal_ticket',
                   'ix_shipyard_outbound_reversal_warehouse'
               )
            """
        )
        index_defs = {row[0] for row in cursor.fetchall()}
        assert len(index_defs) == 2
        assert any(
            "(ticket_id, created_at)" in definition for definition in index_defs
        )
        assert any(
            "(warehouse_id, status, created_at)" in definition
            for definition in index_defs
        )

        cursor.execute(
            """
            SELECT conname, pg_get_constraintdef(oid)
              FROM pg_constraint
             WHERE conrelid = 'shipyard_outbound_reversals'::regclass
            """
        )
        constraints = dict(cursor.fetchall())
        assert "UNIQUE (task_id)" in constraints["uq_shipyard_outbound_reversal_task"]
        assert "'ACTIVE'" in constraints["shipyard_outbound_reversal_status"]
        assert "btrim" in constraints["shipyard_outbound_reversal_reason"]
        assert "resolved_at IS NULL" in (
            constraints["shipyard_outbound_reversal_resolution"]
        )
        cursor.execute(
            """
            SELECT confdeltype
              FROM pg_constraint
             WHERE conname = 'shipyard_outbound_reversals_task_id_fkey'
            """
        )
        assert cursor.fetchone() == ("r",)  # ON DELETE RESTRICT

        cursor.execute(
            """
            SELECT pg_get_constraintdef(oid)
              FROM pg_constraint
             WHERE conname = 'shipyard_stock_ledger_source_type'
            """
        )
        ledger_check = cursor.fetchone()[0]
        assert "'RESTOCK'" in ledger_check
        assert "'RECEIPT'" in ledger_check and "'OUTBOUND'" in ledger_check

        cursor.execute(
            """
            SELECT pg_get_constraintdef(oid)
              FROM pg_constraint
             WHERE conname = 'shipyard_outbound_task_status'
            """
        )
        task_check = cursor.fetchone()[0]
        assert "'REVERSED'" in task_check
        assert "'PENDING'" in task_check and "'OUTBOUND'" in task_check
    finally:
        connection.close()


def test_schema_sql_declares_the_same_table_and_statuses():
    schema = SCHEMA_PATH.read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS shipyard_outbound_reversals (" in schema
    assert (
        "CREATE INDEX IF NOT EXISTS ix_shipyard_outbound_reversal_ticket\n"
        "    ON shipyard_outbound_reversals (ticket_id, created_at);"
    ) in schema
    assert (
        "CREATE INDEX IF NOT EXISTS ix_shipyard_outbound_reversal_warehouse\n"
        "    ON shipyard_outbound_reversals (warehouse_id, status, created_at);"
    ) in schema
    assert "'RECEIPT', 'OUTBOUND', 'ADJUSTMENT', 'RESTOCK'" in schema
    assert "'PENDING', 'OUTBOUND', 'EXCEPTION', 'REVERSED'" in schema
