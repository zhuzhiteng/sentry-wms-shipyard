"""Label mismatches recorded at recognition time (B70 / D-47).

Field work stops a wrong pallet at the OCR recognition endpoint, so a mismatch
that never reaches receipt confirmation used to leave no trace. Recognition now
writes one ``shipyard_label_mismatches`` row (plus one audit entry) carrying
``photo_id`` and ``recognition_id``; a matching recognition writes nothing.
The same photo records at most once (partial unique index), and a later
rejected receipt confirmation for that photo is a no-op.

No receipt sequence is introduced: mismatch ``created_at`` and
``shipyard_receipts.received_at`` are compared on the same ticket timeline.
"""

import os
import uuid
from io import BytesIO
from pathlib import Path

import psycopg2
import pytest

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
from services.shipyard.label_mismatch_service import record_label_mismatch
from services.shipyard.label_ocr import LabelOcrResult

LABEL_URL = "/api/shipyard/inbound/tickets/{ticket_id}/label-recognition"
RECEIPT_URL = "/api/shipyard/inbound/tickets/{ticket_id}/receipts"
AUDIT_ACTION = "SHIPYARD_LABEL_MISMATCHED"
MANUFACTURER = "测试船舶配件有限公司"

MIGRATION_PATH = (
    Path(__file__).resolve().parents[3]
    / "db"
    / "migrations"
    / "107_shipyard_label_mismatch_recognition.sql"
)


def _apply_migration():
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
def _current_label_mismatch_schema():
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


def _one(query, params=None):
    return _sql(query, params)[0]


def _execute(query, params=None):
    conn = get_raw_connection()
    cursor = conn.cursor()
    cursor.execute(query, params)
    cursor.close()


def _ocr(fields):
    return LabelOcrResult(
        provider="baidu",
        raw_text="\n".join(f"{key}: {value}" for key, value in fields.items()),
        raw_lines=[f"{key}: {value}" for key, value in fields.items()],
        fields=fields,
        confidence=0.98,
    )


def _label_fields(ship_no, *, item_spec="S-RPT", tag_suffix="1-1"):
    fields = {
        "ship_no": ship_no,
        "engineering_no": ship_no,
        "production_drawing_no": "D-001",
        "material_code": "MAT-B70",
        "item_name": "船用支架",
        "item_spec": item_spec,
        "batch_no": f"{ship_no}-BATCH-1",
        "label_quantity": "4",
    }
    if tag_suffix is not None:
        fields["tag_suffix"] = tag_suffix
    return fields


def _ticket(client, headers, *, quantity=4, item_spec="S-RPT", ship_no=None):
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
            manufacturer=MANUFACTURER,
            material_code="MAT-B70",
            item_name="船用支架",
            item_spec=item_spec,
        ),
        manifest_no=f"IN-B70-{uuid.uuid4().hex[:10]}",
    )
    assert preview.status_code == 201, preview.get_json()
    manifest = preview.get_json()["manifest"]
    confirmed = confirm_manifest(client, headers, manifest["manifest_id"])
    return ship_no, manifest, confirmed["tickets"][0]


def _mismatch_rows(ticket_id):
    return _sql(
        """
        SELECT mismatch_id, photo_id, recognition_id, warehouse_id, actor,
               manufacturer_name, scanned_fields, expected_fields
          FROM shipyard_label_mismatches
         WHERE ticket_id = %s
         ORDER BY created_at, mismatch_id
        """,
        (ticket_id,),
    )


def _mismatch_audits(ticket_id):
    return _sql(
        """
        SELECT details
          FROM audit_log
         WHERE action_type = %s
           AND details->>'ticket_id' = %s
         ORDER BY log_id
        """,
        (AUDIT_ACTION, ticket_id),
    )


def test_migration_107_is_idempotent_and_declared_in_schema():
    _apply_migration()
    connection = psycopg2.connect(os.environ["DATABASE_URL"])
    connection.autocommit = True
    try:
        cursor = connection.cursor()
        migration = MIGRATION_PATH.read_text(encoding="utf-8")
        cursor.execute(migration)
        cursor.execute(migration)

        cursor.execute(
            """
            SELECT column_name, data_type, is_nullable
              FROM information_schema.columns
             WHERE table_schema = 'public'
               AND table_name = 'shipyard_label_mismatches'
               AND column_name IN ('photo_id', 'recognition_id')
            """
        )
        assert dict(
            (name, (data_type, nullable))
            for name, data_type, nullable in cursor.fetchall()
        ) == {
            "photo_id": ("uuid", "YES"),
            "recognition_id": ("uuid", "YES"),
        }

        cursor.execute(
            """
            SELECT conname, confdeltype
              FROM pg_constraint
             WHERE conname IN (
                 'shipyard_label_mismatches_photo_id_fkey',
                 'shipyard_label_mismatches_recognition_id_fkey'
             )
            """
        )
        assert dict(cursor.fetchall()) == {
            "shipyard_label_mismatches_photo_id_fkey": "r",
            "shipyard_label_mismatches_recognition_id_fkey": "a",
        }

        cursor.execute(
            """
            SELECT indexname, indexdef
              FROM pg_indexes
             WHERE schemaname = 'public'
               AND indexname IN (
                   'uq_shipyard_label_mismatch_photo',
                   'ix_shipyard_label_mismatch_ticket'
               )
            """
        )
        indexes = dict(cursor.fetchall())
        assert "UNIQUE INDEX" in indexes["uq_shipyard_label_mismatch_photo"]
        assert "(photo_id)" in indexes["uq_shipyard_label_mismatch_photo"]
        assert "WHERE (photo_id IS NOT NULL)" in (
            indexes["uq_shipyard_label_mismatch_photo"]
        )
        assert "(ticket_id, created_at)" in (
            indexes["ix_shipyard_label_mismatch_ticket"]
        )
    finally:
        connection.close()

    schema = (
        Path(__file__).resolve().parents[3] / "db" / "schema.sql"
    ).read_text(encoding="utf-8")
    assert (
        "ADD COLUMN IF NOT EXISTS photo_id UUID,\n"
        "    ADD COLUMN IF NOT EXISTS recognition_id UUID;"
    ) in schema
    assert "uq_shipyard_label_mismatch_photo" in schema
    assert "ix_shipyard_label_mismatch_ticket" in schema


def test_recognition_mismatch_writes_one_row_with_photo_and_recognition(
    client, auth_headers, monkeypatch
):
    ship_no, manifest, ticket = _ticket(client, auth_headers)
    monkeypatch.setattr(
        receipt_service,
        "recognize_label_image",
        lambda _content: _ocr(_label_fields(ship_no, item_spec="S-WRONG")),
    )
    response = client.post(
        LABEL_URL.format(ticket_id=ticket["ticket_id"]),
        data={"file": (BytesIO(PNG_BYTES), "pallet-label.png")},
        content_type="multipart/form-data",
        headers=auth_headers,
    )
    assert response.status_code == 201, response.get_json()
    body = response.get_json()
    assert set(body) == {
        "matched",
        "needs_suffix",
        "recognized",
        "mismatches",
        "photo",
        "recognition",
        "ticket",
    }
    assert body["matched"] is False
    assert body["recognition"]["status"] == "NEEDS_REVIEW"
    assert [item["field"] for item in body["mismatches"]] == ["item_spec"]

    rows = _mismatch_rows(ticket["ticket_id"])
    assert len(rows) == 1
    (
        _mismatch_id,
        photo_id,
        recognition_id,
        warehouse_id,
        actor,
        manufacturer_name,
        scanned_fields,
        expected_fields,
    ) = rows[0]
    assert str(photo_id) == body["photo"]["photo_id"]
    assert str(recognition_id) == body["recognition"]["recognition_id"]
    assert warehouse_id == 1
    assert actor == "admin"
    assert manufacturer_name == MANUFACTURER
    assert scanned_fields == {"item_spec": "S-WRONG"}
    assert expected_fields == {"item_spec": "S-RPT"}

    audits = _mismatch_audits(ticket["ticket_id"])
    assert len(audits) == 1
    assert audits[0][0]["fields"] == ["item_spec"]
    assert audits[0][0]["photo_id"] == body["photo"]["photo_id"]
    assert audits[0][0]["recognition_id"] == body["recognition"]["recognition_id"]
    assert manifest["manifest_id"] == str(
        _one(
            "SELECT manifest_id FROM shipyard_label_mismatches "
            "WHERE ticket_id = %s",
            (ticket["ticket_id"],),
        )[0]
    )


def test_recognition_tag_suffix_mismatch_is_also_recorded(
    client, auth_headers, monkeypatch
):
    ship_no, _manifest, ticket = _ticket(client, auth_headers)
    monkeypatch.setattr(
        receipt_service,
        "recognize_label_image",
        lambda _content: _ocr(_label_fields(ship_no, tag_suffix=None)),
    )
    response = client.post(
        LABEL_URL.format(ticket_id=ticket["ticket_id"]),
        data={"file": (BytesIO(PNG_BYTES), "pallet-label.png")},
        content_type="multipart/form-data",
        headers=auth_headers,
    )
    assert response.status_code == 201, response.get_json()
    body = response.get_json()
    assert body["needs_suffix"] is True
    assert "tag_suffix" in [item["field"] for item in body["mismatches"]]

    rows = _mismatch_rows(ticket["ticket_id"])
    assert len(rows) == 1
    row = rows[0]
    assert row[1] is not None
    assert row[2] is not None
    assert "tag_suffix" in row[6]


def test_matching_recognition_writes_no_mismatch(client, auth_headers, monkeypatch):
    ship_no, _manifest, ticket = _ticket(client, auth_headers)
    monkeypatch.setattr(
        receipt_service,
        "recognize_label_image",
        lambda _content: _ocr(_label_fields(ship_no)),
    )
    response = client.post(
        LABEL_URL.format(ticket_id=ticket["ticket_id"]),
        data={"file": (BytesIO(PNG_BYTES), "pallet-label.png")},
        content_type="multipart/form-data",
        headers=auth_headers,
    )
    assert response.status_code == 201, response.get_json()
    body = response.get_json()
    assert body["matched"] is True
    assert body["mismatches"] == []
    assert _mismatch_rows(ticket["ticket_id"]) == []
    assert _mismatch_audits(ticket["ticket_id"]) == []


def test_same_photo_is_recorded_only_once(client, auth_headers, monkeypatch):
    ship_no, manifest, ticket = _ticket(client, auth_headers)
    monkeypatch.setattr(
        receipt_service,
        "recognize_label_image",
        lambda _content: _ocr(_label_fields(ship_no, item_spec="S-WRONG")),
    )
    response = client.post(
        LABEL_URL.format(ticket_id=ticket["ticket_id"]),
        data={"file": (BytesIO(PNG_BYTES), "pallet-label.png")},
        content_type="multipart/form-data",
        headers=auth_headers,
    )
    assert response.status_code == 201, response.get_json()
    row = _mismatch_rows(ticket["ticket_id"])[0]
    existing_id = str(row[0])
    payload = {
        "warehouse_id": 1,
        "ticket_id": ticket["ticket_id"],
        "manifest_id": manifest["manifest_id"],
        "ship_no": ship_no,
        "manufacturer_name": MANUFACTURER,
        "scanned_fields": {"item_spec": "S-WRONG"},
        "expected_fields": {"item_spec": "S-RPT"},
        "fields": ["item_spec"],
        "actor": "admin",
        "photo_id": str(row[1]),
        "recognition_id": str(row[2]),
    }
    session = _db.SessionLocal()
    try:
        repeated = record_label_mismatch(session, payload=payload)
        session.commit()
    finally:
        session.close()
    assert repeated == existing_id
    assert len(_mismatch_rows(ticket["ticket_id"])) == 1
    assert len(_mismatch_audits(ticket["ticket_id"])) == 1


def test_rejected_confirmation_does_not_duplicate_recognition_row(
    client, auth_headers, monkeypatch
):
    ship_no, _manifest, ticket = _ticket(client, auth_headers)
    monkeypatch.setattr(
        receipt_service,
        "recognize_label_image",
        lambda _content: _ocr(_label_fields(ship_no, item_spec="S-WRONG")),
    )
    recognized = client.post(
        LABEL_URL.format(ticket_id=ticket["ticket_id"]),
        data={"file": (BytesIO(PNG_BYTES), "pallet-label.png")},
        content_type="multipart/form-data",
        headers=auth_headers,
    )
    assert recognized.status_code == 201, recognized.get_json()
    body = recognized.get_json()
    rejected = client.post(
        RECEIPT_URL.format(ticket_id=ticket["ticket_id"]),
        json={
            "idempotency_key": f"receipt-b70-{uuid.uuid4()}",
            "received_quantity": 4,
            "pallets": [
                {
                    "tag_suffix": "1-1",
                    "label_recognition_id": body["recognition"]["recognition_id"],
                    "photo_id": body["photo"]["photo_id"],
                }
            ],
        },
        headers=auth_headers,
    )
    assert rejected.status_code == 422, rejected.get_json()
    assert rejected.get_json()["error"] == "pallet_validation_failed"
    assert rejected.get_json()["mismatches"][0]["field"] == "item_spec"

    rows = _mismatch_rows(ticket["ticket_id"])
    assert len(rows) == 1
    assert str(rows[0][1]) == body["photo"]["photo_id"]
    assert str(rows[0][2]) == body["recognition"]["recognition_id"]
    assert len(_mismatch_audits(ticket["ticket_id"])) == 1


def test_rejected_confirmation_without_recognition_record_still_writes(
    client, auth_headers, monkeypatch
):
    """A rejection that skipped the recognition write still records once."""

    ship_no, _manifest, ticket = _ticket(client, auth_headers)
    monkeypatch.setattr(
        receipt_service,
        "recognize_label_image",
        lambda _content: _ocr(_label_fields(ship_no, item_spec="S-WRONG")),
    )
    # Simulate a mismatch row that was never written at recognition time.
    original_record = receipt_service.record_label_mismatch
    monkeypatch.setattr(
        receipt_service,
        "record_label_mismatch",
        lambda *args, **kwargs: "bypassed",
    )
    recognized = client.post(
        LABEL_URL.format(ticket_id=ticket["ticket_id"]),
        data={"file": (BytesIO(PNG_BYTES), "pallet-label.png")},
        content_type="multipart/form-data",
        headers=auth_headers,
    )
    assert recognized.status_code == 201, recognized.get_json()
    assert _mismatch_rows(ticket["ticket_id"]) == []
    body = recognized.get_json()
    monkeypatch.setattr(receipt_service, "record_label_mismatch", original_record)
    rejected = client.post(
        RECEIPT_URL.format(ticket_id=ticket["ticket_id"]),
        json={
            "idempotency_key": f"receipt-b70-{uuid.uuid4()}",
            "received_quantity": 4,
            "pallets": [
                {
                    "tag_suffix": "1-1",
                    "label_recognition_id": body["recognition"]["recognition_id"],
                    "photo_id": body["photo"]["photo_id"],
                }
            ],
        },
        headers=auth_headers,
    )
    assert rejected.status_code == 422, rejected.get_json()
    rows = _mismatch_rows(ticket["ticket_id"])
    assert len(rows) == 1
    assert str(rows[0][1]) == body["photo"]["photo_id"]
    assert str(rows[0][2]) == body["recognition"]["recognition_id"]
    assert len(_mismatch_audits(ticket["ticket_id"])) == 1


def test_mismatch_and_receipt_can_be_ordered_on_the_same_timeline(
    client, auth_headers, monkeypatch
):
    ship_no, _manifest, ticket = _ticket(client, auth_headers)
    ocr_results = [
        _ocr(_label_fields(ship_no, item_spec="S-WRONG")),
        _ocr(_label_fields(ship_no)),
    ]
    monkeypatch.setattr(
        receipt_service,
        "recognize_label_image",
        lambda _content: ocr_results.pop(0),
    )
    mismatched = client.post(
        LABEL_URL.format(ticket_id=ticket["ticket_id"]),
        data={"file": (BytesIO(PNG_BYTES), "pallet-label.png")},
        content_type="multipart/form-data",
        headers=auth_headers,
    )
    assert mismatched.status_code == 201, mismatched.get_json()
    matching = client.post(
        LABEL_URL.format(ticket_id=ticket["ticket_id"]),
        data={"file": (BytesIO(PNG_BYTES), "pallet-label.png")},
        content_type="multipart/form-data",
        headers=auth_headers,
    )
    assert matching.status_code == 201, matching.get_json()
    matching_body = matching.get_json()
    received = client.post(
        RECEIPT_URL.format(ticket_id=ticket["ticket_id"]),
        json={
            "idempotency_key": f"receipt-b70-{uuid.uuid4()}",
            "received_quantity": 4,
            "pallets": [
                {
                    "tag_suffix": "1-1",
                    "label_recognition_id": matching_body["recognition"][
                        "recognition_id"
                    ],
                    "photo_id": matching_body["photo"]["photo_id"],
                }
            ],
        },
        headers=auth_headers,
    )
    assert received.status_code == 200, received.get_json()

    # NOW() is the transaction start in the test harness, so pin the mismatch
    # one minute before the receipt to make the ordering deterministic.
    _execute(
        """
        UPDATE shipyard_label_mismatches
           SET created_at = (
               SELECT received_at - interval '1 minute'
                 FROM shipyard_receipts
                WHERE ticket_id = %s
           )
         WHERE ticket_id = %s
        """,
        (ticket["ticket_id"], ticket["ticket_id"]),
    )
    events = _sql(
        """
        SELECT kind, at
          FROM (
                SELECT 'MISMATCH' AS kind, created_at AS at
                  FROM shipyard_label_mismatches
                 WHERE ticket_id = %s
                UNION ALL
                SELECT 'RECEIPT' AS kind, received_at AS at
                  FROM shipyard_receipts
                 WHERE ticket_id = %s
               ) events
         ORDER BY at, kind
        """,
        (ticket["ticket_id"], ticket["ticket_id"]),
    )
    assert [row[0] for row in events] == ["MISMATCH", "RECEIPT"]
    assert all(row[1] is not None for row in events)
    assert events[0][1] < events[1][1]


def test_historical_null_photo_rows_remain_readable(client, auth_headers):
    ship_no, manifest, ticket = _ticket(client, auth_headers)
    mismatch_id = _one(
        """
        INSERT INTO shipyard_label_mismatches
            (warehouse_id, ticket_id, manifest_id, ship_no,
             manufacturer_name, scanned_fields, expected_fields, actor)
        VALUES (1, %s, %s, %s, %s, '{}'::jsonb, '{}'::jsonb, 'admin')
        RETURNING mismatch_id
        """,
        (
            ticket["ticket_id"],
            manifest["manifest_id"],
            ship_no,
            MANUFACTURER,
        ),
    )[0]
    row = _one(
        """
        SELECT mismatch_id, photo_id, recognition_id, actor
          FROM shipyard_label_mismatches
         WHERE mismatch_id = %s
        """,
        (mismatch_id,),
    )
    assert str(row[0]) == str(mismatch_id)
    assert row[1] is None
    assert row[2] is None
    assert row[3] == "admin"


def test_quality_report_counts_recognition_stage_mismatch(
    client, auth_headers, monkeypatch
):
    ship_no, _manifest, ticket = _ticket(client, auth_headers)
    monkeypatch.setattr(
        receipt_service,
        "recognize_label_image",
        lambda _content: _ocr(_label_fields(ship_no, item_spec="S-WRONG")),
    )
    recognized = client.post(
        LABEL_URL.format(ticket_id=ticket["ticket_id"]),
        data={"file": (BytesIO(PNG_BYTES), "pallet-label.png")},
        content_type="multipart/form-data",
        headers=auth_headers,
    )
    assert recognized.status_code == 201, recognized.get_json()

    report = client.get(
        "/api/shipyard/reports/quality?warehouse_id=1",
        headers=auth_headers,
    )
    assert report.status_code == 200, report.get_json()
    rows = [
        row
        for row in report.get_json()["manufacturers"]
        if row["manufacturer_name"] == MANUFACTURER
    ]
    assert len(rows) == 1
    assert rows[0]["label_mismatch_count"] == 1
