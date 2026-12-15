"""Receiving bin picker for the receiver role (B43).

``RECEIVER`` owns the ``inbound`` page key but not ``inventory``, so the
inventory bin list stays closed to it. This endpoint offers the same
active bins under the inbound permission.
"""

import uuid

import pytest

from db_test_context import get_raw_connection

RECEIVING_URL = "/api/shipyard/inbound/receiving-bins"
BINS_URL = "/api/shipyard/inventory/bins"


def _sql(query, params=None):
    conn = get_raw_connection()
    cursor = conn.cursor()
    cursor.execute(query, params)
    rows = cursor.fetchall()
    cursor.close()
    return rows


def _login(client, username, password):
    response = client.post(
        "/api/auth/login",
        json={"username": username, "password": password},
    )
    assert response.status_code == 200, response.get_json()
    return {"Authorization": f"Bearer {response.get_json()['token']}"}


def _create_role_user(client, admin_headers, *, role, page_keys, warehouse_ids):
    username = f"recv-{uuid.uuid4().hex[:12]}"
    password = "RoleDemo2026!"
    created = client.post(
        "/api/admin/users",
        json={
            "username": username,
            "password": password,
            "full_name": f"{role} receiving",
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


def _create_bin(warehouse_id, *, active=True, zone_active=True):
    suffix = uuid.uuid4().hex[:8].upper()
    zone_code = f"ZR{suffix}"
    bin_code = f"BR{suffix}"
    zone_id = _sql(
        """
        INSERT INTO zones
            (warehouse_id, zone_code, zone_name, zone_type, is_active)
        VALUES (%s, %s, %s, 'STORAGE', %s)
        RETURNING zone_id
        """,
        (warehouse_id, zone_code, f"{zone_code} 区域", zone_active),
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
        "zone_name": f"{zone_code} 区域",
    }


def _receiver(client, admin_headers, warehouse_ids=(1,)):
    return _create_role_user(
        client,
        admin_headers,
        role="RECEIVER",
        page_keys=["dashboard", "inbound"],
        warehouse_ids=list(warehouse_ids),
    )


def _get(client, headers, query="?warehouse_id=1"):
    return client.get(f"{RECEIVING_URL}{query}", headers=headers)


def test_receiver_sees_only_active_bins_of_the_requested_warehouse(
    client, auth_headers
):
    active = _create_bin(1)
    second_active = _create_bin(1)
    inactive_bin = _create_bin(1, active=False)
    inactive_zone_bin = _create_bin(1, zone_active=False)
    foreign = _create_bin(2)

    headers = _receiver(client, auth_headers)
    response = _get(client, headers)

    assert response.status_code == 200, response.get_json()
    bins = response.get_json()["bins"]
    ids = {item["bin_id"] for item in bins}
    assert active["bin_id"] in ids
    assert second_active["bin_id"] in ids
    assert inactive_bin["bin_id"] not in ids
    assert inactive_zone_bin["bin_id"] not in ids
    assert foreign["bin_id"] not in ids

    entry = next(item for item in bins if item["bin_id"] == active["bin_id"])
    assert entry == {
        "bin_id": active["bin_id"],
        "bin_code": active["bin_code"],
        "zone_id": active["zone_id"],
        "zone_code": active["zone_code"],
        "zone_name": active["zone_name"],
        "zone_type": "STORAGE",
        "is_active": True,
        "location_path": f"{active['zone_code']} / {active['bin_code']}",
        "mapped_ship_nos": [],
    }
    ordered = [(item["zone_code"], item["bin_code"]) for item in bins]
    assert ordered == sorted(ordered)


def test_receiving_bins_is_scoped_to_the_user_warehouse(client, auth_headers):
    _create_bin(2)
    headers = _receiver(client, auth_headers, warehouse_ids=(1,))

    response = _get(client, headers, "?warehouse_id=2")

    assert response.status_code == 403, response.get_json()
    assert response.get_json()["error"] == "Access denied for this warehouse"


def test_receiving_bins_requires_warehouse_id(client, auth_headers):
    headers = _receiver(client, auth_headers)

    response = _get(client, headers, "")

    assert response.status_code == 400, response.get_json()
    assert response.get_json()["error"] == "invalid_warehouse_id"


@pytest.mark.parametrize("query", ["?warehouse_id=", "?warehouse_id=abc"])
def test_receiving_bins_rejects_a_non_integer_warehouse_id(
    client, auth_headers, query
):
    # The shared auth guard normalizes warehouse_id for non-admins before
    # the handler runs; ADMIN bypasses that guard and reaches the
    # endpoint's own check. Both paths are 400, with the codes below.
    headers = _receiver(client, auth_headers)
    receiver_response = _get(client, headers, query)
    assert receiver_response.status_code == 400, receiver_response.get_json()
    assert receiver_response.get_json()["error"] == "Invalid warehouse_id"

    admin_response = _get(client, auth_headers, query)
    assert admin_response.status_code == 400, admin_response.get_json()
    assert admin_response.get_json()["error"] == "invalid_warehouse_id"


def test_manager_and_admin_can_read_receiving_bins(client, auth_headers):
    _create_bin(1)
    manager = _create_role_user(
        client,
        auth_headers,
        role="SHIPYARD_MANAGER",
        page_keys=["dashboard", "inbound"],
        warehouse_ids=[1],
    )

    assert _get(client, manager).status_code == 200
    assert _get(client, auth_headers).status_code == 200


def test_receiving_bins_rejects_roles_without_inbound_access(client, auth_headers):
    outbound = _create_role_user(
        client,
        auth_headers,
        role="OUTBOUND",
        page_keys=["dashboard", "shipyard-outbound"],
        warehouse_ids=[1],
    )
    outbound_response = _get(client, outbound)
    assert outbound_response.status_code == 403, outbound_response.get_json()
    assert outbound_response.get_json()["error"] == "role_forbidden"

    # Holding the inbound page key is not enough: the role gate comes first.
    viewer = _create_role_user(
        client,
        auth_headers,
        role="VIEWER",
        page_keys=["dashboard", "inbound"],
        warehouse_ids=[1],
    )
    viewer_response = _get(client, viewer)
    assert viewer_response.status_code == 403, viewer_response.get_json()
    assert viewer_response.get_json()["error"] == "role_forbidden"


def test_inventory_bins_permission_is_not_widened(client, auth_headers):
    _create_bin(1)
    receiver = _receiver(client, auth_headers)

    inventory_denied = client.get(f"{BINS_URL}?warehouse_id=1", headers=receiver)
    assert inventory_denied.status_code == 403, inventory_denied.get_json()
    assert inventory_denied.get_json()["error"] == "Permission denied"
    assert inventory_denied.get_json()["page_key"] == "inventory"
    assert _get(client, receiver).status_code == 200

    receiving = _get(client, auth_headers).get_json()["bins"]
    inventory = client.get(f"{BINS_URL}?warehouse_id=1", headers=auth_headers)
    assert inventory.status_code == 200
    assert {item["bin_id"] for item in receiving} == {
        item["bin_id"] for item in inventory.get_json()["bins"]
    }
