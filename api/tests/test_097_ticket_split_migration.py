"""Migration 097 allows several cargo tickets per inbound line (B39 / D-25)."""

import os
from pathlib import Path

import psycopg2

MIGRATION_PATH = (
    Path(__file__).resolve().parents[2]
    / "db"
    / "migrations"
    / "097_shipyard_ticket_splits.sql"
)
SCHEMA_PATH = Path(__file__).resolve().parents[2] / "db" / "schema.sql"

SPLIT_COLUMNS = {
    "split_id": ("uuid", "NO"),
    "warehouse_id": ("integer", "NO"),
    "source_ticket_id": ("uuid", "NO"),
    "new_ticket_id": ("uuid", "NO"),
    "quantity": ("numeric", "NO"),
    "pallet_count": ("integer", "NO"),
    "source_balance_after": ("numeric", "NO"),
    "reason": ("character varying", "NO"),
    "split_by": ("character varying", "NO"),
    "split_at": ("timestamp with time zone", "NO"),
}


def _apply_migration(connection):
    connection.cursor().execute(MIGRATION_PATH.read_text(encoding="utf-8"))


def test_ticket_split_schema_is_created_and_idempotent():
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
               AND table_name = 'shipyard_ticket_splits'
            """
        )
        assert {
            row[0]: (row[1], row[2]) for row in cursor.fetchall()
        } == SPLIT_COLUMNS

        cursor.execute(
            """
            SELECT column_name, data_type, is_nullable, column_default
              FROM information_schema.columns
             WHERE table_schema = 'public'
               AND table_name = 'shipyard_cargo_tickets'
               AND column_name IN ('part_index', 'split_from_ticket_id')
            """
        )
        ticket_columns = {row[0]: row[1:] for row in cursor.fetchall()}
        assert ticket_columns["part_index"][:2] == ("integer", "NO")
        assert "1" in ticket_columns["part_index"][2]
        assert ticket_columns["split_from_ticket_id"][:2] == ("uuid", "YES")

        # The old one-ticket-per-line constraint must be gone, the new one in.
        cursor.execute(
            """
            SELECT conname, pg_get_constraintdef(oid)
              FROM pg_constraint
             WHERE conrelid = 'shipyard_cargo_tickets'::regclass
            """
        )
        constraints = dict(cursor.fetchall())
        assert "uq_shipyard_cargo_ticket_line" not in constraints
        assert "UNIQUE (inbound_line_id, part_index)" in (
            constraints["uq_shipyard_cargo_ticket_line_part"]
        )

        cursor.execute(
            """
            SELECT conname, pg_get_constraintdef(oid)
              FROM pg_constraint
             WHERE conrelid = 'shipyard_ticket_splits'::regclass
            """
        )
        split_constraints = dict(cursor.fetchall())
        assert "UNIQUE (new_ticket_id)" in (
            split_constraints["uq_shipyard_ticket_split_new"]
        )
        assert "quantity > (0)::numeric" in (
            split_constraints["shipyard_ticket_split_quantity"]
        )
        assert "pallet_count > 0" in (
            split_constraints["shipyard_ticket_split_pallets"]
        )
        assert "source_balance_after > (0)::numeric" in (
            split_constraints["shipyard_ticket_split_balance"]
        )
        sources = {
            name
            for name, definition in split_constraints.items()
            if "REFERENCES shipyard_cargo_tickets(ticket_id)" in definition
        }
        assert sources == {
            "shipyard_ticket_splits_source_ticket_id_fkey",
            "shipyard_ticket_splits_new_ticket_id_fkey",
        }

        cursor.execute(
            """
            SELECT indexname, indexdef
              FROM pg_indexes
             WHERE schemaname = 'public'
               AND indexname IN (
                   'ix_shipyard_ticket_split_source',
                   'ix_shipyard_ticket_split_warehouse'
               )
            """
        )
        index_defs = dict(cursor.fetchall())
        assert "(source_ticket_id, split_at)" in (
            index_defs["ix_shipyard_ticket_split_source"]
        )
        assert "(warehouse_id, split_at)" in (
            index_defs["ix_shipyard_ticket_split_warehouse"]
        )
    finally:
        connection.close()


def test_schema_sql_mirrors_migration_097():
    schema = SCHEMA_PATH.read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS shipyard_ticket_splits" in schema
    assert "part_index              INT NOT NULL DEFAULT 1" in schema
    assert "split_from_ticket_id    UUID" in schema
    assert "CONSTRAINT uq_shipyard_cargo_ticket_line_part" in schema
    assert "CONSTRAINT uq_shipyard_cargo_ticket_line UNIQUE (inbound_line_id)" not in (
        schema
    )
    assert "ix_shipyard_ticket_split_source" in schema
    assert "ix_shipyard_ticket_split_warehouse" in schema
