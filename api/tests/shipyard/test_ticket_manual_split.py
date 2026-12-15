"""Manual in-stock ticket split by pallet selection (B68 / D-44).

An in-stock cargo ticket can be split into two tickets by naming the pallets
that leave. The moved quantity is the sum of the selected pallets' shares of
the ticket's on-hand quantity; the source keeps the rest, so ``SUM`` of the
three quantities over the line is conserved. The selected pallet rows move to
the new ticket, which keeps the same inbound line, bin, location and status and
gets the next ``part_index`` with ``split_from_ticket_id`` pointing at the
source. One ``shipyard_ticket_splits`` row and one audit entry are written; no
stock ledger row is booked because the stock was already received.

Receipt-time automatic splits (``test_ticket_split.py``) are untouched.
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

SPLIT_URL = "/api/shipyard/inbound/tickets/{ticket_id}/split"
AUDIT_ACTION = "SHIPYARD_TICKET_SPLIT"

MIGRATION_PATH = (
    Path(__file__).resolve().parents[3]
    / "db"
    / "migrations"
    / "106_shipyard_quarantine.sql"
)


# --------------------------------------------------------------------------- #
# schema / SQL helpers
# --------------------------------------------------------------------------- #


def _apply_quarantine_migration():
    """Re-assert migration 106 (QUARANTINED status) whatever ran before us."""

    connection = psycopg2.connect(os.environ["DATABASE_URL"])
    connection.autocommit = True
    try:
        cursor = connection.cursor()
        migration = MIGRATION_PATH.read_text(encoding="utf-8")
        cursor.execute(migration)
        cursor.execute(migration)
        cursor.close()
    finally:
        connection.close()


@pytest.fixture(scope="module", autouse=True)
def _current_quarantine_schema():
    _apply_quarantine_migration()
    yield
    _apply_quarantine_migration()


def _sql(query, params=None):
    conn = get_raw_connection()
    cursor = conn.cursor()
    cursor.execute(query, params)
    rows = cursor.fetchall()
    cursor.close()
    return rows


def _one(query, params=None):
    return _sql(query, params)[0]


def _execute(query, params=None):
    conn = get_raw_connection()
    cursor = conn.cursor()
    cursor.execute(query, params)
    cursor.close()


def _login(client, username, password):
    response = client.post(
        "/api/auth/login",
        json={"username": username, "password": password},
    )
    assert response.status_code == 200, response.get_json()
    return {"Authorization": f"Bearer {response.get_json()['token']}"}


def _create_role_user(
    client, admin_headers, *, role, page_keys, warehouse_ids
):
    username = f"split-{uuid.uuid4().hex[:12]}"
    password = "RoleDemo2026!"
    created = client.post(
        "/api/admin/users",
        json={
            "username": username,
            "password": password,
            "full_name": f"{role} split",
            "role": role,
            "warehouse_ids": warehouse_ids,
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


# --------------------------------------------------------------------------- #
# ticket fixtures
# --------------------------------------------------------------------------- #


def _create_ticket(
    client, headers, *, quantity=9, pallets=3, status="IN_STOCK", suffixes=None
):
    ship_no = f"H{uuid.uuid4().hex[:8].upper()}"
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
        manifest_no=f"IN-B68-{uuid.uuid4().hex[:10]}",
    )
    assert preview.status_code == 201, preview.get_json()
    manifest_id = preview.get_json()["manifest"]["manifest_id"]
    confirmed = confirm_manifest(client, headers, manifest_id)
    ticket = confirmed["tickets"][0]
    ticket["ship_no"] = ship_no
    ticket["manifest_id"] = manifest_id
    _execute(
        """
        UPDATE shipyard_cargo_tickets
           SET expected_pallet_count = %s,
               status = %s,
               received_quantity = declared_quantity,
               on_hand_quantity = declared_quantity
         WHERE ticket_id = %s
        """,
        (pallets, status, ticket["ticket_id"]),
    )
    suffixes = suffixes or [f"1-{index}" for index in range(1, pallets + 1)]
    for suffix in suffixes:
        _execute(
            """
            INSERT INTO shipyard_pallet_units
                (ticket_id, tag_suffix, status, received_by, received_at)
            VALUES (%s, %s, 'STORED', 'admin', NOW())
            """,
            (ticket["ticket_id"], suffix),
        )
    return ticket


def _split(client, headers, ticket_id, suffixes, *, reason="急单先提两托"):
    return client.post(
        SPLIT_URL.format(ticket_id=ticket_id),
        json={"tag_suffixes": list(suffixes), "reason": reason},
        headers=headers,
    )


def _ticket_row(ticket_id):
    return _one(
        """
        SELECT declared_quantity, received_quantity, on_hand_quantity,
               assigned_bin_id, location_path_snapshot, status,
               expected_pallet_count, part_index, split_from_ticket_id,
               stock_lot_number, shortage_status, inbound_line_id
          FROM shipyard_cargo_tickets
         WHERE ticket_id = %s
        """,
        (ticket_id,),
    )


def _pallets_of(ticket_id):
    return [
        row[0]
        for row in _sql(
            """
            SELECT tag_suffix FROM shipyard_pallet_units
             WHERE ticket_id = %s
             ORDER BY tag_suffix
            """,
            (ticket_id,),
        )
    ]


def _split_rows(source_ticket_id):
    return _sql(
        """
        SELECT split_id, new_ticket_id, quantity, pallet_count,
               source_balance_after, reason, split_by, warehouse_id
          FROM shipyard_ticket_splits
         WHERE source_ticket_id = %s
         ORDER BY split_at, split_id
        """,
        (source_ticket_id,),
    )


def _audit_rows(split_id):
    return _sql(
        """
        SELECT details FROM audit_log
         WHERE action_type = %s
           AND details->>'split_id' = %s
        """,
        (AUDIT_ACTION, str(split_id)),
    )


# --------------------------------------------------------------------------- #
# happy path
# --------------------------------------------------------------------------- #


def test_manual_split_two_of_three_pallets_conserves_quantities(
    client, auth_headers
):
    ticket = _create_ticket(client, auth_headers, quantity=9, pallets=3)
    before = _ticket_row(ticket["ticket_id"])

    response = _split(
        client, auth_headers, ticket["ticket_id"], ["1-1", "1-2"],
        reason="  急单先提两托  ",
    )
    assert response.status_code == 200, response.get_json()
    data = response.get_json()

    split = data["split"]
    assert split["quantity"] == "6.000"
    assert split["pallet_count"] == 2
    assert split["source_balance_after"] == "3.000"
    assert split["tag_suffixes"] == ["1-1", "1-2"]
    assert split["bin_id"] == before[3]
    assert split["location_path_snapshot"] == before[4]
    assert split["reason"] == "急单先提两托"
    assert split["split_by"] == "admin"
    assert split["part_index"] == 2
    assert split["split_at"]
    new_ticket_id = split["new_ticket_id"]
    assert new_ticket_id != ticket["ticket_id"]

    source = data["source_ticket"]
    assert source["ticket_id"] == ticket["ticket_id"]
    assert source["declared_quantity"] == "3.000"
    assert source["received_quantity"] == "3.000"
    assert source["on_hand_quantity"] == "3.000"
    assert source["status"] == "IN_STOCK"
    assert source["pallet_count"] == 1
    assert source["tag_suffixes"] == ["1-3"]
    assert source["expected_pallet_count"] == 1

    new = data["new_ticket"]
    assert new["ticket_id"] == new_ticket_id
    assert new["declared_quantity"] == "6.000"
    assert new["received_quantity"] == "6.000"
    assert new["on_hand_quantity"] == "6.000"
    assert new["status"] == "IN_STOCK"
    assert new["bin_id"] == before[3]
    assert new["location_path"] == before[4]
    assert new["pallet_count"] == 2
    assert new["tag_suffixes"] == ["1-1", "1-2"]
    assert new["expected_pallet_count"] == 2
    assert new["ship_no"] == ticket["ship_no"]

    source_row = _ticket_row(ticket["ticket_id"])
    new_row = _ticket_row(new_ticket_id)
    assert list(source_row[:3]) == [3, 3, 3]
    assert list(new_row[:3]) == [6, 6, 6]
    # SUM over the line's tickets is conserved on all three axes.
    for axis in range(3):
        assert source_row[axis] + new_row[axis] == before[axis]
    assert new_row[0] + source_row[0] == 9
    assert source_row[5] == "IN_STOCK" and new_row[5] == "IN_STOCK"
    assert source_row[6] == 1 and new_row[6] == 2
    assert source_row[7] == 1 and new_row[7] == 2
    assert str(new_row[8]) == ticket["ticket_id"]
    assert new_row[9] != source_row[9]  # unique stock lot per ticket
    assert new_row[11] == source_row[11]  # same inbound line
    assert new_row[3] == before[3] and new_row[4] == before[4]
    assert new_row[10] == "NONE"
    assert source_row[10] == "NONE"

    assert _pallets_of(ticket["ticket_id"]) == ["1-3"]
    assert _pallets_of(new_ticket_id) == ["1-1", "1-2"]

    splits = _split_rows(ticket["ticket_id"])
    assert len(splits) == 1
    assert splits[0][1] == uuid.UUID(new_ticket_id)
    assert splits[0][2] == 6 and splits[0][3] == 2 and splits[0][4] == 3
    assert splits[0][5] == "急单先提两托"
    assert splits[0][6] == "admin" and splits[0][7] == 1

    audit = _audit_rows(split["split_id"])
    assert len(audit) == 1
    details = audit[0][0]
    assert details["quantity"] == "6.000"
    assert details["pallet_count"] == 2
    assert details["tag_suffixes"] == ["1-1", "1-2"]
    assert details["source_ticket_id"] == ticket["ticket_id"]
    assert details["new_ticket_id"] == new_ticket_id
    assert details["source_balance_after"] == "3.000"
    assert details["reason"] == "急单先提两托"
    assert details["source_ticket_status"] == "IN_STOCK"

    ledger_rows = _sql(
        """
        SELECT COUNT(*) FROM shipyard_stock_ledger
         WHERE ticket_id IN (%s, %s)
        """,
        (ticket["ticket_id"], new_ticket_id),
    )
    assert ledger_rows[0][0] == 0


def test_manual_split_last_pallet_takes_rounding_remainder(client, auth_headers):
    ticket = _create_ticket(client, auth_headers, quantity=10, pallets=3)

    response = _split(client, auth_headers, ticket["ticket_id"], ["1-3"])
    assert response.status_code == 200, response.get_json()
    data = response.get_json()
    # 10 / 3 -> 3.333 + 3.333 + 3.334; suffix "1-3" is the last in order.
    assert data["split"]["quantity"] == "3.334"
    assert data["split"]["source_balance_after"] == "6.666"
    assert data["source_ticket"]["on_hand_quantity"] == "6.666"
    assert data["new_ticket"]["on_hand_quantity"] == "3.334"


def test_manual_split_works_on_partial_ticket(client, auth_headers):
    ticket = _create_ticket(client, auth_headers, quantity=9, pallets=3)
    _execute(
        """
        UPDATE shipyard_cargo_tickets
           SET status = 'PARTIAL',
               received_quantity = 6,
               on_hand_quantity = 6
         WHERE ticket_id = %s
        """,
        (ticket["ticket_id"],),
    )

    response = _split(client, auth_headers, ticket["ticket_id"], ["1-1"])
    assert response.status_code == 200, response.get_json()
    data = response.get_json()
    assert data["split"]["quantity"] == "2.000"
    assert data["source_ticket"]["status"] == "PARTIAL"
    assert data["new_ticket"]["status"] == "PARTIAL"
    source = _ticket_row(ticket["ticket_id"])
    new = _ticket_row(data["new_ticket"]["ticket_id"])
    # declared / received / on-hand each shrink by the moved share (6 / 3).
    assert list(source[:3]) == [7, 4, 4]
    assert list(new[:3]) == [2, 2, 2]
    assert source[0] >= source[1] >= source[2]


# --------------------------------------------------------------------------- #
# invalid selections
# --------------------------------------------------------------------------- #


def test_manual_split_rejects_selecting_every_pallet(client, auth_headers):
    ticket = _create_ticket(client, auth_headers, quantity=9, pallets=3)
    before = _ticket_row(ticket["ticket_id"])

    response = _split(
        client, auth_headers, ticket["ticket_id"], ["1-1", "1-2", "1-3"]
    )
    assert response.status_code == 400, response.get_json()
    body = response.get_json()
    assert body["error"] == "ticket_split_selection_invalid"
    assert body["ticket_id"] == ticket["ticket_id"]
    assert _ticket_row(ticket["ticket_id"]) == before
    assert _pallets_of(ticket["ticket_id"]) == ["1-1", "1-2", "1-3"]
    assert _split_rows(ticket["ticket_id"]) == []


def test_manual_split_rejects_single_pallet_ticket(client, auth_headers):
    ticket = _create_ticket(client, auth_headers, quantity=5, pallets=1)

    response = _split(client, auth_headers, ticket["ticket_id"], ["1-1"])
    assert response.status_code == 400, response.get_json()
    assert response.get_json()["error"] == "ticket_split_selection_invalid"
    assert _split_rows(ticket["ticket_id"]) == []


def test_manual_split_rejects_duplicate_suffix(client, auth_headers):
    ticket = _create_ticket(client, auth_headers, quantity=9, pallets=3)

    response = _split(
        client, auth_headers, ticket["ticket_id"], ["1-1", "1-1"]
    )
    assert response.status_code == 400, response.get_json()
    body = response.get_json()
    assert body["error"] == "ticket_split_selection_invalid"
    assert body["tag_suffix"] == "1-1"
    assert _split_rows(ticket["ticket_id"]) == []


def test_manual_split_rejects_unknown_suffix(client, auth_headers):
    ticket = _create_ticket(client, auth_headers, quantity=9, pallets=3)

    response = _split(client, auth_headers, ticket["ticket_id"], ["1-9"])
    assert response.status_code == 400, response.get_json()
    body = response.get_json()
    assert body["error"] == "ticket_split_selection_invalid"
    assert body["tag_suffix"] == "1-9"
    assert body["available_tag_suffixes"] == ["1-1", "1-2", "1-3"]


def test_manual_split_rejects_suffix_of_another_ticket(client, auth_headers):
    ticket = _create_ticket(client, auth_headers, quantity=9, pallets=3)
    other = _create_ticket(
        client, auth_headers, quantity=6, pallets=3,
        suffixes=["2-1", "2-2", "2-3"],
    )

    response = _split(client, auth_headers, ticket["ticket_id"], ["2-1"])
    assert response.status_code == 400, response.get_json()
    assert response.get_json()["error"] == "ticket_split_selection_invalid"
    assert _pallets_of(other["ticket_id"]) == ["2-1", "2-2", "2-3"]
    assert _split_rows(other["ticket_id"]) == []


@pytest.mark.parametrize(
    "body",
    [
        {"tag_suffixes": [], "reason": "急单"},
        {"tag_suffixes": ["1-1"], "reason": "   "},
        {"tag_suffixes": ["1-1"]},
    ],
)
def test_manual_split_rejects_invalid_body(client, auth_headers, body):
    ticket = _create_ticket(client, auth_headers, quantity=9, pallets=3)

    response = client.post(
        SPLIT_URL.format(ticket_id=ticket["ticket_id"]),
        json=body,
        headers=auth_headers,
    )
    assert response.status_code == 400, response.get_json()
    assert response.get_json()["error"] == "validation_error"
    assert _split_rows(ticket["ticket_id"]) == []


# --------------------------------------------------------------------------- #
# states and permissions
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "status", ["QUARANTINED", "ALLOCATED", "OUTBOUND", "EXPECTED"]
)
def test_manual_split_rejects_ticket_state_that_cannot_split(
    client, auth_headers, status
):
    ticket = _create_ticket(
        client, auth_headers, quantity=9, pallets=3, status=status
    )
    before = _ticket_row(ticket["ticket_id"])

    response = _split(client, auth_headers, ticket["ticket_id"], ["1-1"])
    assert response.status_code == 409, response.get_json()
    body = response.get_json()
    assert body["error"] == "ticket_state_conflict"
    assert body["status"] == status
    assert body["allowed_statuses"] == ["IN_STOCK", "PARTIAL"]
    assert _ticket_row(ticket["ticket_id"]) == before
    assert _split_rows(ticket["ticket_id"]) == []


def test_manual_split_rejects_foreign_warehouse_and_missing_ticket(
    client, auth_headers
):
    ticket = _create_ticket(client, auth_headers, quantity=9, pallets=3)
    foreign_manager = _create_role_user(
        client,
        auth_headers,
        role="SHIPYARD_MANAGER",
        page_keys=["inventory"],
        warehouse_ids=[2],
    )

    denied = _split(
        client, foreign_manager, ticket["ticket_id"], ["1-1"]
    )
    assert denied.status_code == 403, denied.get_json()
    assert denied.get_json()["error"] == "Access denied for this warehouse"
    assert _split_rows(ticket["ticket_id"]) == []

    missing = _split(client, auth_headers, uuid.uuid4(), ["1-1"])
    assert missing.status_code == 404, missing.get_json()
    assert missing.get_json()["error"] == "ticket_not_found"


def test_manual_split_requires_manager_role_and_inventory_page(
    client, auth_headers
):
    ticket = _create_ticket(client, auth_headers, quantity=9, pallets=3)
    receiver = _create_role_user(
        client,
        auth_headers,
        role="RECEIVER",
        page_keys=["inventory"],
        warehouse_ids=[1],
    )
    no_page_manager = _create_role_user(
        client,
        auth_headers,
        role="SHIPYARD_MANAGER",
        page_keys=["dashboard"],
        warehouse_ids=[1],
    )

    forbidden_role = _split(client, receiver, ticket["ticket_id"], ["1-1"])
    assert forbidden_role.status_code == 403, forbidden_role.get_json()
    assert forbidden_role.get_json()["error"] == "role_forbidden"
    assert forbidden_role.get_json()["required_roles"] == ["SHIPYARD_MANAGER"]

    forbidden_page = _split(
        client, no_page_manager, ticket["ticket_id"], ["1-1"]
    )
    assert forbidden_page.status_code == 403, forbidden_page.get_json()
    assert forbidden_page.get_json() == {
        "error": "Permission denied",
        "page_key": "inventory",
    }
    assert _split_rows(ticket["ticket_id"]) == []


# --------------------------------------------------------------------------- #
# downstream behaviour and repeated splits
# --------------------------------------------------------------------------- #


def test_manual_split_both_tickets_are_allocation_candidates(
    client, auth_headers
):
    ticket = _create_ticket(client, auth_headers, quantity=9, pallets=3)

    response = _split(
        client, auth_headers, ticket["ticket_id"], ["1-1", "1-2"]
    )
    assert response.status_code == 200, response.get_json()
    new_ticket_id = response.get_json()["split"]["new_ticket_id"]
    line_id = _ticket_row(ticket["ticket_id"])[11]

    candidates = _sql(
        """
        SELECT t.ticket_id
          FROM shipyard_cargo_tickets t
          JOIN shipyard_inbound_lines l
            ON l.line_id = t.inbound_line_id
          JOIN shipyard_inbound_manifests im
            ON im.manifest_id = l.manifest_id
         WHERE im.warehouse_id = 1
           AND t.status IN ('IN_STOCK', 'PARTIAL')
           AND t.on_hand_quantity > 0
           AND t.inbound_line_id = %s
           AND NOT EXISTS (
               SELECT 1 FROM shipyard_outbound_tasks ot
                WHERE ot.ticket_id = t.ticket_id
                  AND ot.status = ANY(
                      ARRAY['PENDING', 'ALLOCATED', 'IN_PROGRESS']
                  )
           )
         ORDER BY t.ticket_id
        """,
        (line_id,),
    )
    assert {str(row[0]) for row in candidates} == {
        ticket["ticket_id"],
        new_ticket_id,
    }


def test_manual_split_again_increments_part_index(client, auth_headers):
    ticket = _create_ticket(client, auth_headers, quantity=9, pallets=3)
    first = _split(
        client, auth_headers, ticket["ticket_id"], ["1-1", "1-2"]
    )
    assert first.status_code == 200, first.get_json()
    new_ticket_id = first.get_json()["split"]["new_ticket_id"]

    second = _split(client, auth_headers, new_ticket_id, ["1-1"])
    assert second.status_code == 200, second.get_json()
    assert second.get_json()["split"]["quantity"] == "3.000"
    assert second.get_json()["split"]["part_index"] == 3

    line_id = _ticket_row(ticket["ticket_id"])[11]
    parts = _sql(
        """
        SELECT part_index, ticket_id, split_from_ticket_id,
               declared_quantity, received_quantity, on_hand_quantity
          FROM shipyard_cargo_tickets
         WHERE inbound_line_id = %s
         ORDER BY part_index
        """,
        (line_id,),
    )
    assert [row[0] for row in parts] == [1, 2, 3]
    assert parts[0][3:] == (3, 3, 3)
    assert parts[1][3:] == (3, 3, 3)
    assert parts[2][3:] == (3, 3, 3)
    assert str(parts[2][2]) == new_ticket_id
    assert sum(row[3] for row in parts) == 9
    assert sum(row[4] for row in parts) == 9
    assert sum(row[5] for row in parts) == 9

    audit = _sql(
        """
        SELECT COUNT(*) FROM audit_log
         WHERE action_type = %s
           AND details->>'source_ticket_id' = %s
        """,
        (AUDIT_ACTION, new_ticket_id),
    )
    assert audit[0][0] == 1
