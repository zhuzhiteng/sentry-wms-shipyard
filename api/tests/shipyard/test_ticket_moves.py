"""Cargo ticket bin relocation: bin list, move and history (B24)."""

import uuid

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
MOVE_URL = "/api/shipyard/inventory/tickets/{ticket_id}/move"
MOVES_URL = "/api/shipyard/inventory/tickets/{ticket_id}/moves"
AUDIT_ACTION = "SHIPYARD_TICKET_MOVED"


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


def _create_bin(warehouse_id, *, active=True):
    suffix = uuid.uuid4().hex[:8].upper()
    zone_code = f"ZM{suffix}"
    bin_code = f"BM{suffix}"
    zone_id = _sql(
        """
        INSERT INTO zones (warehouse_id, zone_code, zone_name, zone_type)
        VALUES (%s, %s, %s, 'STORAGE')
        RETURNING zone_id
        """,
        (warehouse_id, zone_code, f"{zone_code} 区域"),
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
        manifest_no=f"IN-B24-{uuid.uuid4().hex[:10]}",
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


def _move(client, headers, ticket_id, bin_id, reason="整理库位"):
    return client.post(
        MOVE_URL.format(ticket_id=ticket_id),
        json={"bin_id": bin_id, "reason": reason},
        headers=headers,
    )


def _ticket_row(ticket_id):
    return _sql(
        """
        SELECT assigned_bin_id, location_path_snapshot, status,
               declared_quantity, on_hand_quantity
          FROM shipyard_cargo_tickets
         WHERE ticket_id = %s
        """,
        (ticket_id,),
    )[0]


def _login(client, username, password):
    response = client.post(
        "/api/auth/login",
        json={"username": username, "password": password},
    )
    assert response.status_code == 200, response.get_json()
    return {"Authorization": f"Bearer {response.get_json()['token']}"}


def _create_role_user(client, admin_headers, *, role, page_keys, warehouse_ids):
    username = f"move-{uuid.uuid4().hex[:12]}"
    password = "RoleDemo2026!"
    created = client.post(
        "/api/admin/users",
        json={
            "username": username,
            "password": password,
            "full_name": f"{role} move",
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


def test_bin_list_is_warehouse_scoped_and_hides_inactive_bins(
    client, auth_headers
):
    active = _create_bin(1)
    inactive = _create_bin(1, active=False)
    foreign = _create_bin(2)

    response = client.get(f"{BINS_URL}?warehouse_id=1", headers=auth_headers)
    assert response.status_code == 200, response.get_json()
    bins = response.get_json()["bins"]
    ids = {item["bin_id"] for item in bins}
    assert active["bin_id"] in ids
    assert inactive["bin_id"] not in ids
    assert foreign["bin_id"] not in ids

    entry = next(item for item in bins if item["bin_id"] == active["bin_id"])
    assert entry == {
        "bin_id": active["bin_id"],
        "bin_code": active["bin_code"],
        "zone_id": active["zone_id"],
        "zone_code": active["zone_code"],
        "zone_name": f"{active['zone_code']} 区域",
        "zone_type": "STORAGE",
        "is_active": True,
        "location_path": f"{active['zone_code']} / {active['bin_code']}",
        "mapped_ship_nos": [],
    }
    ordered = [(item["zone_code"], item["bin_code"]) for item in bins]
    assert ordered == sorted(ordered)

    with_inactive = client.get(
        f"{BINS_URL}?warehouse_id=1&include_inactive=true",
        headers=auth_headers,
    )
    assert with_inactive.status_code == 200
    all_bins = {item["bin_id"]: item for item in with_inactive.get_json()["bins"]}
    assert all_bins[inactive["bin_id"]]["is_active"] is False

    other_warehouse = client.get(
        f"{BINS_URL}?warehouse_id=2", headers=auth_headers
    )
    assert other_warehouse.status_code == 200
    assert {item["bin_id"] for item in other_warehouse.get_json()["bins"]} == {
        foreign["bin_id"]
    }

    assert (
        client.get(f"{BINS_URL}?warehouse_id=abc", headers=auth_headers).status_code
        == 400
    )
    assert (
        client.get(
            f"{BINS_URL}?warehouse_id=1&include_inactive=maybe",
            headers=auth_headers,
        ).status_code
        == 400
    )


def test_move_updates_location_writes_move_row_and_audit(client, auth_headers):
    ticket = _create_ticket(client, auth_headers)
    _set_status(ticket["ticket_id"], "IN_STOCK")
    target = _create_bin(1)
    before = _ticket_row(ticket["ticket_id"])

    response = _move(
        client,
        auth_headers,
        ticket["ticket_id"],
        target["bin_id"],
        reason="  通道整理  ",
    )

    assert response.status_code == 200, response.get_json()
    payload = response.get_json()
    updated = payload["ticket"]
    move = payload["move"]
    assert updated["ticket_id"] == ticket["ticket_id"]
    assert updated["bin_id"] == target["bin_id"]
    assert updated["bin_code"] == target["bin_code"]
    assert updated["location_path"] == f"{target['zone_code']} / {target['bin_code']}"
    assert updated["status"] == "IN_STOCK"
    assert updated["on_hand_quantity"] == format(before[3], ".3f")
    assert move["ticket_id"] == ticket["ticket_id"]
    assert move["warehouse_id"] == 1
    assert move["from_bin_id"] == before[0]
    assert move["from_location_path"] == before[1]
    assert move["to_bin_id"] == target["bin_id"]
    assert move["to_location_path"] == updated["location_path"]
    assert move["reason"] == "通道整理"
    assert move["moved_by"] == "admin"
    assert move["moved_at"]

    rows = _sql(
        """
        SELECT warehouse_id, ticket_id, from_bin_id, to_bin_id,
               to_location_path, reason, moved_by
          FROM shipyard_ticket_moves
         WHERE move_id = %s
        """,
        (move["move_id"],),
    )
    assert rows == [
        (
            1,
            uuid.UUID(ticket["ticket_id"]),
            before[0],
            target["bin_id"],
            updated["location_path"],
            "通道整理",
            "admin",
        )
    ]

    after = _ticket_row(ticket["ticket_id"])
    assert after[0] == target["bin_id"]
    assert after[1] == updated["location_path"]
    assert after[2] == "IN_STOCK"
    assert after[3] == before[3]
    assert after[4] == before[4]

    audit = _sql(
        """
        SELECT entity_type, warehouse_id, details
          FROM audit_log
         WHERE action_type = %s
           AND details->>'move_id' = %s
        """,
        (AUDIT_ACTION, move["move_id"]),
    )
    assert len(audit) == 1
    assert audit[0][0] == "shipyard_cargo_ticket"
    assert audit[0][1] == 1
    assert audit[0][2] == {
        "move_id": move["move_id"],
        "ticket_id": ticket["ticket_id"],
        "ticket_no": ticket["ticket_no"],
        "from_bin_id": before[0],
        "from_location_path": before[1],
        "to_bin_id": target["bin_id"],
        "to_location_path": updated["location_path"],
        "reason": "通道整理",
        "ticket_status": "IN_STOCK",
    }


def test_move_to_the_same_bin_is_a_noop(client, auth_headers):
    ticket = _create_ticket(client, auth_headers)
    _set_status(ticket["ticket_id"], "PARTIAL")
    current_bin_id = _ticket_row(ticket["ticket_id"])[0]

    response = _move(client, auth_headers, ticket["ticket_id"], current_bin_id)

    assert response.status_code == 409, response.get_json()
    body = response.get_json()
    assert body["error"] == "ticket_move_noop"
    assert body["bin_id"] == current_bin_id
    rows = _sql(
        "SELECT COUNT(*) FROM shipyard_ticket_moves WHERE ticket_id = %s",
        (ticket["ticket_id"],),
    )
    assert rows[0][0] == 0


@pytest.mark.parametrize("status", ["EXPECTED", "OUTBOUND", "ALLOCATED"])
def test_move_rejects_ticket_status_that_is_not_on_hand(
    client, auth_headers, status
):
    ticket = _create_ticket(client, auth_headers)
    if status != "EXPECTED":
        _execute(
            "UPDATE shipyard_cargo_tickets SET status = %s WHERE ticket_id = %s",
            (status, ticket["ticket_id"]),
        )
    target = _create_bin(1)

    response = _move(client, auth_headers, ticket["ticket_id"], target["bin_id"])

    assert response.status_code == 409, response.get_json()
    body = response.get_json()
    assert body["error"] == "ticket_move_not_allowed"
    assert body["status"] == status
    assert body["allowed_statuses"] == ["IN_STOCK", "PARTIAL"]
    assert _ticket_row(ticket["ticket_id"])[0] != target["bin_id"]
    rows = _sql(
        "SELECT COUNT(*) FROM shipyard_ticket_moves WHERE ticket_id = %s",
        (ticket["ticket_id"],),
    )
    assert rows[0][0] == 0


def test_move_rejects_foreign_inactive_or_unknown_bin(client, auth_headers):
    ticket = _create_ticket(client, auth_headers)
    _set_status(ticket["ticket_id"], "IN_STOCK")
    foreign = _create_bin(2)
    inactive = _create_bin(1, active=False)

    foreign_response = _move(
        client, auth_headers, ticket["ticket_id"], foreign["bin_id"]
    )
    assert foreign_response.status_code == 404, foreign_response.get_json()
    assert foreign_response.get_json()["error"] == "bin_not_found"

    unknown_response = _move(
        client, auth_headers, ticket["ticket_id"], 999999
    )
    assert unknown_response.status_code == 404, unknown_response.get_json()
    assert unknown_response.get_json()["error"] == "bin_not_found"

    inactive_response = _move(
        client, auth_headers, ticket["ticket_id"], inactive["bin_id"]
    )
    assert inactive_response.status_code == 409, inactive_response.get_json()
    assert inactive_response.get_json()["error"] == "bin_inactive"

    assert _ticket_row(ticket["ticket_id"])[0] != foreign["bin_id"]


@pytest.mark.parametrize(
    "body",
    [
        {"reason": "整理库位"},
        {"bin_id": 1},
        {"bin_id": "abc", "reason": "整理库位"},
        {"bin_id": 0, "reason": "整理库位"},
        {"bin_id": 1, "reason": "   "},
        {"bin_id": 1, "reason": "x" * 501},
        {"bin_id": 1, "reason": "整理库位", "extra": True},
    ],
)
def test_move_validates_bin_and_reason(client, auth_headers, body):
    ticket = _create_ticket(client, auth_headers)
    _set_status(ticket["ticket_id"], "IN_STOCK")

    response = client.post(
        MOVE_URL.format(ticket_id=ticket["ticket_id"]),
        json=body,
        headers=auth_headers,
    )

    assert response.status_code == 400, response.get_json()
    assert response.get_json()["error"] == "validation_error"
    rows = _sql(
        "SELECT COUNT(*) FROM shipyard_ticket_moves WHERE ticket_id = %s",
        (ticket["ticket_id"],),
    )
    assert rows[0][0] == 0


def test_move_history_is_newest_first(client, auth_headers):
    ticket = _create_ticket(client, auth_headers)
    _set_status(ticket["ticket_id"], "IN_STOCK")
    first_bin_id = _ticket_row(ticket["ticket_id"])[0]
    second = _create_bin(1)
    third = _create_bin(1)

    assert (
        _move(client, auth_headers, ticket["ticket_id"], second["bin_id"]).status_code
        == 200
    )
    # The whole test runs inside one transaction, so NOW() is identical for
    # both moves; backdate the first one to give the history a real order.
    _execute(
        "UPDATE shipyard_ticket_moves"
        "   SET moved_at = moved_at - INTERVAL '1 second'"
        " WHERE ticket_id = %s",
        (ticket["ticket_id"],),
    )
    second_path = f"{second['zone_code']} / {second['bin_code']}"
    assert (
        _move(
            client,
            auth_headers,
            ticket["ticket_id"],
            third["bin_id"],
            reason="二次调整",
        ).status_code
        == 200
    )
    third_path = f"{third['zone_code']} / {third['bin_code']}"

    response = client.get(
        f"{MOVES_URL.format(ticket_id=ticket['ticket_id'])}?warehouse_id=1",
        headers=auth_headers,
    )
    assert response.status_code == 200, response.get_json()
    moves = response.get_json()["moves"]
    assert len(moves) == 2
    assert moves[0]["from_bin_id"] == second["bin_id"]
    assert moves[0]["from_location_path"] == second_path
    assert moves[0]["to_bin_id"] == third["bin_id"]
    assert moves[0]["to_location_path"] == third_path
    assert moves[0]["reason"] == "二次调整"
    assert moves[1]["from_bin_id"] == first_bin_id
    assert moves[1]["to_bin_id"] == second["bin_id"]
    assert moves[1]["reason"] == "整理库位"

    other_warehouse = client.get(
        f"{MOVES_URL.format(ticket_id=ticket['ticket_id'])}?warehouse_id=2",
        headers=auth_headers,
    )
    assert other_warehouse.status_code == 404
    assert other_warehouse.get_json()["error"] == "ticket_not_found"

    unknown = client.get(
        f"{MOVES_URL.format(ticket_id=uuid.uuid4())}?warehouse_id=1",
        headers=auth_headers,
    )
    assert unknown.status_code == 404
    assert unknown.get_json()["error"] == "ticket_not_found"


def test_move_is_scoped_to_the_ticket_warehouse_and_role(client, auth_headers):
    ticket = _create_ticket(client, auth_headers)
    _set_status(ticket["ticket_id"], "IN_STOCK")
    target = _create_bin(1)

    other_warehouse_user = _create_role_user(
        client,
        auth_headers,
        role="SHIPYARD_MANAGER",
        page_keys=["inventory"],
        warehouse_ids=[2],
    )
    denied = _move(
        client, other_warehouse_user, ticket["ticket_id"], target["bin_id"]
    )
    assert denied.status_code == 403, denied.get_json()
    assert denied.get_json()["error"] == "Access denied for this warehouse"

    receiver = _create_role_user(
        client,
        auth_headers,
        role="RECEIVER",
        page_keys=["inventory"],
        warehouse_ids=[1],
    )
    forbidden = _move(client, receiver, ticket["ticket_id"], target["bin_id"])
    assert forbidden.status_code == 403, forbidden.get_json()
    assert forbidden.get_json()["error"] == "role_forbidden"

    assert _ticket_row(ticket["ticket_id"])[0] != target["bin_id"]
