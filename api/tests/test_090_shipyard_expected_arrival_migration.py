"""Migration 090 adds the expected arrival date to inbound manifests."""

import os
from pathlib import Path

import psycopg2

MIGRATION_PATH = (
    Path(__file__).resolve().parents[2]
    / "db"
    / "migrations"
    / "090_shipyard_expected_arrival.sql"
)
SCHEMA_PATH = Path(__file__).resolve().parents[2] / "db" / "schema.sql"


def _apply_migration(connection):
    connection.cursor().execute(MIGRATION_PATH.read_text(encoding="utf-8"))


def test_expected_arrival_column_and_index_exist_and_migration_is_idempotent():
    connection = psycopg2.connect(os.environ["DATABASE_URL"])
    connection.autocommit = True
    try:
        # Both runs must succeed: re-applying the migration is a no-op.
        _apply_migration(connection)
        _apply_migration(connection)

        cursor = connection.cursor()
        cursor.execute(
            """
            SELECT data_type, is_nullable
              FROM information_schema.columns
             WHERE table_schema = 'public'
               AND table_name = 'shipyard_inbound_manifests'
               AND column_name = 'expected_arrival_date'
            """
        )
        assert cursor.fetchone() == ("date", "YES")
        cursor.execute(
            """
            SELECT indexdef
              FROM pg_indexes
             WHERE schemaname = 'public'
               AND indexname = 'ix_shipyard_inbound_manifest_arrival'
            """
        )
        indexdef = cursor.fetchall()
        assert len(indexdef) == 1
        assert "expected_arrival_date" in indexdef[0][0]
        assert "(warehouse_id, expected_arrival_date)" in indexdef[0][0]
    finally:
        connection.close()


def test_schema_sql_declares_the_same_column_and_index():
    schema = SCHEMA_PATH.read_text(encoding="utf-8")
    manifest_table = schema.split(
        "CREATE TABLE IF NOT EXISTS shipyard_inbound_manifests (", 1
    )[1].split(");", 1)[0]
    assert "expected_arrival_date   DATE," in manifest_table
    assert (
        "CREATE INDEX IF NOT EXISTS ix_shipyard_inbound_manifest_arrival\n"
        "    ON shipyard_inbound_manifests (warehouse_id, expected_arrival_date);"
    ) in schema
