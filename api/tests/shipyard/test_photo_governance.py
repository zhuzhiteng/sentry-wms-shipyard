"""Photo governance: watermark, tamper guard and 90-day retention (B61).

Covers D-35 (the watermark is burned into the pixels, the evidence columns are
frozen) and D-39 (90-day retention that only clears bytes, never rows).

The watermark tests use a *real* PNG generated with Pillow; the rest of the
suite keeps uploading the 16-byte PNG header stub, which does not decode and
therefore falls back to "store the original bytes" (the documented,
non-blocking failure path of ``photo_watermark``).
"""

import hashlib
import os
import uuid
from io import BytesIO
from pathlib import Path

import psycopg2
import pytest
from PIL import Image, ImageChops

from db_test_context import get_raw_connection
from shipyard.helpers import (
    BROKEN_PNG_BYTES,
    PNG_BYTES,
    confirm_manifest,
    create_binding,
    create_zone_mapping,
    single_line_manifest_bytes,
    upload_manifest,
)
from tests.shipyard.test_outbound_exception import (
    ITEM_NAME,
    ITEM_SPEC,
    MATERIAL,
    _ocr_result,
    _prepare_task,
)
from tests.shipyard.test_outbound_returns import _create_role_user
from tests.shipyard.test_ticket_active_task import _probe

from models import database as _db
from services.shipyard import photo_watermark, receipt_service

MIGRATION_PATH = (
    Path(__file__).resolve().parents[3]
    / "db"
    / "migrations"
    / "104_shipyard_photo_governance.sql"
)
SCHEMA_PATH = Path(__file__).resolve().parents[3] / "db" / "schema.sql"

RETENTION_URL = "/api/shipyard/photos/retention"
PURGE_URL = "/api/shipyard/photos/purge"
VERIFY_URL = "/api/shipyard/photos/{photo_id}/verify"
VOID_URL = "/api/shipyard/photos/{photo_id}/void"
DOWNLOAD_URL = "/api/shipyard/photos/{photo_id}"
LABEL_URL = "/api/shipyard/inbound/tickets/{ticket_id}/label-recognition"
TASK_LABEL_URL = "/api/shipyard/outbound/tasks/{task_id}/label-recognition"
EXCEPTION_PHOTO_URL = "/api/shipyard/outbound/tasks/{task_id}/exception-photos"

PHOTO_COLUMNS = """
    photo_id, photo_kind, tag_suffix, file_size, file_sha256, file_bytes,
    purged_at, created_at, voided_at, voided_by, void_reason
"""


# --- helpers --------------------------------------------------------------


def _sql(query, params=None):
    connection = get_raw_connection()
    cursor = connection.cursor()
    cursor.execute(query, params)
    rows = cursor.fetchall()
    cursor.close()
    return rows


def _one(query, params=None):
    rows = _sql(query, params)
    assert rows, query
    return rows[0]


def _scalar(query, params=None):
    return _one(query, params)[0]


def _png(width=320, height=240, color=(20, 80, 140)):
    """A real, decodable PNG so the watermark path actually runs."""
    buffer = BytesIO()
    Image.new("RGB", (width, height), color).save(buffer, "PNG")
    return buffer.getvalue()


def _open(content):
    return Image.open(BytesIO(content))


def _ticket(client, headers, *, quantity=4):
    ship_no = f"H{uuid.uuid4().hex[:8].upper()}"
    create_binding(client, headers, ship_no, drawing="D-001")
    create_zone_mapping(client, headers, ship_no)
    preview = upload_manifest(
        client,
        headers,
        single_line_manifest_bytes(
            ship_no,
            quantity=quantity,
            drawing="D-001",
            material_code="MAT-PHOTO",
            item_name="船用支架",
            item_spec="S-PHOTO",
        ),
        manifest_no=f"IN-PHOTO-{uuid.uuid4().hex[:10]}",
    )
    assert preview.status_code == 201, preview.get_json()
    ticket = confirm_manifest(
        client,
        headers,
        preview.get_json()["manifest"]["manifest_id"],
    )["tickets"][0]
    return {**ticket, "ship_no": ship_no}


def _insert_photo(
    ticket_id,
    *,
    content=None,
    sha256=None,
    photo_kind="PALLET",
    tag_suffix=None,
    created_at=None,
    uploaded_by="demo_shipyard_receiver",
):
    content = PNG_BYTES if content is None else content
    digest = sha256 or hashlib.sha256(content).hexdigest()
    return str(
        _scalar(
            """
            INSERT INTO shipyard_photos
                (ticket_id, warehouse_id, tag_suffix, photo_kind, file_name,
                 content_type, file_size, file_sha256, file_bytes, uploaded_by,
                 created_at)
            VALUES
                (%s, 1, %s, %s, %s, 'image/png', %s, %s, %s, %s,
                 COALESCE(%s, NOW()))
            RETURNING photo_id
            """,
            (
                ticket_id,
                tag_suffix,
                photo_kind,
                f"{photo_kind.lower()}-{uuid.uuid4().hex[:6]}.png",
                len(content),
                digest,
                content,
                uploaded_by,
                created_at,
            ),
        )
    )


def _photo_row(photo_id):
    connection = get_raw_connection()
    cursor = connection.cursor()
    cursor.execute(
        f"SELECT {PHOTO_COLUMNS} FROM shipyard_photos WHERE photo_id = %s",  # noqa: S608
        (photo_id,),
    )
    row = cursor.fetchone()
    cursor.close()
    return row


def _post_photo(client, headers, url, content, name="photo.png"):
    return client.post(
        url,
        data={"file": (BytesIO(content), name)},
        content_type="multipart/form-data",
        headers=headers,
    )


# --- migration 104 --------------------------------------------------------


def test_migration_104_is_idempotent_and_installs_the_append_only_guard():
    connection = psycopg2.connect(os.environ["DATABASE_URL"])
    connection.autocommit = True
    try:
        migration = MIGRATION_PATH.read_text(encoding="utf-8")
        cursor = connection.cursor()
        cursor.execute(migration)
        cursor.execute(migration)

        cursor.execute(
            """
            SELECT is_nullable
              FROM information_schema.columns
             WHERE table_name = 'shipyard_photos'
               AND column_name IN ('purged_at', 'file_bytes')
             ORDER BY column_name
            """
        )
        assert [row[0] for row in cursor.fetchall()] == ["YES", "YES"]

        cursor.execute(
            """
            SELECT column_name
              FROM information_schema.columns
             WHERE table_name = 'shipyard_photos'
               AND column_name IN ('voided_at', 'voided_by', 'void_reason')
             ORDER BY column_name
            """
        )
        assert [row[0] for row in cursor.fetchall()] == [
            "void_reason",
            "voided_at",
            "voided_by",
        ]

        cursor.execute(
            """
            SELECT indexdef
              FROM pg_indexes
             WHERE schemaname = 'public'
               AND indexname = 'ix_shipyard_photo_retention'
            """
        )
        indexdef = cursor.fetchone()[0]
        assert "(created_at)" in indexdef
        assert "WHERE (purged_at IS NULL)" in indexdef

        cursor.execute(
            """
            SELECT tgname
              FROM pg_trigger
             WHERE tgrelid = 'shipyard_photos'::regclass
               AND NOT tgisinternal
            """
        )
        assert "shipyard_photos_append_only" in {
            row[0] for row in cursor.fetchall()
        }

        cursor.execute(
            """
            SELECT pg_get_constraintdef(oid)
              FROM pg_constraint
             WHERE conrelid = 'shipyard_photos'::regclass
               AND conname = 'shipyard_photo_purged_state'
            """
        )
        assert "purged_at" in cursor.fetchone()[0]

        cursor.execute(
            """
            SELECT indexdef
              FROM pg_indexes
             WHERE schemaname = 'public'
               AND indexname = 'ix_shipyard_photo_voided'
            """
        )
        assert "WHERE (voided_at IS NOT NULL)" in cursor.fetchone()[0]
    finally:
        connection.close()


def test_schema_sql_carries_the_photo_governance_block():
    schema = SCHEMA_PATH.read_text(encoding="utf-8")
    assert "ADD COLUMN IF NOT EXISTS purged_at TIMESTAMPTZ" in schema
    assert "ix_shipyard_photo_retention" in schema
    assert "CREATE OR REPLACE FUNCTION shipyard_photos_append_only()" in schema
    assert "CREATE TRIGGER shipyard_photos_append_only" in schema


# --- watermark ------------------------------------------------------------


def test_watermark_label_matches_the_documented_shape():
    session = _db.SessionLocal()
    try:
        label = photo_watermark.watermark_label(
            session, warehouse_id=1, actor="demo_shipyard_receiver"
        )
    finally:
        session.close()
    stamp, warehouse_name, actor = [part.strip() for part in label.split("·")]
    assert len(stamp) == len("2026-12-14 09:30:00")
    assert stamp[4] == "-" and stamp[7] == "-" and stamp[10] == " "
    assert stamp[13] == ":" and stamp[16] == ":"
    assert warehouse_name
    assert actor == "demo_shipyard_receiver"


def test_receipt_label_photo_is_watermarked_in_place(client, auth_headers, monkeypatch):
    ticket = _ticket(client, auth_headers)
    original = _png()
    monkeypatch.setattr(
        receipt_service,
        "recognize_label_image",
        lambda _content: _ocr_result(
            {
                "ship_no": ticket["ship_no"],
                "engineering_no": ticket["ship_no"],
                "production_drawing_no": "D-001",
                "material_code": "MAT-PHOTO",
                "item_name": "船用支架",
                "item_spec": "S-PHOTO",
                "batch_no": f"{ticket['ship_no']}-BATCH-1",
                "tag_suffix": "1-1",
                "label_quantity": "4",
            }
        ),
    )
    response = _post_photo(
        client,
        auth_headers,
        LABEL_URL.format(ticket_id=ticket["ticket_id"]),
        original,
        name="pallet-label.png",
    )
    assert response.status_code == 201, response.get_json()
    photo = response.get_json()["photo"]

    row = _photo_row(photo["photo_id"])
    stored = bytes(row[5])
    assert stored != original
    assert row[3] == len(stored)
    assert row[4] == hashlib.sha256(stored).hexdigest()
    # The size is untouched; only the bottom-right corner gained pixels.
    before = _open(original)
    after = _open(stored)
    assert after.size == before.size
    diff = ImageChops.difference(before.convert("RGB"), after.convert("RGB"))
    assert diff.getbbox() is not None
    assert diff.getbbox()[2] > before.size[0] // 2


@pytest.mark.parametrize(
    "photo_kind", ["PALLET", "GROUP", "AREA", "DIFFERENCE"]
)
def test_every_receipt_photo_kind_gets_the_watermark(
    client, auth_headers, photo_kind
):
    ticket = _ticket(client, auth_headers)
    original = _png(240, 180)
    session = _db.SessionLocal()
    try:
        payload = receipt_service.save_ticket_photo(
            session,
            ticket_id=ticket["ticket_id"],
            photo_kind=photo_kind,
            tag_suffix=None,
            file_name=f"{photo_kind.lower()}.png",
            content_type="image/png",
            content=original,
            uploaded_by="demo_shipyard_receiver",
        )
    finally:
        session.close()
    photo = payload["photo"]
    assert photo["purged_at"] is None
    assert photo["sha256"] == photo["file_sha256"]

    row = _photo_row(photo["photo_id"])
    stored = bytes(row[5])
    assert stored != original
    assert _open(stored).size == _open(original).size


def test_outbound_label_photo_is_never_watermarked(
    client, auth_headers, monkeypatch
):
    flow = _prepare_task(client, auth_headers, monkeypatch)
    task_id = flow["task"]["task_id"]
    original = _png()
    monkeypatch.setattr(
        "services.shipyard.outbound_turnover_service.recognize_label_image",
        lambda _content: _ocr_result(
            {
                "material_code": MATERIAL,
                "item_name": ITEM_NAME,
                "item_spec": ITEM_SPEC,
                "batch_no": f"{flow['ship_no']}-BATCH-1",
                "tag_suffix": "1-1",
                "label_quantity": "4",
            }
        ),
    )
    response = _post_photo(
        client,
        auth_headers,
        TASK_LABEL_URL.format(task_id=task_id),
        original,
        name="outbound-label.png",
    )
    assert response.status_code == 201, response.get_json()
    photo_id = response.get_json()["photo"]["photo_id"]

    row = _photo_row(photo_id)
    assert bytes(row[5]) == original
    assert row[3] == len(original)
    assert row[4] == hashlib.sha256(original).hexdigest()


@pytest.mark.parametrize("photo_kind", ["PALLET", "AREA", "EXCEPTION"])
def test_outbound_exception_photos_are_watermarked(
    client, auth_headers, monkeypatch, photo_kind
):
    flow = _prepare_task(client, auth_headers, monkeypatch)
    original = _png(400, 300)
    response = client.post(
        EXCEPTION_PHOTO_URL.format(task_id=flow["task"]["task_id"]),
        data={
            "photo_kind": photo_kind,
            "file": (BytesIO(original), f"{photo_kind.lower()}.png"),
        },
        content_type="multipart/form-data",
        headers=auth_headers,
    )
    assert response.status_code == 201, response.get_json()
    row = _photo_row(response.get_json()["photo"]["photo_id"])
    stored = bytes(row[5])
    assert stored != original
    assert _open(stored).size == _open(original).size


def test_undecodable_bytes_are_stored_untouched_with_an_error(caplog):
    # B62: upload validation rejects undecodable bytes, so this is the defensive
    # last resort of the watermark -- it logs at ERROR and never blocks a write.
    # The historical PNG header stub (magic + IHDR, no IDAT) is that case.
    result = photo_watermark.apply_watermark(
        BROKEN_PNG_BYTES, "image/png", "2026-12-14 09:30:00 · 仓 · 人"
    )
    assert result == BROKEN_PNG_BYTES
    assert "watermark skipped" in caplog.text
    assert "validation was bypassed" in caplog.text


# --- tamper guard ---------------------------------------------------------


def test_evidence_bytes_cannot_be_updated(client, auth_headers):
    ticket = _ticket(client, auth_headers)
    photo_id = _insert_photo(ticket["ticket_id"])
    error = _probe(
        "UPDATE shipyard_photos SET file_bytes = %s WHERE photo_id = %s",
        (PNG_BYTES + b"tampered", photo_id),
    )
    assert error == "CheckViolation"
    assert bytes(_photo_row(photo_id)[5]) == PNG_BYTES


def test_evidence_digest_and_size_are_frozen(client, auth_headers):
    ticket = _ticket(client, auth_headers)
    photo_id = _insert_photo(ticket["ticket_id"])
    assert (
        _probe(
            "UPDATE shipyard_photos SET file_sha256 = %s WHERE photo_id = %s",
            ("f" * 64, photo_id),
        )
        == "CheckViolation"
    )
    assert (
        _probe(
            "UPDATE shipyard_photos SET file_size = 1 WHERE photo_id = %s",
            (photo_id,),
        )
        == "CheckViolation"
    )


def test_a_photo_cannot_be_deleted(client, auth_headers):
    ticket = _ticket(client, auth_headers)
    photo_id = _insert_photo(ticket["ticket_id"])
    assert (
        _probe("DELETE FROM shipyard_photos WHERE photo_id = %s", (photo_id,))
        == "CheckViolation"
    )
    assert _scalar(
        "SELECT COUNT(*) FROM shipyard_photos WHERE photo_id = %s", (photo_id,)
    ) == 1


def test_binding_metadata_can_still_be_updated(client, auth_headers):
    ticket = _ticket(client, auth_headers)
    photo_id = _insert_photo(ticket["ticket_id"])
    assert (
        _probe(
            "UPDATE shipyard_photos SET tag_suffix = %s WHERE photo_id = %s",
            ("9-9", photo_id),
        )
        is None
    )
    assert _photo_row(photo_id)[2] == "9-9"


# --- verify ---------------------------------------------------------------


def test_verify_confirms_an_untouched_photo(client, auth_headers):
    ticket = _ticket(client, auth_headers)
    photo_id = _insert_photo(ticket["ticket_id"])
    response = client.get(
        VERIFY_URL.format(photo_id=photo_id), headers=auth_headers
    )
    assert response.status_code == 200, response.get_json()
    body = response.get_json()
    assert set(body) == {
        "photo_id",
        "file_sha256",
        "computed",
        "match",
        "purged",
        "voided",
    }
    assert body["match"] is True
    assert body["purged"] is False
    assert body["voided"] is False
    assert body["computed"] == body["file_sha256"]
    assert body["file_sha256"] == hashlib.sha256(PNG_BYTES).hexdigest()


def test_verify_flags_a_digest_that_does_not_match_the_bytes(
    client, auth_headers
):
    ticket = _ticket(client, auth_headers)
    photo_id = _insert_photo(ticket["ticket_id"], sha256="a" * 64)
    response = client.get(
        VERIFY_URL.format(photo_id=photo_id), headers=auth_headers
    )
    assert response.status_code == 200, response.get_json()
    body = response.get_json()
    assert body["match"] is False
    assert body["computed"] == hashlib.sha256(PNG_BYTES).hexdigest()
    assert body["computed"] != body["file_sha256"]


# --- void (D-40, mistaken upload) ----------------------------------------


def test_void_marks_the_photo_and_keeps_every_byte(client, auth_headers):
    ticket = _ticket(client, auth_headers)
    photo_id = _insert_photo(ticket["ticket_id"])
    before = _photo_row(photo_id)

    response = client.post(
        VOID_URL.format(photo_id=photo_id),
        json={"reason": "重复上传，正确照片见下一张"},
        headers=auth_headers,
    )
    assert response.status_code == 200, response.get_json()
    body = response.get_json()
    assert body["photo_id"] == photo_id
    assert body["voided_at"]
    assert body["voided_by"] == "admin"
    assert body["void_reason"] == "重复上传，正确照片见下一张"

    after = _photo_row(photo_id)
    assert after[5] == before[5]  # file_bytes untouched
    assert after[4] == before[4]  # file_sha256 untouched
    assert after[3] == before[3]  # file_size untouched
    assert after[8] is not None  # voided_at
    assert after[9] == "admin"
    assert after[10] == "重复上传，正确照片见下一张"

    # The bytes are still readable and still match their digest.
    download = client.get(
        DOWNLOAD_URL.format(photo_id=photo_id), headers=auth_headers
    )
    assert download.status_code == 200
    assert download.data == PNG_BYTES
    verify = client.get(
        VERIFY_URL.format(photo_id=photo_id), headers=auth_headers
    )
    assert verify.get_json()["match"] is True
    assert verify.get_json()["voided"] is True

    audit = _sql(
        """
        SELECT details FROM audit_log
         WHERE action_type = 'SHIPYARD_PHOTO_VOIDED'
        """
    )
    assert len(audit) == 1
    assert audit[0][0]["photo_id"] == photo_id
    assert audit[0][0]["reason"] == "重复上传，正确照片见下一张"


def test_a_photo_can_only_be_voided_once(client, auth_headers):
    ticket = _ticket(client, auth_headers)
    photo_id = _insert_photo(ticket["ticket_id"])
    first = client.post(
        VOID_URL.format(photo_id=photo_id),
        json={"reason": "第一次"},
        headers=auth_headers,
    )
    assert first.status_code == 200, first.get_json()

    second = client.post(
        VOID_URL.format(photo_id=photo_id),
        json={"reason": "第二次"},
        headers=auth_headers,
    )
    assert second.status_code == 409, second.get_json()
    assert second.get_json()["error"] == "photo_already_voided"
    assert _photo_row(photo_id)[10] == "第一次"

    # The trigger enforces the same rule for anyone reaching the table directly.
    assert (
        _probe(
            "UPDATE shipyard_photos SET void_reason = %s WHERE photo_id = %s",
            ("绕过应用", photo_id),
        )
        == "CheckViolation"
    )


def test_void_requires_a_non_blank_reason(client, auth_headers):
    ticket = _ticket(client, auth_headers)
    photo_id = _insert_photo(ticket["ticket_id"])
    for body in ({}, {"reason": "   "}, {"reason": ""}, {"reason": "x" * 501}):
        response = client.post(
            VOID_URL.format(photo_id=photo_id), json=body, headers=auth_headers
        )
        assert response.status_code == 400, (body, response.get_json())
    assert _photo_row(photo_id)[8] is None


def test_void_needs_a_supervisor(client, auth_headers):
    ticket = _ticket(client, auth_headers)
    photo_id = _insert_photo(ticket["ticket_id"])
    outbound_headers = _create_role_user(
        client,
        auth_headers,
        role="OUTBOUND",
        page_keys=["shipyard-outbound"],
        warehouse_ids=[1],
    )
    denied = client.post(
        VOID_URL.format(photo_id=photo_id),
        json={"reason": "不是我的活"},
        headers=outbound_headers,
    )
    assert denied.status_code == 403, denied.get_json()
    assert denied.get_json()["error"] == "role_forbidden"
    assert _photo_row(photo_id)[8] is None


# --- retention ------------------------------------------------------------


def test_retention_is_a_dry_run(client, auth_headers):
    ticket = _ticket(client, auth_headers)
    old_photo = _insert_photo(
        ticket["ticket_id"], created_at="2020-01-01T00:00:00Z"
    )
    fresh_photo = _insert_photo(ticket["ticket_id"])
    before = _scalar("SELECT COUNT(*) FROM shipyard_photos")

    response = client.get(RETENTION_URL, headers=auth_headers)
    assert response.status_code == 200, response.get_json()
    body = response.get_json()
    assert set(body) == {
        "retention_days",
        "cutoff",
        "expired_count",
        "expired_bytes",
        "oldest_created_at",
    }
    assert body["retention_days"] == 90
    assert body["expired_count"] == 1
    assert body["expired_bytes"] == len(PNG_BYTES)
    assert body["oldest_created_at"].startswith("2020-01-01")

    assert _scalar("SELECT COUNT(*) FROM shipyard_photos") == before
    assert _photo_row(old_photo)[5] is not None
    assert _photo_row(fresh_photo)[5] is not None


@pytest.mark.parametrize("raw", ["", "abc", "0", "-5"])
def test_invalid_retention_days_fall_back_to_ninety(
    client, auth_headers, monkeypatch, raw
):
    monkeypatch.setenv("SHIPYARD_PHOTO_RETENTION_DAYS", raw)
    response = client.get(RETENTION_URL, headers=auth_headers)
    assert response.status_code == 200, response.get_json()
    assert response.get_json()["retention_days"] == 90


def test_a_positive_retention_override_is_used(client, auth_headers, monkeypatch):
    monkeypatch.setenv("SHIPYARD_PHOTO_RETENTION_DAYS", "30")
    response = client.get(RETENTION_URL, headers=auth_headers)
    assert response.status_code == 200, response.get_json()
    assert response.get_json()["retention_days"] == 30


# --- purge ----------------------------------------------------------------


def test_purge_clears_bytes_but_keeps_the_row_and_the_hash(
    client, auth_headers
):
    ticket = _ticket(client, auth_headers)
    old_photo = _insert_photo(
        ticket["ticket_id"], created_at="2020-01-01T00:00:00Z", tag_suffix="1-1"
    )
    fresh_photo = _insert_photo(ticket["ticket_id"], tag_suffix="2-2")
    before_count = _scalar("SELECT COUNT(*) FROM shipyard_photos")
    before_row = _photo_row(old_photo)

    response = client.post(
        PURGE_URL, json={"confirm": "PURGE"}, headers=auth_headers
    )
    assert response.status_code == 200, response.get_json()
    body = response.get_json()
    assert body == {"purged_count": 1, "freed_bytes": len(PNG_BYTES)}

    after_row = _photo_row(old_photo)
    assert after_row[3] == before_row[3]  # file_size kept
    assert after_row[4] == before_row[4]  # file_sha256 kept
    assert after_row[5] is None
    assert after_row[6] is not None
    assert _photo_row(fresh_photo)[5] is not None
    assert _scalar("SELECT COUNT(*) FROM shipyard_photos") == before_count

    # A purged photo is "gone on purpose", not a 500.
    download = client.get(
        DOWNLOAD_URL.format(photo_id=old_photo), headers=auth_headers
    )
    assert download.status_code == 410, download.get_json()
    assert download.get_json()["error"] == "photo_purged"

    verify = client.get(
        VERIFY_URL.format(photo_id=old_photo), headers=auth_headers
    )
    assert verify.status_code == 200, verify.get_json()
    assert verify.get_json()["purged"] is True
    assert verify.get_json()["match"] is None
    assert verify.get_json()["computed"] is None


def test_purge_writes_exactly_one_audit_row(client, auth_headers):
    ticket = _ticket(client, auth_headers)
    _insert_photo(ticket["ticket_id"], created_at="2020-01-01T00:00:00Z")
    _insert_photo(ticket["ticket_id"], created_at="2020-02-01T00:00:00Z")
    before = _scalar(
        "SELECT COUNT(*) FROM audit_log WHERE action_type = 'SHIPYARD_PHOTO_PURGED'"
    )

    response = client.post(
        PURGE_URL, json={"confirm": "PURGE"}, headers=auth_headers
    )
    assert response.status_code == 200, response.get_json()
    assert response.get_json()["purged_count"] == 2

    rows = _sql(
        """
        SELECT details
          FROM audit_log
         WHERE action_type = 'SHIPYARD_PHOTO_PURGED'
         ORDER BY log_id DESC
        """
    )
    assert len(rows) - before == 1
    details = rows[0][0]
    assert details["purged_count"] == 2
    assert details["freed_bytes"] == 2 * len(PNG_BYTES)
    assert details["retention_days"] == 90


def test_purging_twice_is_a_no_op(client, auth_headers):
    ticket = _ticket(client, auth_headers)
    _insert_photo(ticket["ticket_id"], created_at="2020-01-01T00:00:00Z")
    first = client.post(PURGE_URL, json={"confirm": "PURGE"}, headers=auth_headers)
    assert first.status_code == 200, first.get_json()
    assert first.get_json()["purged_count"] == 1

    second = client.post(PURGE_URL, json={"confirm": "PURGE"}, headers=auth_headers)
    assert second.status_code == 200, second.get_json()
    assert second.get_json() == {"purged_count": 0, "freed_bytes": 0}


def test_purge_requires_the_confirmation_word(client, auth_headers):
    ticket = _ticket(client, auth_headers)
    photo_id = _insert_photo(ticket["ticket_id"], created_at="2020-01-01T00:00:00Z")

    for body in ({}, {"confirm": "purge"}, {"confirm": "YES"}):
        response = client.post(PURGE_URL, json=body, headers=auth_headers)
        assert response.status_code == 400, response.get_json()
    assert _photo_row(photo_id)[5] is not None


def test_purge_limit_is_respected_and_clamped(client, auth_headers):
    ticket = _ticket(client, auth_headers)
    for index in range(3):
        _insert_photo(
            ticket["ticket_id"],
            created_at=f"2020-0{index + 1}-01T00:00:00Z",
        )
    response = client.post(
        PURGE_URL, json={"confirm": "PURGE", "limit": 2}, headers=auth_headers
    )
    assert response.status_code == 200, response.get_json()
    assert response.get_json()["purged_count"] == 2

    too_big = client.post(
        PURGE_URL, json={"confirm": "PURGE", "limit": 5000}, headers=auth_headers
    )
    assert too_big.status_code == 400, too_big.get_json()


def test_purge_and_retention_need_a_supervisor(client, auth_headers):
    outbound_headers = _create_role_user(
        client,
        auth_headers,
        role="OUTBOUND",
        page_keys=["shipyard-outbound"],
        warehouse_ids=[1],
    )
    denied = client.post(
        PURGE_URL, json={"confirm": "PURGE"}, headers=outbound_headers
    )
    assert denied.status_code == 403, denied.get_json()
    assert denied.get_json()["error"] == "role_forbidden"

    denied_retention = client.get(RETENTION_URL, headers=outbound_headers)
    assert denied_retention.status_code == 403, denied_retention.get_json()
