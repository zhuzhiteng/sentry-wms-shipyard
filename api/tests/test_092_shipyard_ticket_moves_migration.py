"""Migration 092 adds the shipyard ticket move trail."""

import os
from pathlib import Path

import psycopg2

MIGRATION_PATH = (
    Path(__file__).resolve().parents[2]
    / "db"
    / "migrations"
    / "092_shipyard_ticket_moves.sql"
)
SCHEMA_PATH = Path(__file__).resolve().parents[2] / "db" / "schema.sql"

EXPECTED_COLUMNS = {
    "move_id": ("uuid", "NO"),
    "warehouse_id": ("integer", "NO"),
    "ticket_id": ("uuid", "NO"),
    "from_bin_id": ("integer", "YES"),
    "to_bin_id": ("integer", "NO"),
    "from_location_path": ("character varying", "YES"),
    "to_location_path": ("character varying", "NO"),
    "reason": ("character varying", "NO"),
    "moved_by": ("character varying", "NO"),
    "moved_at": ("timestamp with time zone", "NO"),
}


def _apply_migration(connection):
    connection.cursor().execute(MIGRATION_PATH.read_text(encoding="utf-8"))


def test_ticket_move_table_columns_and_migration_is_idempotent():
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
               AND table_name = 'shipyard_ticket_moves'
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
               AND tablename = 'shipyard_ticket_moves'
            """
        )
        indexes = {name for (name,) in cursor.fetchall()}
        assert {
            "ix_shipyard_ticket_move_ticket",
            "ix_shipyard_ticket_move_warehouse",
        } <= indexes

        cursor.execute(
            """
            SELECT indexdef
              FROM pg_indexes
             WHERE schemaname = 'public'
               AND indexname = 'ix_shipyard_ticket_move_ticket'
            """
        )
        assert "(ticket_id, moved_at)" in cursor.fetchone()[0]
        cursor.execute(
            """
            SELECT indexdef
              FROM pg_indexes
             WHERE schemaname = 'public'
               AND indexname = 'ix_shipyard_ticket_move_warehouse'
            """
        )
        assert "(warehouse_id, moved_at)" in cursor.fetchone()[0]

        cursor.execute(
            """
            SELECT conname
              FROM pg_constraint
             WHERE conrelid = 'shipyard_ticket_moves'::regclass
            """
        )
        constraints = {name for (name,) in cursor.fetchall()}
        assert {
            "shipyard_ticket_move_reason",
            "shipyard_ticket_move_distinct_bins",
            "shipyard_ticket_moves_ticket_id_fkey",
            "shipyard_ticket_moves_to_bin_id_fkey",
            "shipyard_ticket_moves_warehouse_id_fkey",
        } <= constraints
        assert "shipyard_ticket_moves_from_bin_id_fkey" not in constraints

        cursor.execute(
            """
            SELECT confdeltype
              FROM pg_constraint
             WHERE conname = 'shipyard_ticket_moves_ticket_id_fkey'
            """
        )
        assert cursor.fetchone() == ("r",)  # ON DELETE RESTRICT
    finally:
        connection.close()


def test_schema_sql_declares_the_same_table_and_indexes():
    schema = SCHEMA_PATH.read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS shipyard_ticket_moves (" in schema
    assert (
        "CREATE INDEX IF NOT EXISTS ix_shipyard_ticket_move_ticket\n"
        "    ON shipyard_ticket_moves (ticket_id, moved_at);"
    ) in schema
    assert (
        "CREATE INDEX IF NOT EXISTS ix_shipyard_ticket_move_warehouse\n"
        "    ON shipyard_ticket_moves (warehouse_id, moved_at);"
    ) in schema
