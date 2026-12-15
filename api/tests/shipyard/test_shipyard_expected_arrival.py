"""Expected arrival date and outstanding inbound summary (B02)."""

import uuid

from db_test_context import get_raw_connection
from shipyard.helpers import (
    confirm_manifest,
    create_binding,
    create_zone_mapping,
    manifest_bytes,
    single_line_manifest_bytes,
    upload_manifest,
)


def _prepare_ship(client, headers, ship_no, drawings=("D-001",)):
    for drawing in drawings:
        create_binding(client, headers, ship_no, drawing=drawing)
    create_zone_mapping(client, headers, ship_no)


def _unique_manifest_no(prefix="IN-ARR"):
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


def _execute(sql, params):
    connection = get_raw_connection()
    cursor = connection.cursor()
    cursor.execute(sql, params)
    cursor.close()


def _server_today():
    connection = get_raw_connection()
    cursor = connection.cursor()
    cursor.execute("SELECT CURRENT_DATE::text")
    today = cursor.fetchone()[0]
    cursor.close()
    return today


def test_preview_echoes_expected_arrival_date(client, auth_headers):
    _prepare_ship(client, auth_headers, "H9501")

    preview = upload_manifest(
        client,
        auth_headers,
        manifest_bytes("H9501"),
        manifest_no=_unique_manifest_no(),
        expected_arrival_date="2027-03-01",
    )
    assert preview.status_code == 201, preview.get_json()
    manifest = preview.get_json()["manifest"]
    assert manifest["expected_arrival_date"] == "2027-03-01"

    detail = client.get(
        f"/api/shipyard/inbound/manifests/{manifest['manifest_id']}",
        headers=auth_headers,
    )
    assert detail.status_code == 200
    assert detail.get_json()["manifest"]["expected_arrival_date"] == "2027-03-01"

    listing = client.get(
        "/api/shipyard/inbound/manifests?warehouse_id=1",
        headers=auth_headers,
    )
    assert listing.status_code == 200
    listed = {
        item["manifest_id"]: item for item in listing.get_json()["manifests"]
    }
    assert listed[manifest["manifest_id"]]["expected_arrival_date"] == "2027-03-01"


def test_preview_without_expected_arrival_date_is_null(client, auth_headers):
    _prepare_ship(client, auth_headers, "H9502")
    response = upload_manifest(
        client,
        auth_headers,
        manifest_bytes("H9502"),
        manifest_no=_unique_manifest_no(),
    )
    assert response.status_code == 201, response.get_json()
    assert response.get_json()["manifest"]["expected_arrival_date"] is None

    listing = client.get(
        "/api/shipyard/inbound/manifests?warehouse_id=1",
        headers=auth_headers,
    )
    assert listing.get_json()["manifests"][0]["expected_arrival_date"] is None


def test_preview_rejects_invalid_expected_arrival_date(client, auth_headers):
    _prepare_ship(client, auth_headers, "H9503")
    response = upload_manifest(
        client,
        auth_headers,
        manifest_bytes("H9503"),
        manifest_no=_unique_manifest_no(),
        expected_arrival_date="2027/03/01",
    )
    assert response.status_code == 400, response.get_json()
    assert response.get_json()["error"] == "invalid_expected_arrival_date"

    listing = client.get(
        "/api/shipyard/inbound/manifests?warehouse_id=1",
        headers=auth_headers,
    )
    assert listing.get_json()["manifests"] == []


def test_summary_counts_pending_partial_and_overdue(client, auth_headers):
    ship_no = "H9504"
    _prepare_ship(client, auth_headers, ship_no, drawings=("D-001", "D-002"))
    preview = upload_manifest(
        client,
        auth_headers,
        manifest_bytes(ship_no),
        manifest_no=_unique_manifest_no(),
        expected_arrival_date="2020-01-01",
    )
    assert preview.status_code == 201, preview.get_json()
    confirmed = confirm_manifest(
        client,
        auth_headers,
        preview.get_json()["manifest"]["manifest_id"],
    )
    tickets = confirmed["tickets"]
    assert len(tickets) == 2

    # Ticket 1 (15 pcs) arrives completely, ticket 2 (5 pcs) only partly.
    full_ticket = next(
        ticket for ticket in tickets if ticket["declared_quantity"] == "15.000"
    )
    partial_ticket = next(
        ticket for ticket in tickets if ticket is not full_ticket
    )
    _execute(
        """
        UPDATE shipyard_cargo_tickets
           SET received_quantity = declared_quantity,
               on_hand_quantity = declared_quantity,
               status = 'IN_STOCK'
         WHERE ticket_id = %s
        """,
        (full_ticket["ticket_id"],),
    )
    _execute(
        "UPDATE shipyard_inbound_lines SET status = 'RECEIVED' WHERE line_id = %s",
        (full_ticket["inbound_line_id"],),
    )
    _execute(
        """
        UPDATE shipyard_cargo_tickets
           SET received_quantity = 2,
               on_hand_quantity = 2,
               status = 'PARTIAL'
         WHERE ticket_id = %s
        """,
        (partial_ticket["ticket_id"],),
    )
    _execute(
        "UPDATE shipyard_inbound_lines SET status = 'PARTIAL' WHERE line_id = %s",
        (partial_ticket["inbound_line_id"],),
    )

    response = client.get(
        "/api/shipyard/inbound/summary?warehouse_id=1",
        headers=auth_headers,
    )
    assert response.status_code == 200, response.get_json()
    assert response.get_json() == {
        "as_of": _server_today(),
        "pending_ticket_count": 1,
        "pending_quantity": "3.000",
        "partial_line_count": 1,
        "overdue_ticket_count": 1,
    }


def test_summary_ignores_void_manifests(client, auth_headers):
    ship_no = "H9505"
    _prepare_ship(client, auth_headers, ship_no)
    preview = upload_manifest(
        client,
        auth_headers,
        single_line_manifest_bytes(ship_no),
        manifest_no=_unique_manifest_no(),
        expected_arrival_date="2020-01-01",
    )
    assert preview.status_code == 201, preview.get_json()
    manifest_id = preview.get_json()["manifest"]["manifest_id"]
    confirm_manifest(client, auth_headers, manifest_id)
    _execute(
        "UPDATE shipyard_inbound_manifests SET status = 'VOID' WHERE manifest_id = %s",
        (manifest_id,),
    )

    response = client.get(
        "/api/shipyard/inbound/summary?warehouse_id=1",
        headers=auth_headers,
    )
    assert response.status_code == 200, response.get_json()
    assert response.get_json() == {
        "as_of": _server_today(),
        "pending_ticket_count": 0,
        "pending_quantity": "0.000",
        "partial_line_count": 0,
        "overdue_ticket_count": 0,
    }


def test_summary_rejects_non_integer_warehouse_id(client, auth_headers):
    response = client.get(
        "/api/shipyard/inbound/summary?warehouse_id=abc",
        headers=auth_headers,
    )
    assert response.status_code == 400
    assert response.get_json()["error"] == "warehouse_id must be an integer"
