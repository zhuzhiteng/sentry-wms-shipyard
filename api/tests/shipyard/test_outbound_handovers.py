"""Receiver handover for a loaded outbound order (回单签收, B63 / D-36).

A handover is the receiver's side of the story: the cargo left (``LOADED``) and
somebody signed for it. It is deliberately separate from the loading
confirmation -- loading is the driver's step -- and D-36 allows repeated
back-fill, so the newest ``received_at`` is "the current handover".

The photo is optional but, when present, is order-level evidence: it carries
the D-35 watermark and is stored as ``photo_kind='HANDOVER'`` with ``ticket_id``
NULL, anchored by ``outbound_order_id`` (migration 105).
"""

import hashlib
import io
import os
import uuid
from pathlib import Path

import psycopg2
import pytest
from PIL import Image

from db_test_context import get_raw_connection
from shipyard.helpers import BROKEN_PNG_BYTES, PNG_BYTES, ensure_outbound_schema
from tests.shipyard.test_outbound_returns import _create_role_user
from tests.shipyard.test_outbound_reversals import _load, _outbound_ticket

ensure_outbound_schema()

HANDOVERS_URL = "/api/shipyard/outbound/orders/{order_id}/handovers"
ORDERS_URL = "/api/shipyard/outbound/orders/{order_id}"
PHOTO_URL = "/api/shipyard/outbound/photos/{photo_id}"
HANDOVER_ACTION = "SHIPYARD_OUTBOUND_HANDOVER"

MIGRATION_PATH = (
    Path(__file__).resolve().parents[3]
    / "db"
    / "migrations"
    / "105_shipyard_outbound_handovers.sql"
)
SCHEMA_PATH = Path(__file__).resolve().parents[3] / "db" / "schema.sql"

HANDOVER_KEYS = {
    "handover_id",
    "received_by",
    "received_at",
    "note",
    "photo",
    "created_by",
    "created_at",
}


def _apply_migration():
    connection = psycopg2.connect(os.environ["DATABASE_URL"])
    connection.autocommit = True
    try:
        connection.cursor().execute(MIGRATION_PATH.read_text(encoding="utf-8"))
    finally:
        connection.close()


@pytest.fixture(autouse=True, scope="module")
def _current_handover_schema():
    """Assert migration 105 right before this module runs.

    The test database is shared and ``test_outbound_exception`` re-applies
    migration 101, which rebuilds ``shipyard_photo_kind`` *without* HANDOVER.
    Every module is imported at collection time, so an import-time assert alone
    would be undone by that test; a module-scoped fixture runs after it.
    """
    _apply_migration()
    yield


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
    rows = _sql(query, params)
    assert rows, query
    return rows[0]


def _scalar(query, params=None):
    return _one(query, params)[0]


def _handover(
    client,
    headers,
    outbound_order_id,
    *,
    received_by="王师傅",
    received_at=None,
    note=None,
    photo=PNG_BYTES,
    filename="handover.png",
    content_type="image/png",
):
    data = {"received_by": received_by}
    if received_at is not None:
        data["received_at"] = received_at
    if note is not None:
        data["note"] = note
    if photo is not None:
        data["file"] = (io.BytesIO(photo), filename, content_type)
    return client.post(
        HANDOVERS_URL.format(order_id=outbound_order_id),
        data=data,
        headers=headers,
        content_type="multipart/form-data",
    )


def _loaded_order(client, headers, monkeypatch):
    flow = _outbound_ticket(client, headers, monkeypatch)
    _load(client, headers, flow["order"]["outbound_order_id"])
    return flow


def _handover_rows(outbound_order_id):
    return _sql(
        """
        SELECT handover_id, received_by, received_at, note, photo_id,
               created_by, created_at
          FROM shipyard_outbound_handovers
         WHERE outbound_order_id = %s
         ORDER BY received_at DESC, created_at DESC, handover_id
        """,
        (outbound_order_id,),
    )


def _photo_rows(outbound_order_id):
    return _sql(
        """
        SELECT photo_id, ticket_id, outbound_order_id, photo_kind, file_name,
               content_type, file_size, file_sha256, file_bytes, uploaded_by
          FROM shipyard_photos
         WHERE outbound_order_id = %s
         ORDER BY created_at, photo_id
        """,
        (outbound_order_id,),
    )


def _audit_rows():
    return _sql(
        """
        SELECT action_type, entity_type, entity_id, user_id, warehouse_id,
               details
          FROM audit_log
         WHERE action_type = %s
         ORDER BY log_id
        """,
        (HANDOVER_ACTION,),
    )


def _snapshot(flow):
    """Everything a handover must leave untouched (D-36 reverse proof)."""
    order_id = flow["order"]["outbound_order_id"]
    ticket_id = flow["ticket"]["ticket_id"]
    return {
        "order": _sql(
            "SELECT * FROM shipyard_outbound_orders WHERE outbound_order_id = %s",
            (order_id,),
        ),
        "loading": _sql(
            "SELECT * FROM shipyard_outbound_loading_confirmations"
            " WHERE outbound_order_id = %s",
            (order_id,),
        ),
        "tasks": _sql(
            "SELECT * FROM shipyard_outbound_tasks"
            " WHERE outbound_order_id = %s ORDER BY task_id",
            (order_id,),
        ),
        "ticket": _sql(
            "SELECT * FROM shipyard_cargo_tickets WHERE ticket_id = %s",
            (ticket_id,),
        ),
        "pallets": _sql(
            "SELECT * FROM shipyard_pallet_units"
            " WHERE ticket_id = %s ORDER BY pallet_id",
            (ticket_id,),
        ),
        "ledger": _sql(
            "SELECT * FROM shipyard_stock_ledger"
            " WHERE ticket_id = %s ORDER BY ledger_id",
            (ticket_id,),
        ),
    }


# --- migration and schema -------------------------------------------------


def test_migration_105_is_idempotent_and_adds_the_handover_table():
    connection = psycopg2.connect(os.environ["DATABASE_URL"])
    connection.autocommit = True
    try:
        migration = MIGRATION_PATH.read_text(encoding="utf-8")
        cursor = connection.cursor()
        cursor.execute(migration)
        cursor.execute(migration)

        cursor.execute(
            """
            SELECT column_name, data_type, is_nullable,
                   character_maximum_length
              FROM information_schema.columns
             WHERE table_schema = 'public'
               AND table_name = 'shipyard_outbound_handovers'
            """
        )
        columns = {row[0]: row[1:] for row in cursor.fetchall()}
        assert set(columns) == {
            "handover_id",
            "warehouse_id",
            "outbound_order_id",
            "received_by",
            "received_at",
            "note",
            "photo_id",
            "created_by",
            "created_at",
        }
        assert columns["received_by"] == ("character varying", "NO", 100)
        assert columns["note"] == ("character varying", "YES", 500)
        assert columns["photo_id"] == ("uuid", "YES", None)
        assert columns["created_by"] == ("character varying", "NO", 100)
        assert columns["received_at"][:2] == ("timestamp with time zone", "NO")

        # D-36: a handover photo is order-level, so ticket_id is nullable now
        # and outbound_order_id carries the anchor.
        cursor.execute(
            """
            SELECT column_name, is_nullable
              FROM information_schema.columns
             WHERE table_schema = 'public'
               AND table_name = 'shipyard_photos'
               AND column_name IN ('ticket_id', 'outbound_order_id')
             ORDER BY column_name
            """
        )
        assert cursor.fetchall() == [
            ("outbound_order_id", "YES"),
            ("ticket_id", "YES"),
        ]

        cursor.execute(
            """
            SELECT pg_get_constraintdef(oid)
              FROM pg_constraint
             WHERE conrelid = 'shipyard_photos'::regclass
               AND conname = 'shipyard_photo_anchor'
            """
        )
        anchor = cursor.fetchone()[0]
        assert "ticket_id IS NOT NULL" in anchor
        assert "outbound_order_id IS NOT NULL" in anchor

        cursor.execute(
            """
            SELECT pg_get_constraintdef(oid)
              FROM pg_constraint
             WHERE conname = 'shipyard_photo_kind'
            """
        )
        assert "HANDOVER" in cursor.fetchone()[0]

        cursor.execute(
            """
            SELECT pg_get_constraintdef(oid)
              FROM pg_constraint
             WHERE conrelid = 'shipyard_outbound_handovers'::regclass
               AND contype = 'f'
            """
        )
        foreign_defs = [row[0] for row in cursor.fetchall()]
        assert len(foreign_defs) == 3
        assert sum("ON DELETE RESTRICT" in row for row in foreign_defs) == 2

        cursor.execute(
            """
            SELECT pg_get_constraintdef(oid)
              FROM pg_constraint
             WHERE conrelid = 'shipyard_outbound_handovers'::regclass
               AND contype = 'c'
            """
        )
        check_defs = " ".join(row[0] for row in cursor.fetchall())
        assert "btrim" in check_defs

        cursor.execute(
            """
            SELECT indexname
              FROM pg_indexes
             WHERE schemaname = 'public'
               AND tablename = 'shipyard_outbound_handovers'
            """
        )
        indexes = {row[0] for row in cursor.fetchall()}
        assert "ix_shipyard_outbound_handover_order" in indexes
        assert "ix_shipyard_outbound_handover_warehouse" in indexes

        cursor.execute(
            """
            SELECT tgname
              FROM pg_trigger
             WHERE tgrelid = 'shipyard_photos'::regclass
               AND NOT tgisinternal
            """
        )
        assert "shipyard_photos_outbound_anchor" in {
            row[0] for row in cursor.fetchall()
        }
        cursor.close()
    finally:
        connection.close()


def test_schema_sql_carries_the_handover_block():
    schema = SCHEMA_PATH.read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS shipyard_outbound_handovers" in schema
    assert "ALTER COLUMN ticket_id DROP NOT NULL" in schema
    assert "shipyard_photo_anchor" in schema
    assert "shipyard_photos_outbound_anchor" in schema
    assert "'HANDOVER'" in schema


# --- the happy paths ------------------------------------------------------


def test_handover_with_a_photo_stores_order_level_watermarked_evidence(
    client, auth_headers, monkeypatch
):
    flow = _loaded_order(client, auth_headers, monkeypatch)
    order_id = flow["order"]["outbound_order_id"]

    response = _handover(
        client,
        auth_headers,
        order_id,
        received_at="2026-12-14T15:00:00+08:00",
        note="轮胎已加固",
    )
    assert response.status_code == 201, response.get_json()
    body = response.get_json()
    assert set(body) == {"handover", "photo"}
    handover = body["handover"]
    assert set(handover) == HANDOVER_KEYS
    assert handover["received_by"] == "王师傅"
    assert handover["note"] == "轮胎已加固"
    assert handover["created_by"] == "admin"
    assert handover["received_at"].startswith("2026-12-14T07:00:00")
    assert handover["photo"]["photo_id"] == body["photo"]["photo_id"]

    photo_row = _one(
        """
        SELECT photo_id, ticket_id, outbound_order_id, photo_kind, file_size,
               file_sha256, file_bytes, uploaded_by
          FROM shipyard_photos
         WHERE photo_id = %s
        """,
        (body["photo"]["photo_id"],),
    )
    assert photo_row[1] is None, "a handover photo hangs off the order, not a ticket"
    assert str(photo_row[2]) == order_id
    assert photo_row[3] == "HANDOVER"
    # B62 / D-35: the stored bytes are the watermarked ones, and the hash covers
    # exactly what a later download returns.
    stored = bytes(photo_row[6])
    assert stored != PNG_BYTES
    assert photo_row[5] == hashlib.sha256(stored).hexdigest()
    assert photo_row[4] == len(stored)
    with Image.open(io.BytesIO(stored)) as image:
        image.load()

    download = client.get(
        PHOTO_URL.format(photo_id=body["photo"]["photo_id"]),
        headers=auth_headers,
    )
    assert download.status_code == 200, download.get_json()
    assert download.data == stored

    rows = _handover_rows(order_id)
    assert len(rows) == 1
    assert rows[0][1] == "王师傅"
    assert str(rows[0][4]) == body["photo"]["photo_id"]


def test_handover_without_a_photo_records_only_the_signature(
    client, auth_headers, monkeypatch
):
    flow = _loaded_order(client, auth_headers, monkeypatch)
    order_id = flow["order"]["outbound_order_id"]
    photos_before = _scalar("SELECT COUNT(*) FROM shipyard_photos")

    response = _handover(
        client,
        auth_headers,
        order_id,
        photo=None,
        note="纸质回单后补",
    )
    assert response.status_code == 201, response.get_json()
    body = response.get_json()
    assert body["photo"] is None
    assert body["handover"]["photo"] is None

    rows = _handover_rows(order_id)
    assert len(rows) == 1
    assert rows[0][4] is None
    assert _scalar("SELECT COUNT(*) FROM shipyard_photos") == photos_before


def test_a_second_handover_back_fills_and_the_newest_is_the_current_one(
    client, auth_headers, monkeypatch
):
    flow = _loaded_order(client, auth_headers, monkeypatch)
    order_id = flow["order"]["outbound_order_id"]

    first = _handover(
        client,
        auth_headers,
        order_id,
        received_by="李工",
        received_at="2026-12-01T09:00:00+08:00",
        photo=None,
    )
    assert first.status_code == 201, first.get_json()
    second = _handover(
        client,
        auth_headers,
        order_id,
        received_by="王师傅",
        received_at="2026-12-02T10:00:00+08:00",
        photo=None,
    )
    assert second.status_code == 201, second.get_json()

    detail = client.get(ORDERS_URL.format(order_id=order_id), headers=auth_headers)
    assert detail.status_code == 200, detail.get_json()
    handovers = detail.get_json()["handovers"]
    assert [row["received_by"] for row in handovers] == ["王师傅", "李工"]
    assert len(_handover_rows(order_id)) == 2


# --- refusals -------------------------------------------------------------


def test_handover_requires_a_loaded_order(client, auth_headers, monkeypatch):
    # Right after the outbound confirmation the order is OUTBOUND, not LOADED:
    # nothing has left the gate yet, so there is nothing to sign for.
    flow = _outbound_ticket(client, auth_headers, monkeypatch)
    order_id = flow["order"]["outbound_order_id"]

    response = _handover(client, auth_headers, order_id)
    assert response.status_code == 409, response.get_json()
    body = response.get_json()
    assert body["error"] == "outbound_order_state_conflict"
    assert body["message"] == "只有已完成装车的出库单可以签收"
    # `details` is flattened into the body by the shipyard error handler, the
    # same shape the D-27 return conflict already uses.
    assert body["status"] == "OUTBOUND"
    assert body["outbound_order_id"] == order_id
    assert body["outbound_order_no"] == flow["order"]["outbound_order_no"]

    assert _handover_rows(order_id) == []
    assert _photo_rows(order_id) == []


def test_handover_is_scoped_to_the_order_warehouse_and_role(
    client, auth_headers, monkeypatch
):
    flow = _loaded_order(client, auth_headers, monkeypatch)
    order_id = flow["order"]["outbound_order_id"]

    other_warehouse_user = _create_role_user(
        client,
        auth_headers,
        role="SHIPYARD_MANAGER",
        page_keys=["shipyard-outbound"],
        warehouse_ids=[2],
    )
    denied = _handover(client, other_warehouse_user, order_id)
    assert denied.status_code == 403, denied.get_json()
    assert denied.get_json()["error"] == "Access denied for this warehouse"

    receiver = _create_role_user(
        client,
        auth_headers,
        role="RECEIVER",
        page_keys=["shipyard-outbound"],
        warehouse_ids=[1],
    )
    forbidden = _handover(client, receiver, order_id)
    assert forbidden.status_code == 403, forbidden.get_json()
    assert forbidden.get_json()["error"] == "role_forbidden"

    unknown = _handover(client, auth_headers, uuid.uuid4())
    assert unknown.status_code == 404, unknown.get_json()
    assert unknown.get_json()["error"] == "outbound_order_not_found"

    assert _handover_rows(order_id) == []


def test_a_broken_image_is_rejected_and_writes_nothing(
    client, auth_headers, monkeypatch
):
    flow = _loaded_order(client, auth_headers, monkeypatch)
    order_id = flow["order"]["outbound_order_id"]

    response = _handover(client, auth_headers, order_id, photo=BROKEN_PNG_BYTES)
    assert response.status_code == 415, response.get_json()
    body = response.get_json()
    assert body["error"] == "unsupported_file_type"
    assert body["message"] == "照片无法解析，请重新拍摄或换一张"

    assert _handover_rows(order_id) == []
    assert _photo_rows(order_id) == []


@pytest.mark.parametrize(
    "field, value, code",
    [
        ("received_by", "", "received_by_required"),
        ("received_by", "   ", "received_by_required"),
        ("received_by", "x" * 101, "received_by_too_long"),
        ("note", "x" * 501, "note_too_long"),
        ("received_at", "昨天下午", "invalid_received_at"),
    ],
)
def test_handover_validates_its_form_fields(
    client, auth_headers, monkeypatch, field, value, code
):
    flow = _loaded_order(client, auth_headers, monkeypatch)
    order_id = flow["order"]["outbound_order_id"]

    kwargs = {"received_by": "王师傅", field: value}
    response = _handover(client, auth_headers, order_id, **kwargs)
    assert response.status_code == 400, response.get_json()
    assert response.get_json()["error"] == code
    assert _handover_rows(order_id) == []


def test_handover_requires_multipart(client, auth_headers, monkeypatch):
    flow = _loaded_order(client, auth_headers, monkeypatch)
    order_id = flow["order"]["outbound_order_id"]

    response = client.post(
        HANDOVERS_URL.format(order_id=order_id),
        json={"received_by": "王师傅"},
        headers=auth_headers,
    )
    assert response.status_code == 415, response.get_json()
    assert response.get_json()["error"] == "unsupported_media_type"


def test_a_photo_must_hang_off_a_ticket_or_an_order():
    # The anchor CHECK is the schema-level guard behind the whole feature: a
    # photo with neither anchor would be unreadable evidence.
    with pytest.raises(psycopg2.errors.CheckViolation) as excinfo:
        _execute(
            """
            INSERT INTO shipyard_photos
                (ticket_id, warehouse_id, outbound_order_id, photo_kind,
                 file_name, content_type, file_size, file_sha256, file_bytes,
                 uploaded_by)
            VALUES
                (NULL, 1, NULL, 'HANDOVER', 'floating.png', 'image/png',
                 1, repeat('a', 64), 'x'::bytea, 'tester')
            """
        )
    assert "shipyard_photo_anchor" in str(excinfo.value)


# --- detail payload and the untouched neighbours --------------------------


def test_the_order_detail_lists_handovers_and_keeps_its_keys(
    client, auth_headers, monkeypatch
):
    flow = _loaded_order(client, auth_headers, monkeypatch)
    order_id = flow["order"]["outbound_order_id"]

    before = client.get(ORDERS_URL.format(order_id=order_id), headers=auth_headers)
    assert before.status_code == 200, before.get_json()
    before_body = before.get_json()
    assert set(before_body) == {
        "order",
        "lines",
        "tasks",
        "returns",
        "handovers",
        "summary",
    }
    assert before_body["handovers"] == []
    # The 13 order keys the detail page already relies on are all still there.
    assert len(before_body["order"]) == 13

    assert _handover(client, auth_headers, order_id).status_code == 201

    after = client.get(ORDERS_URL.format(order_id=order_id), headers=auth_headers)
    assert after.status_code == 200, after.get_json()
    after_body = after.get_json()
    assert set(after_body) == set(before_body)
    assert set(after_body["order"]) == set(before_body["order"])
    assert set(after_body["lines"][0]) == set(before_body["lines"][0])
    assert set(after_body["tasks"][0]) == set(before_body["tasks"][0])
    assert after_body["summary"] == before_body["summary"]
    assert after_body["returns"] == before_body["returns"]

    handover = after_body["handovers"][0]
    assert set(handover) == HANDOVER_KEYS
    assert handover["received_by"] == "王师傅"
    assert set(handover["photo"]) == {
        "photo_id",
        "photo_kind",
        "tag_suffix",
        "file_name",
        "content_type",
        "file_size",
        "file_sha256",
        "sha256",
        "purged_at",
        "voided_at",
        "void_reason",
        "uploaded_by",
        "created_at",
    }
    assert handover["photo"]["photo_kind"] == "HANDOVER"


def test_handover_does_not_touch_the_order_loading_tasks_ticket_or_pallets(
    client, auth_headers, monkeypatch
):
    flow = _loaded_order(client, auth_headers, monkeypatch)
    order_id = flow["order"]["outbound_order_id"]

    before = _snapshot(flow)
    assert _handover(client, auth_headers, order_id).status_code == 201
    after = _snapshot(flow)

    assert after["order"] == before["order"]
    assert after["order"][0][
        _column_index("shipyard_outbound_orders", "status")
    ] == "LOADED"
    assert after["loading"] == before["loading"]
    assert after["tasks"] == before["tasks"]
    assert after["ticket"] == before["ticket"]
    assert after["pallets"] == before["pallets"]
    assert after["ledger"] == before["ledger"]


def test_handover_writes_one_audit_row(client, auth_headers, monkeypatch):
    flow = _loaded_order(client, auth_headers, monkeypatch)
    order_id = flow["order"]["outbound_order_id"]

    assert _handover(client, auth_headers, order_id).status_code == 201
    audit_before = len(_audit_rows())
    assert _handover(
        client, auth_headers, order_id, photo=None, received_by="李工"
    ).status_code == 201

    rows = _audit_rows()
    assert len(rows) == audit_before + 1
    assert rows[-1][0] == HANDOVER_ACTION
    assert rows[-1][1] == "shipyard_outbound_order"
    assert rows[-1][3] == "admin"
    details = rows[-1][5]
    assert details["outbound_order_id"] == order_id
    assert details["received_by"] == "李工"
    assert details["has_photo"] is False
    assert details["photo_id"] is None


def _column_index(table, column):
    columns = _sql(
        """
        SELECT column_name
          FROM information_schema.columns
         WHERE table_schema = 'public'
           AND table_name = %s
         ORDER BY ordinal_position
        """,
        (table,),
    )
    return [row[0] for row in columns].index(column)
