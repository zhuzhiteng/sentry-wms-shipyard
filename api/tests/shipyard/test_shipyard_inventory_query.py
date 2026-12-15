"""Read-only shipyard inventory queries: ticket list, detail and zone board (B09)."""

from __future__ import annotations

import uuid

from db_test_context import get_raw_connection
from shipyard.helpers import (
    confirm_manifest,
    create_binding,
    create_zone_mapping,
    single_line_manifest_bytes,
    upload_manifest,
)


def _unique_manifest_no(prefix="IN-B09"):
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


def _prepare_ship(client, headers, ship_no, drawing="D-001"):
    create_binding(client, headers, ship_no, drawing=drawing)
    create_zone_mapping(client, headers, ship_no)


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


def _create_ticket(
    client,
    headers,
    ship_no,
    *,
    quantity=8,
    material_code="MAT-B09-001",
    item_spec="S-B09",
    prepare_ship=True,
):
    if prepare_ship:
        _prepare_ship(client, headers, ship_no)
    preview = upload_manifest(
        client,
        headers,
        single_line_manifest_bytes(
            ship_no,
            quantity=quantity,
            material_code=material_code,
            item_name=f"舾装件-{uuid.uuid4().hex[:8]}",
            item_spec=item_spec,
        ),
        manifest_no=_unique_manifest_no(),
    )
    assert preview.status_code == 201, preview.get_json()
    manifest = preview.get_json()["manifest"]
    confirmed = confirm_manifest(client, headers, manifest["manifest_id"])
    return confirmed["tickets"][0]


def _insert_pallet(ticket_id, suffix, *, batch_no="BATCH-B09", factory=None):
    _execute(
        """
        INSERT INTO shipyard_pallet_units
            (ticket_id, tag_suffix, factory_pallet_no, batch_no,
             status, received_at)
        VALUES
            (%s, %s, %s, %s, 'RECEIVED', NOW())
        """,
        (ticket_id, suffix, factory, batch_no),
    )


def test_ticket_list_isolated_by_warehouse_and_paginates(
    client, auth_headers
):
    first = _create_ticket(client, auth_headers, "H9701")
    second = _create_ticket(client, auth_headers, "H9702")

    listing = client.get(
        "/api/shipyard/inventory/tickets?warehouse_id=1&limit=1",
        headers=auth_headers,
    )
    assert listing.status_code == 200, listing.get_json()
    body = listing.get_json()
    assert body["total"] == 2
    assert body["limit"] == 1
    assert body["offset"] == 0
    assert len(body["items"]) == 1
    assert body["items"][0]["declared_quantity"] == "8.000"

    second_page = client.get(
        "/api/shipyard/inventory/tickets?warehouse_id=1&limit=1&offset=1",
        headers=auth_headers,
    )
    assert second_page.status_code == 200
    first_ids = {first["ticket_id"], second["ticket_id"]}
    paged_ids = {
        body["items"][0]["ticket_id"],
        second_page.get_json()["items"][0]["ticket_id"],
    }
    assert paged_ids == first_ids

    other_warehouse = client.get(
        "/api/shipyard/inventory/tickets?warehouse_id=2",
        headers=auth_headers,
    )
    assert other_warehouse.status_code == 200
    assert other_warehouse.get_json() == {
        "items": [],
        "total": 0,
        "limit": 50,
        "offset": 0,
    }


def test_ticket_search_matches_ship_bin_pallet_and_escapes_wildcards(
    client, auth_headers
):
    ticket = _create_ticket(client, auth_headers, "H9703")
    _insert_pallet(ticket["ticket_id"], "7-1", batch_no="BATCH-B09-X")
    _insert_pallet(ticket["ticket_id"], "7-2", batch_no="BATCH-B09-X")

    by_ship = client.get(
        "/api/shipyard/inventory/tickets?warehouse_id=1&q=H9704",
        headers=auth_headers,
    )
    assert by_ship.status_code == 200
    assert by_ship.get_json()["total"] == 0

    by_ship = client.get(
        "/api/shipyard/inventory/tickets?warehouse_id=1&q=H9703",
        headers=auth_headers,
    )
    assert by_ship.get_json()["total"] == 1
    item = by_ship.get_json()["items"][0]
    assert item["ship_no"] == "H9703"
    assert item["material_code"] == "MAT-B09-001"
    assert item["item_spec"] == "S-B09"
    assert item["pallet_count"] == 2
    assert item["tag_suffixes"] == ["7-1", "7-2"]
    assert item["batch_nos"] == ["BATCH-B09-X"]
    assert item["zone_code"]
    assert item["location_path"] == f"{item['zone_code']} / {item['bin_code']}"

    by_bin = client.get(
        "/api/shipyard/inventory/tickets"
        f"?warehouse_id=1&q={item['bin_code']}",
        headers=auth_headers,
    )
    assert by_bin.get_json()["total"] == 1

    by_batch = client.get(
        "/api/shipyard/inventory/tickets?warehouse_id=1&q=BATCH-B09-X",
        headers=auth_headers,
    )
    assert by_batch.get_json()["total"] == 1

    wildcard = client.get(
        "/api/shipyard/inventory/tickets?warehouse_id=1&q=%25",
        headers=auth_headers,
    )
    assert wildcard.get_json()["total"] == 0

    underscore = client.get(
        "/api/shipyard/inventory/tickets?warehouse_id=1&q=_",
        headers=auth_headers,
    )
    assert underscore.get_json()["total"] == 0


def test_ticket_status_filter_and_invalid_status(client, auth_headers):
    ticket = _create_ticket(client, auth_headers, "H9705")
    _execute(
        """
        UPDATE shipyard_cargo_tickets
           SET status = 'PARTIAL',
               received_quantity = 3,
               on_hand_quantity = 3,
               shortage_status = 'PENDING_REPORT'
         WHERE ticket_id = %s
        """,
        (ticket["ticket_id"],),
    )

    partial = client.get(
        "/api/shipyard/inventory/tickets?warehouse_id=1&status=PARTIAL",
        headers=auth_headers,
    )
    assert partial.status_code == 200
    assert partial.get_json()["total"] == 1
    assert partial.get_json()["items"][0]["status"] == "PARTIAL"
    assert partial.get_json()["items"][0]["shortage_quantity"] == "5.000"
    assert partial.get_json()["items"][0]["shortage_status"] == "PENDING_REPORT"

    expected = client.get(
        "/api/shipyard/inventory/tickets?warehouse_id=1&status=EXPECTED",
        headers=auth_headers,
    )
    assert expected.get_json()["total"] == 0

    invalid = client.get(
        "/api/shipyard/inventory/tickets?warehouse_id=1&status=NOT_A_STATUS",
        headers=auth_headers,
    )
    assert invalid.status_code == 400
    assert invalid.get_json() == {"error": "invalid_status"}


def test_ticket_detail_returns_pallets_and_hides_other_warehouses(
    client, auth_headers
):
    ticket = _create_ticket(client, auth_headers, "H9706")
    _insert_pallet(
        ticket["ticket_id"],
        "3-1",
        batch_no="BATCH-B09-A",
        factory="FACTORY-3-1",
    )
    _insert_pallet(ticket["ticket_id"], "3-2", batch_no="BATCH-B09-A")

    detail = client.get(
        "/api/shipyard/inventory/tickets/"
        f"{ticket['ticket_id']}?warehouse_id=1",
        headers=auth_headers,
    )
    assert detail.status_code == 200, detail.get_json()
    body = detail.get_json()
    assert body["ticket_id"] == ticket["ticket_id"]
    assert body["ticket_no"] == ticket["ticket_no"]
    assert body["ship_no"] == "H9706"
    assert body["declared_quantity"] == "8.000"
    assert body["pallet_count"] == 2
    assert len(body["pallets"]) == 2
    first_pallet = body["pallets"][0]
    assert first_pallet["tag_suffix"] == "3-1"
    assert set(first_pallet) == {
        "pallet_id",
        "tag_suffix",
        "batch_no",
        "factory_pallet_no",
        "installation_pallet_no",
        "status",
        "received_at",
    }
    assert first_pallet["factory_pallet_no"] == "FACTORY-3-1"
    assert first_pallet["status"] == "RECEIVED"
    assert first_pallet["received_at"] is not None

    missing = client.get(
        f"/api/shipyard/inventory/tickets/{uuid.uuid4()}?warehouse_id=1",
        headers=auth_headers,
    )
    assert missing.status_code == 404
    assert missing.get_json() == {"error": "ticket_not_found"}

    other_warehouse = client.get(
        "/api/shipyard/inventory/tickets/"
        f"{ticket['ticket_id']}?warehouse_id=2",
        headers=auth_headers,
    )
    assert other_warehouse.status_code == 404
    assert other_warehouse.get_json() == {"error": "ticket_not_found"}


def test_summary_aggregates_by_zone(client, auth_headers):
    partial = _create_ticket(client, auth_headers, "H9707", quantity=8)
    full = _create_ticket(
        client, auth_headers, "H9707", quantity=8, prepare_ship=False
    )
    pending = _create_ticket(client, auth_headers, "H9708", quantity=10)

    _execute(
        """
        UPDATE shipyard_cargo_tickets
           SET status = 'PARTIAL',
               received_quantity = 6,
               on_hand_quantity = 6,
               shortage_status = 'PENDING_REPORT'
         WHERE ticket_id = %s
        """,
        (partial["ticket_id"],),
    )
    _execute(
        """
        UPDATE shipyard_cargo_tickets
           SET status = 'IN_STOCK',
               received_quantity = 8,
               on_hand_quantity = 8
         WHERE ticket_id = %s
        """,
        (full["ticket_id"],),
    )
    _insert_pallet(partial["ticket_id"], "1-1")
    _insert_pallet(partial["ticket_id"], "1-2")
    _insert_pallet(full["ticket_id"], "2-1")
    for suffix in ("5-1", "5-2", "5-3"):
        _insert_pallet(pending["ticket_id"], suffix)

    response = client.get(
        "/api/shipyard/inventory/summary?warehouse_id=1",
        headers=auth_headers,
    )
    assert response.status_code == 200, response.get_json()
    body = response.get_json()
    assert body["as_of"] == _server_today()
    assert len(body["zones"]) == 1
    zone = body["zones"][0]
    assert zone["ticket_count"] == 3
    assert zone["pallet_count"] == 6
    assert zone["on_hand_quantity"] == "14.000"
    assert zone["pending_quantity"] == "12.000"
    assert zone["shortage_ticket_count"] == 1
    assert zone["ship_nos"] == ["H9707", "H9708"]
    assert body["totals"] == {
        "ticket_count": 3,
        "pallet_count": 6,
        "on_hand_quantity": "14.000",
        "pending_quantity": "12.000",
        "shortage_ticket_count": 1,
        "ship_nos": ["H9707", "H9708"],
    }

    other_warehouse = client.get(
        "/api/shipyard/inventory/summary?warehouse_id=2",
        headers=auth_headers,
    )
    assert other_warehouse.status_code == 200
    empty = other_warehouse.get_json()
    assert empty["zones"] == []
    assert empty["totals"]["ticket_count"] == 0
    assert empty["totals"]["ship_nos"] == []


def test_query_parameter_validation(client, auth_headers):
    missing_warehouse = client.get(
        "/api/shipyard/inventory/tickets", headers=auth_headers
    )
    assert missing_warehouse.status_code == 400
    assert missing_warehouse.get_json() == {"error": "invalid_warehouse_id"}

    bad_limit = client.get(
        "/api/shipyard/inventory/tickets?warehouse_id=1&limit=0",
        headers=auth_headers,
    )
    assert bad_limit.status_code == 400
    assert bad_limit.get_json() == {"error": "invalid_limit"}

    oversized = client.get(
        "/api/shipyard/inventory/tickets?warehouse_id=1&limit=201",
        headers=auth_headers,
    )
    assert oversized.get_json() == {"error": "invalid_limit"}

    bad_offset = client.get(
        "/api/shipyard/inventory/tickets?warehouse_id=1&offset=-1",
        headers=auth_headers,
    )
    assert bad_offset.status_code == 400
    assert bad_offset.get_json() == {"error": "invalid_offset"}

    bad_zone = client.get(
        "/api/shipyard/inventory/tickets?warehouse_id=1&zone_id=abc",
        headers=auth_headers,
    )
    assert bad_zone.get_json() == {"error": "invalid_zone_id"}

    bad_bin = client.get(
        "/api/shipyard/inventory/tickets?warehouse_id=1&bin_id=abc",
        headers=auth_headers,
    )
    assert bad_bin.get_json() == {"error": "invalid_bin_id"}

    bad_summary = client.get(
        "/api/shipyard/inventory/summary", headers=auth_headers
    )
    assert bad_summary.status_code == 400
    assert bad_summary.get_json() == {"error": "invalid_warehouse_id"}


def test_filters_by_zone_and_ship_no(client, auth_headers):
    ticket = _create_ticket(client, auth_headers, "H9709")
    listing = client.get(
        "/api/shipyard/inventory/tickets?warehouse_id=1&ship_no=H9709",
        headers=auth_headers,
    )
    assert listing.get_json()["total"] == 1

    zone_id = listing.get_json()["items"][0]["zone_id"]
    bin_id = listing.get_json()["items"][0]["bin_id"]

    by_zone = client.get(
        f"/api/shipyard/inventory/tickets?warehouse_id=1&zone_id={zone_id}",
        headers=auth_headers,
    )
    assert by_zone.get_json()["total"] == 1

    by_bin = client.get(
        f"/api/shipyard/inventory/tickets?warehouse_id=1&bin_id={bin_id}",
        headers=auth_headers,
    )
    assert by_bin.get_json()["total"] == 1

    unknown_ship = client.get(
        "/api/shipyard/inventory/tickets?warehouse_id=1&ship_no=H0000",
        headers=auth_headers,
    )
    assert unknown_ship.get_json()["total"] == 0

    assert ticket["ticket_id"] == listing.get_json()["items"][0]["ticket_id"]
