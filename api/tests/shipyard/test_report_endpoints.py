"""Shipyard report endpoints (B34 / D-22) and label mismatch records (D-23).

The seven report endpoints are read-only aggregates over the B24/B30 world:
they are exercised against real manifests, tickets and receipts so the calibers
(待收货 / 缺件 / 逾期 / 在时率) are checked against data the API itself created.
"""

import os
import uuid
from datetime import date, datetime, time as clock_time, timedelta
from io import BytesIO
from pathlib import Path

import psycopg2

from db_test_context import get_raw_connection
from models import database as _db
from shipyard.helpers import (
    PNG_BYTES,
    confirm_manifest,
    create_binding,
    create_zone_mapping,
    single_line_manifest_bytes,
    upload_manifest,
)

from services.shipyard import receipt_service
from services.shipyard.label_ocr import LabelOcrResult
from services.shipyard.receipt_exception_service import (
    _manifest_manufacturers,
    _material_line_values,
    record_ticket_receipt_exception,
)

REPORT_PATHS = (
    "/api/shipyard/reports/receiving",
    "/api/shipyard/reports/undelivered",
    "/api/shipyard/reports/outbound",
    "/api/shipyard/reports/by-ship",
    "/api/shipyard/reports/exception-aging",
    "/api/shipyard/reports/count-accuracy",
    "/api/shipyard/reports/quality",
)

MIGRATION_PATH = (
    Path(__file__).resolve().parents[3]
    / "db"
    / "migrations"
    / "096_shipyard_reports_label_mismatches.sql"
)
SCHEMA_PATH = Path(__file__).resolve().parents[3] / "db" / "schema.sql"

MANUFACTURER = "测试船舶配件有限公司"


def _sql(query, params=()):
    connection = get_raw_connection()
    cursor = connection.cursor()
    cursor.execute(query, params)
    rows = cursor.fetchall() if cursor.description else None
    cursor.close()
    return rows


def _sql_one(query, params=()):
    rows = _sql(query, params)
    return rows[0] if rows else None


def _login(client, username, password):
    response = client.post(
        "/api/auth/login", json={"username": username, "password": password}
    )
    assert response.status_code == 200, response.get_json()
    return {"Authorization": f"Bearer {response.get_json()['token']}"}


def _scoped_user(client, admin_headers, *, page_keys, warehouse_ids):
    username = f"report-{uuid.uuid4().hex[:12]}"
    password = "ReportDemo2026!"
    created = client.post(
        "/api/admin/users",
        json={
            "username": username,
            "password": password,
            "full_name": "report scope",
            "role": "VIEWER",
            "warehouse_ids": warehouse_ids,
        },
        headers=admin_headers,
    )
    assert created.status_code == 201, created.get_json()
    user_id = created.get_json()["user_id"]
    granted = client.put(
        f"/api/admin/users/{user_id}/permissions",
        json={"page_keys": list(page_keys)},
        headers=admin_headers,
    )
    assert granted.status_code == 200, granted.get_json()
    return _login(client, username, password)


def _confirmed_manifest(
    client,
    headers,
    *,
    ship_no=None,
    quantity=4,
    material_code="MAT-RPT",
    item_spec="S-RPT",
    expected_arrival_date=None,
    manufacturer=MANUFACTURER,
):
    ship_no = ship_no or f"H{uuid.uuid4().hex[:8].upper()}"
    create_binding(client, headers, ship_no, drawing="D-001")
    create_zone_mapping(client, headers, ship_no)
    preview = upload_manifest(
        client,
        headers,
        single_line_manifest_bytes(
            ship_no,
            quantity=quantity,
            drawing="D-001",
            manufacturer=manufacturer,
            material_code=material_code,
            item_name="船用支架",
            item_spec=item_spec,
        ),
        manifest_no=f"IN-RPT-{uuid.uuid4().hex[:10]}",
        expected_arrival_date=expected_arrival_date,
    )
    assert preview.status_code == 201, preview.get_json()
    manifest = preview.get_json()["manifest"]
    confirmed = confirm_manifest(client, headers, manifest["manifest_id"])
    return manifest, confirmed["tickets"]


def test_receiving_report_shape(client, auth_headers):
    response = client.get(
        "/api/shipyard/reports/receiving?warehouse_id=1", headers=auth_headers
    )
    assert response.status_code == 200, response.get_json()
    data = response.get_json()
    assert set(data) == {
        "as_of",
        "pending_ticket_count",
        "received_ticket_count_today",
        "shortage_ticket_count",
        "partial_replenishment_ticket_count",
        "open_exception_count",
    }
    assert data["as_of"] == date.today().isoformat()
    assert all(
        isinstance(data[key], int)
        for key in set(data) - {"as_of"}
    )


def test_receiving_counts_pending_ticket(client, auth_headers):
    _manifest, tickets = _confirmed_manifest(client, auth_headers, quantity=4)
    response = client.get(
        "/api/shipyard/reports/receiving?warehouse_id=1", headers=auth_headers
    )
    assert response.status_code == 200, response.get_json()
    data = response.get_json()
    assert data["pending_ticket_count"] == 1
    assert data["received_ticket_count_today"] == 0
    # A freshly confirmed ticket is not short yet (D-19 shortage machine).
    assert data["shortage_ticket_count"] == 0
    assert data["partial_replenishment_ticket_count"] == 0
    assert len(tickets) == 1


def test_undelivered_rows_and_totals(client, auth_headers):
    expected = (date.today() - timedelta(days=3)).isoformat()
    _manifest, _tickets = _confirmed_manifest(
        client,
        auth_headers,
        quantity=7,
        expected_arrival_date=expected,
    )
    response = client.get(
        "/api/shipyard/reports/undelivered?warehouse_id=1", headers=auth_headers
    )
    assert response.status_code == 200, response.get_json()
    data = response.get_json()
    assert data["limit"] == 50 and data["offset"] == 0
    assert len(data["items"]) == 1
    item = data["items"][0]
    assert set(item) == {
        "manifest_no",
        "delivery_note_no",
        "manufacturer_name",
        "ship_no",
        "engineering_no",
        "material_code",
        "item_name",
        "unit",
        "declared_quantity",
        "received_quantity",
        "pending_quantity",
        "expected_arrival_date",
        "overdue_days",
    }
    assert item["declared_quantity"] == "7.000"
    assert item["received_quantity"] == "0.000"
    assert item["pending_quantity"] == "7.000"
    assert item["expected_arrival_date"] == expected
    assert item["overdue_days"] == 3
    assert item["manufacturer_name"] == MANUFACTURER
    assert data["totals"] == {
        "pending_ticket_count": 1,
        "pending_quantity": "7.000",
        "overdue_ticket_count": 1,
    }


def test_undelivered_totals_ignore_paging_and_future_dates(client, auth_headers):
    _confirmed_manifest(
        client,
        auth_headers,
        quantity=2,
        expected_arrival_date=(date.today() - timedelta(days=5)).isoformat(),
    )
    _confirmed_manifest(
        client,
        auth_headers,
        quantity=3,
        expected_arrival_date=(date.today() + timedelta(days=5)).isoformat(),
    )
    response = client.get(
        "/api/shipyard/reports/undelivered?warehouse_id=1&limit=1&offset=0",
        headers=auth_headers,
    )
    assert response.status_code == 200, response.get_json()
    data = response.get_json()
    assert len(data["items"]) == 1
    # Overdue first, then the future-dated ticket.
    assert data["items"][0]["overdue_days"] == 5
    assert data["totals"]["pending_ticket_count"] == 2
    assert data["totals"]["pending_quantity"] == "5.000"
    assert data["totals"]["overdue_ticket_count"] == 1

    invalid = client.get(
        "/api/shipyard/reports/undelivered?warehouse_id=1&limit=0",
        headers=auth_headers,
    )
    assert invalid.status_code == 400
    assert invalid.get_json()["error"] == "invalid_limit"


def test_outbound_report_shape(client, auth_headers):
    response = client.get(
        "/api/shipyard/reports/outbound?warehouse_id=1", headers=auth_headers
    )
    assert response.status_code == 200, response.get_json()
    data = response.get_json()
    assert set(data) == {
        "as_of",
        "pending_task_count",
        "in_progress_order_count",
        "partial_order_count",
        "outbound_order_count",
        "loaded_order_count",
        "shortage_line_count",
    }
    assert all(isinstance(data[key], int) for key in set(data) - {"as_of"})


def test_by_ship_aggregates_pallets_and_on_hand(client, auth_headers):
    ship_no = f"H{uuid.uuid4().hex[:8].upper()}"
    _manifest, tickets = _confirmed_manifest(
        client, auth_headers, ship_no=ship_no, quantity=4
    )
    ticket_id = tickets[0]["ticket_id"]
    bin_id = _sql_one(
        "SELECT bin_id FROM bins WHERE warehouse_id = 1 ORDER BY bin_id LIMIT 1"
    )[0]
    _sql(
        "UPDATE shipyard_cargo_tickets SET on_hand_quantity = 4 "
        "WHERE ticket_id = %s",
        (ticket_id,),
    )
    for suffix in ("1-1", "1-2"):
        _sql(
            """
            INSERT INTO shipyard_pallet_units
                (ticket_id, tag_suffix, status, received_by, received_at)
            VALUES (%s, %s, 'RECEIVED', 'admin', NOW())
            """,
            (ticket_id, suffix),
        )

    response = client.get(
        "/api/shipyard/reports/by-ship?warehouse_id=1", headers=auth_headers
    )
    assert response.status_code == 200, response.get_json()
    data = response.get_json()
    assert data["ships"] == [
        {
            "ship_no": ship_no,
            "ticket_count": 1,
            "pallet_count": 2,
            "on_hand_quantity": "4.000",
        }
    ]
    assert data["totals"] == {
        "ship_count": 1,
        "ticket_count": 1,
        "pallet_count": 2,
        "on_hand_quantity": "4.000",
    }
    assert bin_id > 0


def test_exception_aging_orders_by_open_days(client, auth_headers):
    manifest, _tickets = _confirmed_manifest(client, auth_headers)
    manifest_id = manifest["manifest_id"]
    newer_id = _sql_one(
        """
        INSERT INTO shipyard_receipt_exceptions
            (warehouse_id, manifest_id, status, created_by, created_at)
        VALUES (1, %s, 'OPEN', 'admin', NOW() - INTERVAL '1 day')
        RETURNING exception_id
        """,
        (manifest_id,),
    )[0]
    # 095 forbids two OPEN exceptions per manifest, so the aging pair needs two.
    second_manifest, _second_tickets = _confirmed_manifest(client, auth_headers)
    older_id = _sql_one(
        """
        INSERT INTO shipyard_receipt_exceptions
            (warehouse_id, manifest_id, status, created_by, created_at)
        VALUES (1, %s, 'OPEN', 'admin', NOW() - INTERVAL '5 days')
        RETURNING exception_id
        """,
        (second_manifest["manifest_id"],),
    )[0]
    for exception_id, manufacturer, rejected in (
        (newer_id, MANUFACTURER, "1.000"),
        (older_id, "厂家甲", "2.000"),
        (older_id, "厂家乙", "3.000"),
    ):
        _sql(
            """
            INSERT INTO shipyard_receipt_exception_lines
                (exception_id, line_kind, material_code, item_spec,
                 manufacturer_name, rejected_quantity)
            VALUES (%s, 'MATERIAL', %s, %s, %s, %s)
            """,
            (
                exception_id,
                f"MAT-{uuid.uuid4().hex[:6]}",
                "S-1",
                manufacturer,
                rejected,
            ),
        )

    response = client.get(
        "/api/shipyard/reports/exception-aging?warehouse_id=1",
        headers=auth_headers,
    )
    assert response.status_code == 200, response.get_json()
    data = response.get_json()
    assert data["total"] == 2
    assert [item["open_days"] for item in data["items"]] == [5, 1]
    older, newer = data["items"]
    assert set(older) == {
        "exception_id",
        "manifest_no",
        "manufacturer_names",
        "open_days",
        "created_at",
        "material_line_count",
        "rejected_quantity",
    }
    assert sorted(older["manufacturer_names"]) == ["厂家乙", "厂家甲"]
    assert older["material_line_count"] == 2
    assert older["rejected_quantity"] == "5.000"
    assert newer["manufacturer_names"] == [MANUFACTURER]
    assert newer["material_line_count"] == 1

    # A draft exception with no attributed line reports null, not an empty list.
    _sql(
        "DELETE FROM shipyard_receipt_exception_lines WHERE exception_id = %s",
        (newer_id,),
    )
    response = client.get(
        "/api/shipyard/reports/exception-aging?warehouse_id=1",
        headers=auth_headers,
    )
    assert response.get_json()["items"][1]["manufacturer_names"] is None


def test_count_accuracy_respects_window_and_days(client, auth_headers):
    _manifest, tickets = _confirmed_manifest(client, auth_headers)
    ticket_id = tickets[0]["ticket_id"]
    zone_id, bin_id = _sql_one(
        "SELECT z.zone_id, b.bin_id FROM bins b "
        "JOIN zones z ON z.zone_id = b.zone_id "
        "WHERE b.warehouse_id = 1 ORDER BY b.bin_id LIMIT 1"
    )
    inside = _sql_one(
        """
        INSERT INTO shipyard_count_sessions
            (warehouse_id, zone_id, status, created_by, created_at)
        VALUES (1, %s, 'DRAFT', 'admin', NOW() - INTERVAL '5 days')
        RETURNING count_id
        """,
        (zone_id,),
    )[0]
    outside = _sql_one(
        """
        INSERT INTO shipyard_count_sessions
            (warehouse_id, zone_id, status, created_by, created_at)
        VALUES (1, %s, 'DRAFT', 'admin', NOW() - INTERVAL '60 days')
        RETURNING count_id
        """,
        (zone_id,),
    )[0]
    for count_id, variance in ((inside, "2.000"), (outside, "99.000")):
        _sql(
            """
            INSERT INTO shipyard_count_lines
                (count_id, ticket_id, bin_id, location_path_snapshot,
                 expected_quantity, counted_quantity, variance_quantity)
            VALUES (%s, %s, %s, 'A-01', 4, 6, %s)
            """,
            (count_id, ticket_id, bin_id, variance),
        )
    for source_id, created_at in (
        (uuid.uuid4(), "NOW() - INTERVAL '2 days'"),
        (uuid.uuid4(), "NOW() - INTERVAL '90 days'"),
    ):
        _sql(
            f"""
            INSERT INTO shipyard_stock_ledger
                (ticket_id, source_type, source_id, quantity_delta,
                 balance_after, warehouse_id, bin_id,
                 location_path_snapshot, actor, created_at)
            VALUES (%s, 'ADJUSTMENT', %s, 1, 1, 1, %s, 'A-01', 'admin',
                    {created_at})
            """,
            (ticket_id, source_id, bin_id),
        )

    response = client.get(
        "/api/shipyard/reports/count-accuracy?warehouse_id=1",
        headers=auth_headers,
    )
    assert response.status_code == 200, response.get_json()
    data = response.get_json()
    assert data["days"] == 30
    assert data["session_count"] == 1
    assert data["variance_line_count"] == 1
    assert data["variance_quantity_total"] == "2.000"
    assert data["adjustment_ledger_count"] == 1

    narrow = client.get(
        "/api/shipyard/reports/count-accuracy?warehouse_id=1&days=1",
        headers=auth_headers,
    )
    assert narrow.status_code == 200, narrow.get_json()
    assert narrow.get_json()["session_count"] == 0
    assert narrow.get_json()["variance_line_count"] == 0

    for value in ("0", "abc", "366"):
        invalid = client.get(
            f"/api/shipyard/reports/count-accuracy?warehouse_id=1&days={value}",
            headers=auth_headers,
        )
        assert invalid.status_code == 400
        assert invalid.get_json()["error"] == "invalid_days"


def test_quality_reports_mismatches_and_null_on_time_rate(client, auth_headers):
    manifest, tickets = _confirmed_manifest(client, auth_headers)
    ticket_id = tickets[0]["ticket_id"]
    _sql(
        """
        INSERT INTO shipyard_label_mismatches
            (warehouse_id, ticket_id, manifest_id, ship_no,
             manufacturer_name, scanned_fields, expected_fields, actor)
        VALUES (1, %s, %s, NULL, %s, %s::jsonb, %s::jsonb, 'admin')
        """,
        (
            ticket_id,
            manifest["manifest_id"],
            MANUFACTURER,
            '{"item_spec": "S-WRONG"}',
            '{"item_spec": "S-RPT"}',
        ),
    )

    response = client.get(
        "/api/shipyard/reports/quality?warehouse_id=1", headers=auth_headers
    )
    assert response.status_code == 200, response.get_json()
    data = response.get_json()
    assert len(data["manufacturers"]) == 1
    row = data["manufacturers"][0]
    assert row["manufacturer_name"] == MANUFACTURER
    assert row["label_mismatch_count"] == 1
    assert row["received_ticket_count"] == 0
    # Nothing was received, so the on-time denominator is 0 -> null, not 0/0.
    assert row["on_time_rate"] is None
    assert row["on_time_ticket_count"] == 0
    assert row["late_ticket_count"] == 0


def test_quality_counts_on_time_and_late_receipts(client, auth_headers):
    expected = (date.today() - timedelta(days=2)).isoformat()
    first_manifest, first_tickets = _confirmed_manifest(
        client, auth_headers, expected_arrival_date=expected
    )
    second_manifest, second_tickets = _confirmed_manifest(
        client, auth_headers, expected_arrival_date=expected
    )
    bin_id = _sql_one(
        "SELECT bin_id FROM bins WHERE warehouse_id = 1 ORDER BY bin_id LIMIT 1"
    )[0]
    expected_date = date.today() - timedelta(days=2)
    on_time = datetime.combine(expected_date - timedelta(days=1), clock_time(10))
    late = datetime.combine(expected_date + timedelta(days=3), clock_time(10))
    for ticket, received_at in (
        (first_tickets[0], on_time),
        (second_tickets[0], late),
    ):
        _sql(
            """
            INSERT INTO shipyard_receipts
                (ticket_id, idempotency_key, previous_received_quantity,
                 received_quantity, balance_after, resulting_ticket_status,
                 bin_id, location_path_snapshot, received_by, received_at)
            VALUES (%s, %s, 0, 4, 0, 'IN_STOCK', %s, 'A-01', 'admin', %s)
            """,
            (ticket["ticket_id"], f"rpt-{uuid.uuid4()}", bin_id, received_at),
        )
        _sql(
            "UPDATE shipyard_cargo_tickets SET received_quantity = 4, "
            "status = 'IN_STOCK' WHERE ticket_id = %s",
            (ticket["ticket_id"],),
        )

    response = client.get(
        "/api/shipyard/reports/quality?warehouse_id=1", headers=auth_headers
    )
    assert response.status_code == 200, response.get_json()
    row = response.get_json()["manufacturers"][0]
    assert row["received_ticket_count"] == 2
    assert row["on_time_ticket_count"] == 1
    assert row["late_ticket_count"] == 1
    assert row["on_time_rate"] == "0.5000"
    assert first_manifest["manifest_id"] and second_manifest["manifest_id"]


def test_label_mismatch_is_recorded_and_the_receipt_still_fails(
    client, auth_headers, monkeypatch
):
    ship_no = f"H{uuid.uuid4().hex[:8].upper()}"
    manifest, tickets = _confirmed_manifest(
        client, auth_headers, ship_no=ship_no, quantity=4, item_spec="S-RPT"
    )
    ticket = tickets[0]
    monkeypatch.setattr(
        receipt_service,
        "recognize_label_image",
        lambda _content: LabelOcrResult(
            provider="baidu",
            raw_text="ship_no: " + ship_no,
            raw_lines=[],
            fields={
                "ship_no": ship_no,
                "engineering_no": ship_no,
                "production_drawing_no": "D-001",
                "material_code": "MAT-RPT",
                "item_name": "船用支架",
                "item_spec": "S-WRONG",
                "tag_suffix": "1-1",
                "label_quantity": "4",
            },
            confidence=0.98,
        ),
    )
    recognized = client.post(
        f"/api/shipyard/inbound/tickets/{ticket['ticket_id']}/label-recognition",
        data={"file": (BytesIO(PNG_BYTES), "pallet-label.png")},
        content_type="multipart/form-data",
        headers=auth_headers,
    )
    assert recognized.status_code == 201, recognized.get_json()
    label = recognized.get_json()

    rejected = client.post(
        f"/api/shipyard/inbound/tickets/{ticket['ticket_id']}/receipts",
        json={
            "idempotency_key": f"receipt-mismatch-{uuid.uuid4()}",
            "received_quantity": 4,
            "pallets": [
                {
                    "tag_suffix": "1-1",
                    "label_recognition_id": label["recognition"]["recognition_id"],
                    "photo_id": label["photo"]["photo_id"],
                }
            ],
        },
        headers=auth_headers,
    )
    # D-23: the rejection itself must not change shape or status.
    assert rejected.status_code == 422
    assert rejected.get_json() == {
        "error": "pallet_validation_failed",
        "message": "吊牌字段与票货或清单不一致",
        "ticket_id": ticket["ticket_id"],
        "tag_suffix": "1-1",
        "mismatches": [
            {
                "field": "item_spec",
                "expected": "S-RPT",
                "actual": "S-WRONG",
                "reason": "MISMATCH",
            }
        ],
    }

    row = _sql_one(
        "SELECT warehouse_id, manifest_id, ship_no, manufacturer_name, "
        "scanned_fields, expected_fields, actor "
        "FROM shipyard_label_mismatches WHERE ticket_id = %s",
        (ticket["ticket_id"],),
    )
    assert row is not None
    assert row[0] == 1
    assert str(row[1]) == manifest["manifest_id"]
    assert row[2] == ship_no
    assert row[3] == MANUFACTURER
    assert row[4] == {"item_spec": "S-WRONG"}
    assert row[5] == {"item_spec": "S-RPT"}
    assert row[6] == "admin"

    audit = _sql_one(
        "SELECT details FROM audit_log "
        "WHERE action_type = 'SHIPYARD_LABEL_MISMATCHED' "
        "ORDER BY log_id DESC LIMIT 1"
    )
    assert audit is not None
    assert audit[0]["ticket_id"] == ticket["ticket_id"]
    assert audit[0]["manufacturer_name"] == MANUFACTURER
    assert audit[0]["ship_no"] == ship_no
    assert audit[0]["fields"] == ["item_spec"]

    # The ticket did not move: a rejected receipt writes no quantity.
    unchanged = _sql_one(
        "SELECT received_quantity, status FROM shipyard_cargo_tickets "
        "WHERE ticket_id = %s",
        (ticket["ticket_id"],),
    )
    assert [str(unchanged[0]), unchanged[1]] == ["0.000", "EXPECTED"]


def test_receipt_creates_ticket_line_with_ship_and_manufacturer(
    client, auth_headers, monkeypatch
):
    ship_no = f"H{uuid.uuid4().hex[:8].upper()}"
    _manifest, tickets = _confirmed_manifest(
        client, auth_headers, ship_no=ship_no, quantity=4
    )
    ticket = tickets[0]
    monkeypatch.setattr(
        receipt_service,
        "recognize_label_image",
        lambda _content: LabelOcrResult(
            provider="baidu",
            raw_text="",
            raw_lines=[],
            fields={
                "ship_no": ship_no,
                "engineering_no": ship_no,
                "production_drawing_no": "D-001",
                "material_code": "MAT-RPT",
                "item_name": "船用支架",
                "item_spec": "S-RPT",
                "tag_suffix": "1-1",
                "label_quantity": "4",
            },
            confidence=0.98,
        ),
    )
    label = client.post(
        f"/api/shipyard/inbound/tickets/{ticket['ticket_id']}/label-recognition",
        data={"file": (BytesIO(PNG_BYTES), "pallet-label.png")},
        content_type="multipart/form-data",
        headers=auth_headers,
    )
    assert label.status_code == 201, label.get_json()
    received = client.post(
        f"/api/shipyard/inbound/tickets/{ticket['ticket_id']}/receipts",
        json={
            "idempotency_key": f"receipt-attribution-{uuid.uuid4()}",
            "received_quantity": 4,
            "pallets": [
                {
                    "tag_suffix": "1-1",
                    "label_recognition_id": label.get_json()["recognition"][
                        "recognition_id"
                    ],
                    "photo_id": label.get_json()["photo"]["photo_id"],
                }
            ],
        },
        headers=auth_headers,
    )
    assert received.status_code == 200, received.get_json()

    line = _sql_one(
        "SELECT line_kind, manufacturer_name, ship_no, ticket_id "
        "FROM shipyard_receipt_exception_lines "
        "WHERE ticket_id = %s AND line_kind = 'TICKET'",
        (ticket["ticket_id"],),
    )
    assert line is not None
    assert line[1] == MANUFACTURER
    assert line[2] == ship_no

    # D-19: an existing row keeps its attribution -- only new rows are filled.
    _sql(
        "UPDATE shipyard_receipt_exception_lines SET manufacturer_name = '旧厂家' "
        "WHERE ticket_id = %s AND line_kind = 'TICKET'",
        (ticket["ticket_id"],),
    )
    exception_id = _sql_one(
        "SELECT exception_id FROM shipyard_receipt_exception_lines "
        "WHERE ticket_id = %s AND line_kind = 'TICKET'",
        (ticket["ticket_id"],),
    )[0]
    assert exception_id
    session = _db.SessionLocal()
    try:
        record_ticket_receipt_exception(
            session, ticket_id=ticket["ticket_id"], actor="admin"
        )
        session.commit()
    finally:
        session.close()
    kept = _sql_one(
        "SELECT manufacturer_name FROM shipyard_receipt_exception_lines "
        "WHERE ticket_id = %s AND line_kind = 'TICKET'",
        (ticket["ticket_id"],),
    )
    assert kept[0] == "旧厂家"


def test_material_row_manufacturer_requires_a_unique_match(client, auth_headers):
    manifest, _tickets = _confirmed_manifest(client, auth_headers)
    for row_no, manufacturer in (("9001", "厂家甲"), ("9002", "厂家乙")):
        _sql(
            """
            INSERT INTO shipyard_inbound_lines
                (manifest_id, source_row_no, ship_no, item_name,
                 manufacturer_name, material_code, declared_quantity)
            VALUES (%s, %s, 'H-DUP', '船用支架', %s, 'MAT-DUP', 1)
            """,
            (manifest["manifest_id"], row_no, manufacturer),
        )

    session = _db.SessionLocal()
    try:
        manufacturers = _manifest_manufacturers(session, manifest["manifest_id"])
    finally:
        session.close()

    assert manufacturers["MAT-RPT"] == MANUFACTURER
    # Two manufacturers on the same material code: unattributed, never guessed.
    assert manufacturers["MAT-DUP"] is None
    unique = _material_line_values(
        {"material_code": "MAT-RPT", "item_spec": "S-RPT"},
        plan={},
        delivery_note_no=None,
        manufacturers=manufacturers,
    )
    assert unique["manufacturer_name"] == MANUFACTURER
    assert unique["ship_no"] is None
    ambiguous = _material_line_values(
        {"material_code": "MAT-DUP", "item_spec": "S-RPT"},
        plan={},
        delivery_note_no=None,
        manufacturers=manufacturers,
    )
    assert ambiguous["manufacturer_name"] is None


def test_report_endpoints_need_the_inventory_page(client):
    admin_headers = _login(client, "admin", "admin")
    scoped = _scoped_user(
        client, admin_headers, page_keys=["dashboard"], warehouse_ids=[1]
    )
    for path in REPORT_PATHS:
        response = client.get(f"{path}?warehouse_id=1", headers=scoped)
        assert response.status_code == 403, (path, response.get_json())


def test_report_endpoints_reject_cross_warehouse_reads(client, auth_headers):
    admin_headers = _login(client, "admin", "admin")
    scoped = _scoped_user(
        client, admin_headers, page_keys=["inventory"], warehouse_ids=[1]
    )
    for path in REPORT_PATHS:
        denied = client.get(f"{path}?warehouse_id=2", headers=scoped)
        assert denied.status_code == 403, (path, denied.get_json())
        missing = client.get(path, headers=scoped)
        assert missing.status_code == 400
        assert missing.get_json()["error"] == "invalid_warehouse_id"


def test_reports_do_not_write(client, auth_headers):
    _confirmed_manifest(client, auth_headers)
    tables = (
        "shipyard_cargo_tickets",
        "shipyard_stock_ledger",
        "shipyard_receipt_exception_lines",
        "shipyard_label_mismatches",
    )
    before = {
        table: _sql_one(f"SELECT COUNT(*) FROM {table}")[0] for table in tables
    }
    for path in REPORT_PATHS:
        response = client.get(f"{path}?warehouse_id=1", headers=auth_headers)
        assert response.status_code == 200, (path, response.get_json())
    after = {
        table: _sql_one(f"SELECT COUNT(*) FROM {table}")[0] for table in tables
    }
    assert after == before


def test_migration_096_is_idempotent_and_declared_in_schema():
    connection = psycopg2.connect(os.environ["DATABASE_URL"])
    connection.autocommit = True
    try:
        sql = MIGRATION_PATH.read_text(encoding="utf-8")
        cursor = connection.cursor()
        cursor.execute(sql)
        cursor.execute(sql)

        cursor.execute(
            """
            SELECT column_name, data_type, is_nullable
              FROM information_schema.columns
             WHERE table_schema = 'public'
               AND table_name = 'shipyard_label_mismatches'
            """
        )
        columns = {
            name: (data_type, nullable)
            for name, data_type, nullable in cursor.fetchall()
        }
        assert columns == {
            "mismatch_id": ("uuid", "NO"),
            "warehouse_id": ("integer", "NO"),
            "ticket_id": ("uuid", "NO"),
            "manifest_id": ("uuid", "NO"),
            "ship_no": ("character varying", "YES"),
            "manufacturer_name": ("character varying", "YES"),
            "scanned_fields": ("jsonb", "NO"),
            "expected_fields": ("jsonb", "NO"),
            "actor": ("character varying", "NO"),
            "created_at": ("timestamp with time zone", "NO"),
            # B70 / mig 107: recognition-stage mismatches carry the photo and
            # recognition; historical rows keep both NULL.
            "photo_id": ("uuid", "YES"),
            "recognition_id": ("uuid", "YES"),
        }

        cursor.execute(
            """
            SELECT column_name, data_type, character_maximum_length
              FROM information_schema.columns
             WHERE table_schema = 'public'
               AND table_name = 'shipyard_receipt_exception_lines'
               AND column_name IN ('manufacturer_name', 'ship_no')
            """
        )
        assert {
            name: (data_type, length)
            for name, data_type, length in cursor.fetchall()
        } == {
            "manufacturer_name": ("character varying", 200),
            "ship_no": ("character varying", 64),
        }

        cursor.execute(
            """
            SELECT indexname, indexdef FROM pg_indexes
             WHERE schemaname = 'public'
               AND indexname IN (
                   'ix_shipyard_label_mismatch_warehouse',
                   'ix_shipyard_label_mismatch_manufacturer'
               )
            """
        )
        indexes = dict(cursor.fetchall())
        assert "(warehouse_id, created_at)" in (
            indexes["ix_shipyard_label_mismatch_warehouse"]
        )
        assert "(manufacturer_name, created_at)" in (
            indexes["ix_shipyard_label_mismatch_manufacturer"]
        )

        cursor.execute(
            """
            SELECT conname, confdeltype FROM pg_constraint
             WHERE conname IN (
                 'shipyard_label_mismatches_ticket_id_fkey',
                 'shipyard_label_mismatches_manifest_id_fkey',
                 'shipyard_label_mismatches_warehouse_id_fkey'
             )
            """
        )
        assert dict(cursor.fetchall()) == {
            "shipyard_label_mismatches_ticket_id_fkey": "a",
            "shipyard_label_mismatches_manifest_id_fkey": "a",
            "shipyard_label_mismatches_warehouse_id_fkey": "a",
        }
    finally:
        connection.close()

    schema = SCHEMA_PATH.read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS shipyard_label_mismatches (" in schema
    assert (
        "ADD COLUMN IF NOT EXISTS manufacturer_name VARCHAR(200),\n"
        "    ADD COLUMN IF NOT EXISTS ship_no VARCHAR(64);"
    ) in schema
    assert (
        "CREATE INDEX IF NOT EXISTS ix_shipyard_label_mismatch_warehouse\n"
        "    ON shipyard_label_mismatches (warehouse_id, created_at);"
    ) in schema
    assert (
        "CREATE INDEX IF NOT EXISTS ix_shipyard_label_mismatch_manufacturer\n"
        "    ON shipyard_label_mismatches (manufacturer_name, created_at);"
    ) in schema
