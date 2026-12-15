"""Rejected-quantity quarantine and manual exception-line entry (B66 / D-37, D-38).

The rejected share of an arrival is split into its own ``QUARANTINED`` ticket in
a ``QUARANTINE`` zone, so the good share can still ship and the bad share cannot
be allocated by accident. Quality control then has exactly two exits: pass it
back into normal stock (``PASS``) or reject it to the factory (``REJECT``, which
zeroes on-hand and books one negative ``ADJUSTMENT`` ledger row).

The manual exception-line entry is bookkeeping only: it records the numbers the
acceptance sheet missed and must never move stock by itself.

Red-first: before migration 106 the ``QUARANTINED`` status and both columns did
not exist, both endpoints answered 404 and the line PATCH did not exist.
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
    first_bin,
    single_line_manifest_bytes,
    upload_manifest,
)

QUARANTINE_URL = "/api/shipyard/inbound/tickets/{ticket_id}/quarantine"
RELEASE_URL = "/api/shipyard/inbound/tickets/{ticket_id}/quarantine/release"
TICKETS_URL = "/api/shipyard/inventory/tickets"
EXCEPTION_LINE_URL = (
    "/api/shipyard/inbound/receipt-exceptions/{exception_id}/lines/{line_id}"
)

MIGRATION_PATH = (
    Path(__file__).resolve().parents[3]
    / "db"
    / "migrations"
    / "106_shipyard_quarantine.sql"
)
SCHEMA_PATH = Path(__file__).resolve().parents[3] / "db" / "schema.sql"


# --------------------------------------------------------------------------- #
# schema / SQL helpers
# --------------------------------------------------------------------------- #


def _apply_migration():
    connection = psycopg2.connect(os.environ["DATABASE_URL"])
    connection.autocommit = True
    try:
        cursor = connection.cursor()
        migration = MIGRATION_PATH.read_text(encoding="utf-8")
        # Both runs must succeed: re-applying the migration is a no-op.
        cursor.execute(migration)
        cursor.execute(migration)
        cursor.close()
    finally:
        connection.close()


@pytest.fixture(scope="module", autouse=True)
def _current_quarantine_schema():
    """Assert the schema this module needs, whatever ran before it.

    Historic migration tests re-apply older migrations to the shared test
    database (some of them rewrite ticket/photo CHECK constraints), so the
    quarantine columns are re-asserted here instead of relying on file order.
    """

    _apply_migration()
    yield
    _apply_migration()


def _sql(query, params=None):
    conn = get_raw_connection()
    cursor = conn.cursor()
    cursor.execute(query, params)
    rows = cursor.fetchall()
    cursor.close()
    return rows


def _execute(query, params=None):
    conn = get_raw_connection()
    cursor = conn.cursor()
    cursor.execute(query, params)
    cursor.close()


def _one(query, params=None):
    return _sql(query, params)[0]


def _scalar(query, params=None):
    return _one(query, params)[0]


def _create_bin(warehouse_id, *, zone_type="STORAGE", active=True):
    suffix = uuid.uuid4().hex[:8].upper()
    zone_code = f"ZT{suffix}"
    bin_code = f"BT{suffix}"
    zone_id = _scalar(
        """
        INSERT INTO zones (warehouse_id, zone_code, zone_name, zone_type)
        VALUES (%s, %s, %s, %s)
        RETURNING zone_id
        """,
        (warehouse_id, zone_code, f"{zone_code} 区域", zone_type),
    )
    bin_id = _scalar(
        """
        INSERT INTO bins
            (zone_id, warehouse_id, bin_code, bin_barcode, bin_type,
             is_active, external_id)
        VALUES (%s, %s, %s, %s, 'Pickable', %s, gen_random_uuid())
        RETURNING bin_id
        """,
        (zone_id, warehouse_id, bin_code, bin_code, active),
    )
    return {
        "bin_id": bin_id,
        "bin_code": bin_code,
        "zone_id": zone_id,
        "zone_code": zone_code,
        "zone_type": zone_type,
    }


def _quarantine_zone(warehouse_id=1, *, active=True):
    return _create_bin(warehouse_id, zone_type="QUARANTINE", active=active)


def _create_ticket(client, headers, *, quantity=10):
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
        manifest_no=f"IN-B66-{uuid.uuid4().hex[:10]}",
    )
    assert preview.status_code == 201, preview.get_json()
    manifest_id = preview.get_json()["manifest"]["manifest_id"]
    confirmed = confirm_manifest(client, headers, manifest_id)
    ticket = confirmed["tickets"][0]
    ticket["manifest_id"] = manifest_id
    return ticket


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


def _received_ticket(client, headers, *, quantity=10, status="IN_STOCK"):
    ticket = _create_ticket(client, headers, quantity=quantity)
    _set_status(ticket["ticket_id"], status)
    return ticket


def _quarantine(client, headers, ticket_id, quantity, *, reason="外观划伤"):
    return client.post(
        QUARANTINE_URL.format(ticket_id=ticket_id),
        json={"quantity": str(quantity), "reason": reason},
        headers=headers,
    )


def _release(client, headers, ticket_id, decision, *, bin_id=None, reason="质检结论"):
    body = {"decision": decision, "reason": reason}
    if bin_id is not None:
        body["bin_id"] = bin_id
    return client.post(
        RELEASE_URL.format(ticket_id=ticket_id), json=body, headers=headers
    )


def _ticket_row(ticket_id):
    return _sql(
        """
        SELECT status, declared_quantity, received_quantity, on_hand_quantity,
               assigned_bin_id, location_path_snapshot, quarantined_at,
               quarantine_reason, part_index, split_from_ticket_id
          FROM shipyard_cargo_tickets
         WHERE ticket_id = %s
        """,
        (ticket_id,),
    )[0]


def _line_totals(line_id):
    return _one(
        """
        SELECT COALESCE(SUM(declared_quantity), 0),
               COALESCE(SUM(received_quantity), 0),
               COALESCE(SUM(on_hand_quantity), 0),
               COUNT(*)
          FROM shipyard_cargo_tickets
         WHERE inbound_line_id = %s
        """,
        (line_id,),
    )


def _audit_rows(action_type):
    return _sql(
        """
        SELECT details
          FROM audit_log
         WHERE action_type = %s
         ORDER BY log_id
        """,
        (action_type,),
    )


def _pallets(ticket_id):
    return _sql(
        """
        SELECT pallet_id, tag_suffix, status, received_by, received_at
          FROM shipyard_pallet_units
         WHERE ticket_id = %s
         ORDER BY created_at, pallet_id
        """,
        (ticket_id,),
    )


def _ledger_rows(ticket_id):    return _sql(
        """
        SELECT source_type, quantity_delta, balance_after, actor, bin_id
          FROM shipyard_stock_ledger
         WHERE ticket_id = %s
         ORDER BY ledger_id
        """,
        (ticket_id,),
    )


def _ticket_ids(line_id, statuses=("IN_STOCK", "PARTIAL")):
    placeholders = ", ".join(["%s"] * len(statuses))
    rows = _sql(
        f"""
        SELECT ticket_id
          FROM shipyard_cargo_tickets
         WHERE inbound_line_id = %s
           AND status IN ({placeholders})
        """,  # nosec B608 - placeholders are generated from a fixed tuple
        (line_id, *statuses),
    )
    return [str(row[0]) for row in rows]


def _login(client, username, password):
    response = client.post(
        "/api/auth/login",
        json={"username": username, "password": password},
    )
    assert response.status_code == 200, response.get_json()
    return {"Authorization": f"Bearer {response.get_json()['token']}"}


def _receiver(client, admin_headers, warehouse_ids):
    username = f"b66_{uuid.uuid4().hex[:8]}"
    password = "Quarantine2026!"
    created = client.post(
        "/api/admin/users",
        json={
            "username": username,
            "password": password,
            "full_name": username,
            "role": "RECEIVER",
            "warehouse_ids": list(warehouse_ids),
        },
        headers=admin_headers,
    )
    assert created.status_code == 201, created.get_json()
    permissions = client.put(
        f"/api/admin/users/{created.get_json()['user_id']}/permissions",
        json={"page_keys": ["dashboard", "inbound", "inventory"]},
        headers=admin_headers,
    )
    assert permissions.status_code == 200, permissions.get_json()
    return _login(client, username, password)


def _exception_with_line(ticket, *, planned="10.000", accepted="8.000",
                         rejected="1.000", reason="外观划伤"):
    exception_id = _scalar(
        """
        INSERT INTO shipyard_receipt_exceptions
            (warehouse_id, manifest_id, created_by)
        VALUES (1, %s, 'b66')
        RETURNING exception_id
        """,
        (ticket["manifest_id"],),
    )
    line_id = _scalar(
        """
        INSERT INTO shipyard_receipt_exception_lines
            (exception_id, line_kind, planned_quantity, accepted_quantity,
             rejected_quantity, rejected_reason, ticket_id)
        VALUES (%s, 'TICKET', %s, %s, %s, %s, %s)
        RETURNING line_id
        """,
        (exception_id, planned, accepted, rejected, reason, ticket["ticket_id"]),
    )
    return exception_id, line_id


def _patch_line(client, headers, exception_id, line_id, body):
    return client.patch(
        EXCEPTION_LINE_URL.format(
            exception_id=exception_id, line_id=line_id
        )
        + "?warehouse_id=1",
        json=body,
        headers=headers,
    )


def _close(client, headers, exception_id, resolution):
    return client.post(
        "/api/shipyard/inbound/receipt-exceptions/"
        f"{exception_id}/close?warehouse_id=1",
        json={"resolution": resolution},
        headers=headers,
    )


# --------------------------------------------------------------------------- #
# migration
# --------------------------------------------------------------------------- #


def test_migration_106_is_idempotent_and_adds_the_quarantine_schema():
    _apply_migration()

    columns = dict(
        _sql(
            """
            SELECT column_name, data_type
              FROM information_schema.columns
             WHERE table_schema = 'public'
               AND table_name = 'shipyard_cargo_tickets'
               AND column_name IN ('quarantined_at', 'quarantine_reason')
            """
        )
    )
    assert columns["quarantined_at"] == "timestamp with time zone"
    assert columns["quarantine_reason"] == "character varying"

    status_check = _scalar(
        """
        SELECT pg_get_constraintdef(oid)
          FROM pg_constraint
         WHERE conname = 'shipyard_cargo_ticket_status'
           AND conrelid = 'shipyard_cargo_tickets'::regclass
        """
    )
    assert "'QUARANTINED'" in status_check

    reason_check = _scalar(
        """
        SELECT pg_get_constraintdef(oid)
          FROM pg_constraint
         WHERE conname = 'shipyard_cargo_ticket_quarantine_reason'
           AND conrelid = 'shipyard_cargo_tickets'::regclass
        """
    )
    assert "btrim" in reason_check

    resolution_check = _scalar(
        """
        SELECT pg_get_constraintdef(oid)
          FROM pg_constraint
         WHERE conname = 'shipyard_receipt_exception_resolution'
           AND conrelid = 'shipyard_receipt_exceptions'::regclass
        """
    )
    assert "'QUARANTINED'" in resolution_check
    for value in ("REPLENISHED", "ACCEPTED", "RETURNED", "ADJUSTED"):
        assert f"'{value}'" in resolution_check

    index_definition = _scalar(
        """
        SELECT indexdef
          FROM pg_indexes
         WHERE indexname = 'ix_shipyard_cargo_ticket_quarantine'
        """
    )
    assert "WHERE" in index_definition
    assert "status" in index_definition
    assert "QUARANTINED" in index_definition

    schema = SCHEMA_PATH.read_text(encoding="utf-8")
    assert "mig 106" in schema
    assert "'QUARANTINED'" in schema
    assert "ix_shipyard_cargo_ticket_quarantine" in schema
    assert "quarantined_at TIMESTAMPTZ" in schema
    assert "'ADJUSTED', 'QUARANTINED'" in schema


# --------------------------------------------------------------------------- #
# quarantine endpoint
# --------------------------------------------------------------------------- #


def test_quarantine_zone_can_be_configured_through_the_admin_api(
    client, auth_headers
):
    """The 409 hint must be actionable: a QUARANTINE zone is a valid zone type."""

    suffix = uuid.uuid4().hex[:8].upper()
    zone = client.post(
        "/api/admin/zones",
        json={
            "warehouse_id": 1,
            "zone_code": f"Q{suffix}",
            "zone_name": f"隔离区 {suffix}",
            "zone_type": "QUARANTINE",
        },
        headers=auth_headers,
    )
    assert zone.status_code == 201, zone.get_json()
    zone_id = zone.get_json()["zone_id"]
    bin_created = client.post(
        "/api/admin/bins",
        json={
            "zone_id": zone_id,
            "warehouse_id": 1,
            "bin_code": f"Q{suffix}-01",
            "bin_barcode": f"Q{suffix}-01",
            "bin_type": "Pickable",
        },
        headers=auth_headers,
    )
    assert bin_created.status_code == 201, bin_created.get_json()
    bin_id = bin_created.get_json()["bin_id"]

    ticket = _received_ticket(client, auth_headers)
    response = _quarantine(client, auth_headers, ticket["ticket_id"], "2")

    assert response.status_code == 201, response.get_json()
    assert response.get_json()["quarantine"]["assigned_bin_id"] == bin_id
    assert response.get_json()["quarantine"]["zone_type"] == "QUARANTINE"


def test_quarantine_without_a_quarantine_zone_answers_409(client, auth_headers):
    ticket = _received_ticket(client, auth_headers)

    response = _quarantine(client, auth_headers, ticket["ticket_id"], "2")

    assert response.status_code == 409, response.get_json()
    body = response.get_json()
    assert body["error"] == "quarantine_zone_missing"
    assert body["zone_type"] == "QUARANTINE"
    # No hidden fallback bin: nothing was created, nothing moved.
    assert _line_totals(ticket["inbound_line_id"])[3] == 1
    assert _ticket_row(ticket["ticket_id"])[2] == 10


def test_split_two_of_ten_keeps_the_line_total_and_creates_a_quarantine_ticket(
    client, auth_headers
):
    ticket = _received_ticket(client, auth_headers)
    zone = _quarantine_zone()
    before = _line_totals(ticket["inbound_line_id"])

    response = _quarantine(client, auth_headers, ticket["ticket_id"], "2")

    assert response.status_code == 201, response.get_json()
    body = response.get_json()
    quarantine = body["quarantine"]
    source = body["ticket"]
    assert quarantine["status"] == "QUARANTINED"
    assert quarantine["declared_quantity"] == "2.000"
    assert quarantine["on_hand_quantity"] == "2.000"
    assert quarantine["zone_type"] == "QUARANTINE"
    assert quarantine["zone_code"] == zone["zone_code"]
    assert quarantine["bin_code"] == zone["bin_code"]
    assert quarantine["location_path_snapshot"] == (
        f"{zone['zone_code']} / {zone['bin_code']}"
    )
    assert quarantine["part_index"] == 2
    assert quarantine["split_from_ticket_id"] == ticket["ticket_id"]
    assert quarantine["quarantined_at"] is not None
    assert quarantine["quarantine_reason"] == "外观划伤"

    assert source["status"] == "IN_STOCK"
    assert source["declared_quantity"] == "8.000"
    assert source["on_hand_quantity"] == "8.000"
    assert source["quarantined_at"] is None

    after = _line_totals(ticket["inbound_line_id"])
    assert after[0] == before[0]  # SUM(declared) conserved
    assert after[1] == before[1]  # SUM(received) conserved
    assert after[2] == before[2]  # SUM(on_hand) conserved
    assert after[3] == 2

    audits = _audit_rows("SHIPYARD_TICKET_QUARANTINED")
    assert len(audits) == 1
    details = audits[0][0]
    assert details["source_ticket_id"] == ticket["ticket_id"]
    assert details["quarantine_ticket_id"] == quarantine["ticket_id"]
    assert details["quantity"] == "2.000"
    assert details["reason"] == "外观划伤"
    assert details["zone_code"] == zone["zone_code"]


def test_quarantine_creates_one_stored_pallet_on_the_new_ticket(
    client, auth_headers
):
    ticket = _received_ticket(client, auth_headers)
    _quarantine_zone()

    response = _quarantine(client, auth_headers, ticket["ticket_id"], "2")

    assert response.status_code == 201, response.get_json()
    body = response.get_json()
    quarantine_id = body["quarantine"]["ticket_id"]
    assert body["pallet"]["tag_suffix"] == "1-1"
    assert body["pallet"]["status"] == "STORED"
    assert body["pallet"]["received_by"] == "admin"
    assert body["quarantine"]["expected_pallet_count"] == 1

    pallets = _pallets(quarantine_id)
    assert len(pallets) == 1
    assert pallets[0][1] == "1-1"
    assert pallets[0][2] == "STORED"
    # The source ticket keeps only its own pallets: the synthetic one is new.
    assert _pallets(ticket["ticket_id"]) == []

    audits = _audit_rows("SHIPYARD_TICKET_QUARANTINED")
    assert audits[0][0]["pallet_id"] == body["pallet"]["pallet_id"]
    assert audits[0][0]["tag_suffix"] == "1-1"


def test_reject_marks_the_quarantine_pallet_outbound_and_pass_keeps_it_stored(
    client, auth_headers
):
    rejected = _received_ticket(client, auth_headers)
    rejected_zone = _quarantine_zone()
    assert rejected_zone["zone_type"] == "QUARANTINE"
    rejected_q = _quarantine(
        client, auth_headers, rejected["ticket_id"], "2"
    ).get_json()["quarantine"]["ticket_id"]

    rejected_release = _release(
        client, auth_headers, rejected_q, "REJECT"
    )
    assert rejected_release.status_code == 200, rejected_release.get_json()
    assert rejected_release.get_json()["pallet"]["status"] == "OUTBOUND"
    rejected_pallets = _pallets(rejected_q)
    assert len(rejected_pallets) == 1
    assert rejected_pallets[0][2] == "OUTBOUND"

    passed = _received_ticket(client, auth_headers)
    passed_q = _quarantine(
        client, auth_headers, passed["ticket_id"], "2"
    ).get_json()["quarantine"]["ticket_id"]
    passed_release = _release(
        client, auth_headers, passed_q, "PASS", bin_id=first_bin()[0]
    )
    assert passed_release.status_code == 200, passed_release.get_json()
    assert passed_release.get_json()["pallet"]["status"] == "STORED"
    passed_pallets = _pallets(passed_q)
    assert len(passed_pallets) == 1
    assert passed_pallets[0][2] == "STORED"


def test_quarantined_ticket_is_not_an_allocation_candidate(client, auth_headers):
    ticket = _received_ticket(client, auth_headers)
    _quarantine_zone()
    created = _quarantine(client, auth_headers, ticket["ticket_id"], "2")
    assert created.status_code == 201, created.get_json()
    quarantine_id = created.get_json()["quarantine"]["ticket_id"]

    # The allocation candidate predicate is exactly this status filter.
    assert quarantine_id not in _ticket_ids(ticket["inbound_line_id"])
    assert ticket["ticket_id"] in _ticket_ids(ticket["inbound_line_id"])

    quarantined = client.get(
        f"{TICKETS_URL}?warehouse_id=1&status=QUARANTINED", headers=auth_headers
    )
    assert quarantined.status_code == 200, quarantined.get_json()
    ids = [item["ticket_id"] for item in quarantined.get_json()["items"]]
    assert quarantine_id in ids

    in_stock = client.get(
        f"{TICKETS_URL}?warehouse_id=1&status=IN_STOCK", headers=auth_headers
    )
    assert in_stock.status_code == 200, in_stock.get_json()
    assert quarantine_id not in [
        item["ticket_id"] for item in in_stock.get_json()["items"]
    ]


def test_quarantining_the_whole_ticket_answers_400(client, auth_headers):
    ticket = _received_ticket(client, auth_headers)
    _quarantine_zone()

    response = _quarantine(client, auth_headers, ticket["ticket_id"], "10")

    assert response.status_code == 400, response.get_json()
    body = response.get_json()
    assert body["error"] == "quarantine_would_empty_ticket"
    assert body["remaining_on_hand_quantity"] == "0.000"
    assert _line_totals(ticket["inbound_line_id"])[3] == 1
    assert _ticket_row(ticket["ticket_id"])[2] == 10


def test_quarantine_quantity_over_on_hand_answers_400(client, auth_headers):
    ticket = _received_ticket(client, auth_headers)
    _quarantine_zone()

    response = _quarantine(client, auth_headers, ticket["ticket_id"], "11")

    assert response.status_code == 400, response.get_json()
    assert response.get_json()["error"] == "quarantine_quantity_invalid"
    assert _line_totals(ticket["inbound_line_id"])[3] == 1


def test_quarantine_rejects_a_ticket_that_is_not_received(client, auth_headers):
    ticket = _create_ticket(client, auth_headers)
    _quarantine_zone()

    response = _quarantine(client, auth_headers, ticket["ticket_id"], "2")

    assert response.status_code == 409, response.get_json()
    body = response.get_json()
    assert body["error"] == "ticket_state_conflict"
    assert body["status"] == "EXPECTED"
    assert _line_totals(ticket["inbound_line_id"])[3] == 1


@pytest.mark.parametrize(
    "body",
    [
        {"quantity": "0", "reason": "划伤"},
        {"quantity": "1", "reason": "   "},
        {"quantity": "1"},
    ],
)
def test_quarantine_rejects_an_invalid_body(client, auth_headers, body):
    ticket = _received_ticket(client, auth_headers)
    _quarantine_zone()

    response = client.post(
        QUARANTINE_URL.format(ticket_id=ticket["ticket_id"]),
        json=body,
        headers=auth_headers,
    )

    assert response.status_code == 400, response.get_json()
    assert response.get_json()["error"] == "validation_error"
    assert _line_totals(ticket["inbound_line_id"])[3] == 1


def test_quarantine_is_scoped_to_the_warehouse_of_the_ticket(
    client, auth_headers
):
    ticket = _received_ticket(client, auth_headers)
    _quarantine_zone()

    foreign = _receiver(client, auth_headers, [2])
    denied = _quarantine(client, foreign, ticket["ticket_id"], "2")
    assert denied.status_code == 403, denied.get_json()

    allowed = _receiver(client, auth_headers, [1])
    accepted = _quarantine(client, allowed, ticket["ticket_id"], "2")
    assert accepted.status_code == 201, accepted.get_json()


# --------------------------------------------------------------------------- #
# release endpoint
# --------------------------------------------------------------------------- #


def _quarantined(client, headers, *, quantity=10, quarantine=2):
    ticket = _received_ticket(client, headers, quantity=quantity)
    zone = _quarantine_zone()
    created = _quarantine(client, headers, ticket["ticket_id"], str(quarantine))
    assert created.status_code == 201, created.get_json()
    return ticket, zone, created.get_json()["quarantine"]


def test_pass_puts_the_ticket_back_into_normal_stock(client, auth_headers):
    ticket, _zone, quarantine = _quarantined(client, auth_headers)
    target = first_bin()

    response = _release(
        client,
        auth_headers,
        quarantine["ticket_id"],
        "PASS",
        bin_id=target[0],
        reason="质检合格",
    )

    assert response.status_code == 200, response.get_json()
    body = response.get_json()
    assert body["decision"] == "PASS"
    assert body["ledger_id"] is None
    released = body["ticket"]
    assert released["status"] == "IN_STOCK"
    assert released["assigned_bin_id"] == target[0]
    assert released["location_path_snapshot"] == (
        f"{target[2]} / {target[1]}"
    )
    assert released["quarantined_at"] is None
    assert released["quarantine_reason"] == "外观划伤"
    assert released["on_hand_quantity"] == "2.000"

    row = _ticket_row(quarantine["ticket_id"])
    assert row[0] == "IN_STOCK"
    assert row[6] is None
    assert row[7] == "外观划伤"
    assert _ledger_rows(quarantine["ticket_id"]) == []
    assert quarantine["ticket_id"] in _ticket_ids(ticket["inbound_line_id"])

    audits = _audit_rows("SHIPYARD_TICKET_QUARANTINE_RESOLVED")
    assert len(audits) == 1
    assert audits[0][0]["decision"] == "PASS"
    assert audits[0][0]["reason"] == "质检合格"
    assert audits[0][0]["to_location_path"] == f"{target[2]} / {target[1]}"


def test_pass_requires_an_active_normal_bin(client, auth_headers):
    _ticket, zone, quarantine = _quarantined(client, auth_headers)

    missing = _release(
        client, auth_headers, quarantine["ticket_id"], "PASS"
    )
    assert missing.status_code == 400, missing.get_json()
    assert missing.get_json()["error"] == "quarantine_release_bin_invalid"

    in_quarantine_zone = _release(
        client,
        auth_headers,
        quarantine["ticket_id"],
        "PASS",
        bin_id=zone["bin_id"],
    )
    assert in_quarantine_zone.status_code == 400, in_quarantine_zone.get_json()
    assert (
        in_quarantine_zone.get_json()["error"]
        == "quarantine_release_bin_invalid"
    )

    assert _ticket_row(quarantine["ticket_id"])[0] == "QUARANTINED"


def test_release_of_a_ticket_that_is_not_quarantined_answers_409(
    client, auth_headers
):
    ticket = _received_ticket(client, auth_headers)
    target = first_bin()

    response = _release(
        client, auth_headers, ticket["ticket_id"], "PASS", bin_id=target[0]
    )

    assert response.status_code == 409, response.get_json()
    body = response.get_json()
    assert body["error"] == "quarantine_state_conflict"
    assert body["status"] == "IN_STOCK"


def test_reject_cancels_the_ticket_and_writes_a_negative_adjustment(
    client, auth_headers
):
    _ticket, _zone, quarantine = _quarantined(client, auth_headers)

    response = _release(
        client, auth_headers, quarantine["ticket_id"], "REJECT",
        reason="厂家返修",
    )

    assert response.status_code == 200, response.get_json()
    body = response.get_json()
    assert body["decision"] == "REJECT"
    assert body["ticket"]["status"] == "CANCELLED"
    assert body["ticket"]["on_hand_quantity"] == "0.000"

    row = _ticket_row(quarantine["ticket_id"])
    assert row[0] == "CANCELLED"
    assert str(row[3]) == "0.000"

    ledger = _ledger_rows(quarantine["ticket_id"])
    assert len(ledger) == 1
    assert ledger[0][0] == "ADJUSTMENT"
    assert str(ledger[0][1]) == "-2.000"
    assert str(ledger[0][2]) == "0.000"
    assert ledger[0][3] == "admin"
    assert body["ledger_id"] is not None
    assert ledger[0][4] == _ticket_row(quarantine["ticket_id"])[4]

    audits = _audit_rows("SHIPYARD_TICKET_QUARANTINE_RESOLVED")
    assert len(audits) == 1
    assert audits[0][0]["decision"] == "REJECT"
    assert audits[0][0]["reason"] == "厂家返修"
    assert audits[0][0]["quantity"] == "2.000"
    assert audits[0][0]["ledger_id"] == body["ledger_id"]


def test_rejected_ticket_is_not_allocatable(client, auth_headers):
    ticket, _zone, quarantine = _quarantined(client, auth_headers)
    assert _release(
        client, auth_headers, quarantine["ticket_id"], "REJECT"
    ).status_code == 200

    assert quarantine["ticket_id"] not in _ticket_ids(
        ticket["inbound_line_id"]
    )


# --------------------------------------------------------------------------- #
# manual exception-line entry
# --------------------------------------------------------------------------- #


def test_exception_line_can_be_corrected_while_open(client, auth_headers):
    ticket = _received_ticket(client, auth_headers)
    exception_id, line_id = _exception_with_line(ticket)

    response = _patch_line(
        client,
        auth_headers,
        exception_id,
        line_id,
        {
            "accepted_quantity": "7",
            "rejected_quantity": "3",
            "rejected_reason": "外观划伤 + 变形",
        },
    )

    assert response.status_code == 200, response.get_json()
    body = response.get_json()
    assert body["exception_id"] == str(exception_id)
    assert body["status"] == "OPEN"
    line = body["line"]
    assert line["accepted_quantity"] == "7.000"
    assert line["rejected_quantity"] == "3.000"
    assert line["rejected_reason"] == "外观划伤 + 变形"
    # 填数不等于动库存: the ticket and the ledger must be untouched.
    assert str(_ticket_row(ticket["ticket_id"])[3]) == "10.000"
    assert _ledger_rows(ticket["ticket_id"]) == []

    audits = _audit_rows("SHIPYARD_RECEIPT_EXCEPTION_LINE_UPDATED")
    assert len(audits) == 1
    details = audits[0][0]
    assert details["old"]["accepted_quantity"] == "8.000"
    assert details["old"]["rejected_quantity"] == "1.000"
    assert details["new"]["accepted_quantity"] == "7.000"
    assert details["new"]["rejected_quantity"] == "3.000"
    assert details["ticket_id"] == ticket["ticket_id"]


def test_exception_line_over_planned_quantity_answers_400(client, auth_headers):
    ticket = _received_ticket(client, auth_headers)
    exception_id, line_id = _exception_with_line(ticket)

    response = _patch_line(
        client, auth_headers, exception_id, line_id, {"rejected_quantity": "3"}
    )

    assert response.status_code == 400, response.get_json()
    body = response.get_json()
    assert body["error"] == "receipt_exception_line_quantity_invalid"
    assert body["planned_quantity"] == "10.000"
    assert body["sum"] == "11.000"
    stored = _sql(
        """
        SELECT accepted_quantity, rejected_quantity
          FROM shipyard_receipt_exception_lines
         WHERE line_id = %s
        """,
        (line_id,),
    )[0]
    assert str(stored[0]) == "8.000"
    assert str(stored[1]) == "1.000"


def test_exception_line_of_a_closed_exception_answers_409(client, auth_headers):
    ticket = _received_ticket(client, auth_headers)
    exception_id, line_id = _exception_with_line(ticket)
    _execute(
        """
        UPDATE shipyard_receipt_exceptions
           SET status = 'CLOSED', resolution = 'ACCEPTED', closed_at = NOW()
         WHERE exception_id = %s
        """,
        (exception_id,),
    )

    response = _patch_line(
        client, auth_headers, exception_id, line_id, {"accepted_quantity": "6"}
    )

    assert response.status_code == 409, response.get_json()
    assert response.get_json()["error"] == "receipt_exception_state_conflict"


def test_exception_line_of_another_exception_answers_404(client, auth_headers):
    ticket = _received_ticket(client, auth_headers)
    _first, line_id = _exception_with_line(ticket)
    second = _received_ticket(client, auth_headers)
    other_exception, _other_line = _exception_with_line(second)

    response = _patch_line(
        client, auth_headers, other_exception, line_id,
        {"accepted_quantity": "6"},
    )

    assert response.status_code == 404, response.get_json()
    assert response.get_json()["error"] == "receipt_exception_line_not_found"


def test_exception_line_patch_rejects_an_empty_body(client, auth_headers):
    ticket = _received_ticket(client, auth_headers)
    exception_id, line_id = _exception_with_line(ticket)

    response = _patch_line(client, auth_headers, exception_id, line_id, {})

    assert response.status_code == 400, response.get_json()
    assert response.get_json()["error"] == "shipyard_validation_error"


def test_exception_can_be_closed_as_quarantined(client, auth_headers):
    ticket = _received_ticket(client, auth_headers)
    exception_id, _line_id = _exception_with_line(ticket)

    response = _close(client, auth_headers, exception_id, "QUARANTINED")

    assert response.status_code == 200, response.get_json()
    body = response.get_json()
    assert body["exception"]["status"] == "CLOSED"
    assert body["exception"]["resolution"] == "QUARANTINED"
    assert body["exception"]["closed_at"] is not None

    detail = client.get(
        f"/api/shipyard/inbound/receipt-exceptions/{exception_id}"
        "?warehouse_id=1",
        headers=auth_headers,
    )
    assert detail.status_code == 200, detail.get_json()
    assert detail.get_json()["exception"]["resolution"] == "QUARANTINED"

    audits = _audit_rows("SHIPYARD_RECEIPT_EXCEPTION_CLOSED")
    assert audits[-1][0]["resolution"] == "QUARANTINED"
    assert audits[-1][0]["exception_id"] == str(exception_id)

    again = _close(client, auth_headers, exception_id, "QUARANTINED")
    assert again.status_code == 409, again.get_json()


def test_close_still_rejects_an_unknown_resolution(client, auth_headers):
    ticket = _received_ticket(client, auth_headers)
    exception_id, _line_id = _exception_with_line(ticket)

    response = _close(client, auth_headers, exception_id, "LOST")

    assert response.status_code == 400, response.get_json()
    assert response.get_json()["error"] == "validation_error"
