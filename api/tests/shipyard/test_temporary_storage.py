"""Temporary storage marker and relocation hints (B44 / D-28).

A ticket can be parked "temporarily" while its home bin is decided. The marker
is advisory: marking or clearing it must not move stock, change the ticket
status or write a ledger row. Bin lists also carry the zone type and the ships
a bin is currently reserved for, so the client can warn before relocating
cargo into another ship's fixed slot.
"""

import os
import uuid
from pathlib import Path

import psycopg2
import pytest

from db_test_context import get_raw_connection
from shipyard.helpers import (
    confirm_manifest,
    create_binding,
    create_zone_mapping,
    single_line_manifest_bytes,
    upload_manifest,
)

BINS_URL = "/api/shipyard/inventory/bins"
RECEIVING_BINS_URL = "/api/shipyard/inbound/receiving-bins"
TICKETS_URL = "/api/shipyard/inventory/tickets"
TICKET_URL = "/api/shipyard/inventory/tickets/{ticket_id}"
MOVE_URL = "/api/shipyard/inventory/tickets/{ticket_id}/move"

MIGRATION_PATH = (
    Path(__file__).resolve().parents[3]
    / "db"
    / "migrations"
    / "099_shipyard_temporary_storage.sql"
)
SCHEMA_PATH = Path(__file__).resolve().parents[3] / "db" / "schema.sql"


def _execute(query, params=None):
    conn = get_raw_connection()
    cursor = conn.cursor()
    cursor.execute(query, params)
    cursor.close()


def _sql(query, params=None):
    conn = get_raw_connection()
    cursor = conn.cursor()
    cursor.execute(query, params)
    rows = cursor.fetchall()
    cursor.close()
    return rows


def _create_bin(warehouse_id, *, zone_type="STORAGE", active=True):
    suffix = uuid.uuid4().hex[:8].upper()
    zone_code = f"ZT{suffix}"
    bin_code = f"BT{suffix}"
    zone_id = _sql(
        """
        INSERT INTO zones (warehouse_id, zone_code, zone_name, zone_type)
        VALUES (%s, %s, %s, %s)
        RETURNING zone_id
        """,
        (warehouse_id, zone_code, f"{zone_code} 区域", zone_type),
    )[0][0]
    bin_id = _sql(
        """
        INSERT INTO bins
            (zone_id, warehouse_id, bin_code, bin_barcode, bin_type,
             is_active, external_id)
        VALUES (%s, %s, %s, %s, 'Pickable', %s, gen_random_uuid())
        RETURNING bin_id
        """,
        (zone_id, warehouse_id, bin_code, bin_code, active),
    )[0][0]
    return {
        "bin_id": bin_id,
        "bin_code": bin_code,
        "zone_id": zone_id,
        "zone_code": zone_code,
        "zone_type": zone_type,
    }


def _create_ticket(client, headers, *, quantity=6):
    ship_no = f"H{uuid.uuid4().hex[:6].upper()}"
    create_binding(client, headers, ship_no)
    create_zone_mapping(client, headers, ship_no)
    preview = upload_manifest(
        client,
        headers,
        single_line_manifest_bytes(
            ship_no,
            quantity=quantity,
            material_code=f"MAT-{uuid.uuid4().hex[:8].upper()}",
        ),
        manifest_no=f"IN-B44-{uuid.uuid4().hex[:10]}",
    )
    assert preview.status_code == 201, preview.get_json()
    manifest_id = preview.get_json()["manifest"]["manifest_id"]
    confirmed = confirm_manifest(client, headers, manifest_id)
    return confirmed["tickets"][0]


def _set_status(ticket_id, status):
    _execute(
        """
        UPDATE shipyard_cargo_tickets
           SET status = %s,
               received_quantity = declared_quantity,
               on_hand_quantity = declared_quantity
         WHERE ticket_id = %s
        """,
        (status, ticket_id),
    )


def _in_stock_ticket(client, headers, *, quantity=6):
    ticket = _create_ticket(client, headers, quantity=quantity)
    _set_status(ticket["ticket_id"], "IN_STOCK")
    return ticket


def _move(client, headers, ticket_id, bin_id, *, reason="临时寄放", temporary=None):
    body = {"bin_id": bin_id, "reason": reason}
    if temporary is not None:
        body["temporary"] = temporary
    return client.post(
        MOVE_URL.format(ticket_id=ticket_id), json=body, headers=headers
    )


def _ticket_row(ticket_id):
    return _sql(
        """
        SELECT assigned_bin_id, status, on_hand_quantity,
               temporary_since, temporary_reason
          FROM shipyard_cargo_tickets
         WHERE ticket_id = %s
        """,
        (ticket_id,),
    )[0]


def _move_count(ticket_id):
    return _sql(
        "SELECT COUNT(*) FROM shipyard_ticket_moves WHERE ticket_id = %s",
        (ticket_id,),
    )[0][0]


def _ledger_count(ticket_id):
    return _sql(
        "SELECT COUNT(*) FROM shipyard_stock_ledger WHERE ticket_id = %s",
        (ticket_id,),
    )[0][0]


def _login(client, username, password):
    response = client.post(
        "/api/auth/login",
        json={"username": username, "password": password},
    )
    assert response.status_code == 200, response.get_json()
    return {"Authorization": f"Bearer {response.get_json()['token']}"}


def _create_role_user(client, admin_headers, *, role, page_keys, warehouse_ids):
    username = f"b44_{uuid.uuid4().hex[:8]}"
    password = "TempStore2026!"
    created = client.post(
        "/api/admin/users",
        json={
            "username": username,
            "password": password,
            "full_name": username,
            "role": role,
            "warehouse_ids": list(warehouse_ids),
        },
        headers=admin_headers,
    )
    assert created.status_code == 201, created.get_json()
    permissions = client.put(
        f"/api/admin/users/{created.get_json()['user_id']}/permissions",
        json={"page_keys": page_keys},
        headers=admin_headers,
    )
    assert permissions.status_code == 200, permissions.get_json()
    return _login(client, username, password)


def _manager(client, admin_headers, warehouse_ids=(1,)):
    return _create_role_user(
        client,
        admin_headers,
        role="SHIPYARD_MANAGER",
        page_keys=["dashboard", "inbound", "inventory"],
        warehouse_ids=warehouse_ids,
    )


def _bin_entry(client, headers, bin_id, *, url=BINS_URL):
    response = client.get(f"{url}?warehouse_id=1", headers=headers)
    assert response.status_code == 200, response.get_json()
    return next(
        item for item in response.get_json()["bins"] if item["bin_id"] == bin_id
    )


@pytest.mark.skipif(
    not os.environ.get("DATABASE_URL"), reason="needs a live database"
)
def test_migration_099_is_idempotent_and_adds_the_marker():
    connection = psycopg2.connect(os.environ["DATABASE_URL"])
    connection.autocommit = True
    try:
        # Both runs must succeed: re-applying the migration is a no-op.
        migration = MIGRATION_PATH.read_text(encoding="utf-8")
        connection.cursor().execute(migration)
        connection.cursor().execute(migration)

        cursor = connection.cursor()
        cursor.execute(
            """
            SELECT column_name, data_type, is_nullable, character_maximum_length
              FROM information_schema.columns
             WHERE table_schema = 'public'
               AND table_name = 'shipyard_cargo_tickets'
               AND column_name IN ('temporary_since', 'temporary_reason')
            """
        )
        columns = {row[0]: row[1:] for row in cursor.fetchall()}
        assert columns["temporary_since"] == (
            "timestamp with time zone",
            "YES",
            None,
        )
        assert columns["temporary_reason"] == (
            "character varying",
            "YES",
            500,
        )

        cursor.execute(
            """
            SELECT pg_get_constraintdef(oid)
              FROM pg_constraint
             WHERE conname = 'shipyard_cargo_ticket_temporary_pair'
               AND conrelid = 'shipyard_cargo_tickets'::regclass
            """
        )
        definition = cursor.fetchone()[0]
        assert "temporary_since IS NULL" in definition
        assert "temporary_reason IS NULL" in definition
        assert "btrim" in definition

        cursor.execute(
            """
            SELECT indexdef
              FROM pg_indexes
             WHERE schemaname = 'public'
               AND indexname = 'ix_shipyard_cargo_ticket_temporary'
            """
        )
        index_def = cursor.fetchone()[0]
        assert "(temporary_since)" in index_def
        assert "WHERE (temporary_since IS NOT NULL)" in index_def
    finally:
        connection.close()


def test_schema_sql_mirrors_migration_099():
    schema = SCHEMA_PATH.read_text(encoding="utf-8")
    assert "temporary_since         TIMESTAMPTZ" in schema
    assert "temporary_reason        VARCHAR(500)" in schema
    assert "CONSTRAINT shipyard_cargo_ticket_temporary_pair" in schema
    assert "ix_shipyard_cargo_ticket_temporary" in schema
    assert "WHERE temporary_since IS NOT NULL" in schema


def test_marking_temporary_writes_both_fields_and_leaves_stock_alone(
    client, auth_headers
):
    ticket = _in_stock_ticket(client, auth_headers)
    target = _create_bin(1)
    before = _ticket_row(ticket["ticket_id"])
    ledger_before = _ledger_count(ticket["ticket_id"])
    assert _move_count(ticket["ticket_id"]) == 0

    response = _move(
        client,
        auth_headers,
        ticket["ticket_id"],
        target["bin_id"],
        reason="  等定置确认  ",
        temporary=True,
    )

    assert response.status_code == 200, response.get_json()
    payload = response.get_json()
    updated = payload["ticket"]
    assert updated["temporary_since"]
    assert updated["temporary_reason"] == "等定置确认"
    assert updated["zone_type"] == "STORAGE"

    row = _ticket_row(ticket["ticket_id"])
    assert row[0] == target["bin_id"]
    assert row[3] is not None
    assert row[4] == "等定置确认"

    # 反证: the marker is metadata only -- status, on-hand and the ledger are
    # exactly what they were, and the move still wrote a single move row.
    assert row[1] == before[1]
    assert row[2] == before[2]
    assert _ledger_count(ticket["ticket_id"]) == ledger_before
    assert _move_count(ticket["ticket_id"]) == 1

    detail = client.get(
        f"{TICKET_URL.format(ticket_id=ticket['ticket_id'])}?warehouse_id=1",
        headers=auth_headers,
    )
    assert detail.status_code == 200
    assert detail.get_json()["temporary_reason"] == "等定置确认"


def test_temporary_false_clears_the_marker(client, auth_headers):
    ticket = _in_stock_ticket(client, auth_headers)
    first = _create_bin(1)
    second = _create_bin(1)
    assert (
        _move(
            client,
            auth_headers,
            ticket["ticket_id"],
            first["bin_id"],
            temporary=True,
        ).status_code
        == 200
    )

    response = _move(
        client, auth_headers, ticket["ticket_id"], second["bin_id"], temporary=False
    )

    assert response.status_code == 200, response.get_json()
    assert response.get_json()["ticket"]["temporary_since"] is None
    assert response.get_json()["ticket"]["temporary_reason"] is None
    row = _ticket_row(ticket["ticket_id"])
    assert row[0] == second["bin_id"]
    assert row[3] is None
    assert row[4] is None
    assert _move_count(ticket["ticket_id"]) == 2


def test_omitting_temporary_keeps_an_existing_marker(client, auth_headers):
    ticket = _in_stock_ticket(client, auth_headers)
    first = _create_bin(1)
    second = _create_bin(1)
    assert (
        _move(
            client,
            auth_headers,
            ticket["ticket_id"],
            first["bin_id"],
            reason="临时寄放",
            temporary=True,
        ).status_code
        == 200
    )
    marked = _ticket_row(ticket["ticket_id"])

    response = _move(
        client, auth_headers, ticket["ticket_id"], second["bin_id"], reason="换个位置"
    )

    assert response.status_code == 200, response.get_json()
    row = _ticket_row(ticket["ticket_id"])
    assert row[3] == marked[3]
    assert row[4] == "临时寄放"
    assert response.get_json()["ticket"]["temporary_since"]


def test_blank_reason_is_rejected_and_keeps_the_marker(client, auth_headers):
    ticket = _in_stock_ticket(client, auth_headers)
    target = _create_bin(1)

    response = _move(
        client,
        auth_headers,
        ticket["ticket_id"],
        target["bin_id"],
        reason="   ",
        temporary=True,
    )

    assert response.status_code == 400, response.get_json()
    row = _ticket_row(ticket["ticket_id"])
    assert row[0] != target["bin_id"]
    assert row[3] is None
    assert row[4] is None
    assert _move_count(ticket["ticket_id"]) == 0


def test_ticket_list_filters_by_temporary(client, auth_headers):
    marked = _in_stock_ticket(client, auth_headers)
    plain = _in_stock_ticket(client, auth_headers)
    target = _create_bin(1)
    assert (
        _move(
            client,
            auth_headers,
            marked["ticket_id"],
            target["bin_id"],
            temporary=True,
        ).status_code
        == 200
    )

    only_temporary = client.get(
        f"{TICKETS_URL}?warehouse_id=1&temporary=true", headers=auth_headers
    )
    assert only_temporary.status_code == 200, only_temporary.get_json()
    temporary_items = only_temporary.get_json()["items"]
    temporary_ids = {item["ticket_id"] for item in temporary_items}
    assert marked["ticket_id"] in temporary_ids
    assert plain["ticket_id"] not in temporary_ids
    marked_item = next(
        item for item in temporary_items if item["ticket_id"] == marked["ticket_id"]
    )
    assert marked_item["temporary_reason"] == "临时寄放"
    assert marked_item["zone_type"] == "STORAGE"

    only_plain = client.get(
        f"{TICKETS_URL}?warehouse_id=1&temporary=false", headers=auth_headers
    )
    assert only_plain.status_code == 200
    plain_ids = {item["ticket_id"] for item in only_plain.get_json()["items"]}
    assert plain["ticket_id"] in plain_ids
    assert marked["ticket_id"] not in plain_ids

    unfiltered = client.get(
        f"{TICKETS_URL}?warehouse_id=1", headers=auth_headers
    )
    assert unfiltered.status_code == 200
    all_ids = {item["ticket_id"] for item in unfiltered.get_json()["items"]}
    assert {marked["ticket_id"], plain["ticket_id"]} <= all_ids


def test_invalid_temporary_filter_is_rejected(client, auth_headers):
    response = client.get(
        f"{TICKETS_URL}?warehouse_id=1&temporary=maybe", headers=auth_headers
    )

    assert response.status_code == 400, response.get_json()
    assert response.get_json() == {"error": "invalid_temporary"}


def test_bin_lists_expose_zone_type_and_only_live_mapped_ship_nos(
    client, auth_headers
):
    bin_row = _create_bin(1, zone_type="STAGING")
    suffix = uuid.uuid4().hex[:6].upper()
    live_ship = f"B44-{suffix}-LIVE"
    blocked_ship = f"B44-{suffix}-INACTIVE"
    expired_ship = f"B44-{suffix}-EXPIRED"
    # A live mapping, an inactive one and one whose window has already closed.
    _execute(
        """
        INSERT INTO shipyard_zone_ship_mappings
            (bin_id, ship_no, is_primary, status, effective_from, effective_to)
        VALUES
            (%s, %s, FALSE, 'ACTIVE', NOW() - INTERVAL '1 day', NULL),
            (%s, %s, FALSE, 'INACTIVE', NOW() - INTERVAL '1 day', NULL),
            (%s, %s, FALSE, 'ACTIVE',
             NOW() - INTERVAL '10 days', NOW() - INTERVAL '1 day')
        """,
        (
            bin_row["bin_id"],
            live_ship,
            bin_row["bin_id"],
            blocked_ship,
            bin_row["bin_id"],
            expired_ship,
        ),
    )

    for url in (BINS_URL, RECEIVING_BINS_URL):
        entry = _bin_entry(client, auth_headers, bin_row["bin_id"], url=url)
        assert entry["zone_type"] == "STAGING"
        assert entry["mapped_ship_nos"] == [live_ship]


def test_temporary_move_keeps_warehouse_and_role_rules(client, auth_headers):
    ticket = _in_stock_ticket(client, auth_headers)
    target = _create_bin(2)
    foreign_manager = _manager(client, auth_headers, warehouse_ids=(2,))

    cross_warehouse = _move(
        client,
        foreign_manager,
        ticket["ticket_id"],
        target["bin_id"],
        temporary=True,
    )
    assert cross_warehouse.status_code == 403, cross_warehouse.get_json()
    assert cross_warehouse.get_json()["error"] == "Access denied for this warehouse"

    viewer = _create_role_user(
        client,
        auth_headers,
        role="VIEWER",
        page_keys=["dashboard", "inbound", "inventory"],
        warehouse_ids=(1,),
    )
    forbidden = _move(
        client, viewer, ticket["ticket_id"], target["bin_id"], temporary=True
    )
    assert forbidden.status_code == 403, forbidden.get_json()
    assert forbidden.get_json()["error"] == "role_forbidden"

    row = _ticket_row(ticket["ticket_id"])
    assert row[3] is None
    assert _move_count(ticket["ticket_id"]) == 0
