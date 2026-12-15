"""Migration 098 lets a loaded order be unloaded and loaded again (B41 / D-26)."""

import os
from pathlib import Path

import psycopg2

MIGRATION_PATH = (
    Path(__file__).resolve().parents[2]
    / "db"
    / "migrations"
    / "098_shipyard_outbound_unload.sql"
)
SCHEMA_PATH = Path(__file__).resolve().parents[2] / "db" / "schema.sql"

VOID_COLUMNS = {
    "voided_at": ("timestamp with time zone", "YES"),
    "voided_by": ("character varying", "YES"),
    "void_reason": ("character varying", "YES"),
}


def _apply_migration(connection):
    connection.cursor().execute(MIGRATION_PATH.read_text(encoding="utf-8"))


def test_unload_schema_is_created_and_idempotent():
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
               AND table_name = 'shipyard_outbound_loading_confirmations'
               AND column_name IN ('voided_at', 'voided_by', 'void_reason')
            """
        )
        assert {
            row[0]: (row[1], row[2]) for row in cursor.fetchall()
        } == VOID_COLUMNS

        # The two unique rules must now be partial indexes over live rows only.
        cursor.execute(
            """
            SELECT indexname, indexdef
              FROM pg_indexes
             WHERE schemaname = 'public'
               AND indexname IN (
                   'uq_shipyard_outbound_loading_order',
                   'uq_shipyard_outbound_loading_idempotency'
               )
            """
        )
        index_defs = dict(cursor.fetchall())
        assert "(outbound_order_id)" in (
            index_defs["uq_shipyard_outbound_loading_order"]
        )
        assert "WHERE (voided_at IS NULL)" in (
            index_defs["uq_shipyard_outbound_loading_order"]
        )
        assert "(outbound_order_id, idempotency_key)" in (
            index_defs["uq_shipyard_outbound_loading_idempotency"]
        )
        assert "WHERE (voided_at IS NULL)" in (
            index_defs["uq_shipyard_outbound_loading_idempotency"]
        )

        cursor.execute(
            """
            SELECT conname
              FROM pg_constraint
             WHERE conrelid =
                   'shipyard_outbound_loading_confirmations'::regclass
            """
        )
        constraints = {row[0] for row in cursor.fetchall()}
        assert "uq_shipyard_outbound_loading_order" not in constraints
        assert "uq_shipyard_outbound_loading_idempotency" not in constraints
    finally:
        connection.close()


def test_schema_sql_mirrors_migration_098():
    schema = SCHEMA_PATH.read_text(encoding="utf-8")
    assert "voided_at                TIMESTAMPTZ," in schema
    assert "voided_by                VARCHAR(100)," in schema
    assert "void_reason              VARCHAR(500)" in schema
    assert "CONSTRAINT uq_shipyard_outbound_loading_order" not in schema
    assert "CONSTRAINT uq_shipyard_outbound_loading_idempotency" not in schema
    assert "CREATE UNIQUE INDEX IF NOT EXISTS uq_shipyard_outbound_loading_order" in (
        schema
    )
    assert (
        "CREATE UNIQUE INDEX IF NOT EXISTS"
        " uq_shipyard_outbound_loading_idempotency"
    ) in schema
    assert schema.count("WHERE voided_at IS NULL;") == 2
