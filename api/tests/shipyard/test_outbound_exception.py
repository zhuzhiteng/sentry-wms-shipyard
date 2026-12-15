"""Exception outbound for labelled-damaged pallets (异常出库, B49 / D-31).

A pallet whose label is missing/damaged cannot be OCR-scanned. A manager may
still release it, but only with three photos (physical PALLET, AREA, EXCEPTION
note) and a reason. Normal and exception pallets together must cover the whole
ticket and stock still leaves once for the whole ticket.
"""

import os
import uuid
from io import BytesIO
from pathlib import Path

import psycopg2
import pytest

from db_test_context import get_raw_connection
from shipyard.helpers import (
    PNG_BYTES,
    confirm_manifest,
    create_binding,
    create_zone_mapping,
    outbound_manifest_bytes,
    single_line_manifest_bytes,
    upload_manifest,
    upload_outbound_manifest,
)

from services.shipyard import outbound_turnover_service, receipt_service
from services.shipyard.label_ocr import LabelOcrResult

MATERIAL = "MAT-EXC"
ITEM_NAME = "船用支架"
ITEM_SPEC = "S-EXC"
EXCEPTION_ACTION = "SHIPYARD_OUTBOUND_EXCEPTION"

MIGRATION_PATH = (
    Path(__file__).resolve().parents[3]
    / "db"
    / "migrations"
    / "101_shipyard_outbound_exceptions.sql"
)
SCHEMA_PATH = Path(__file__).resolve().parents[3] / "db" / "schema.sql"


def _sql(query, params=None):
    conn = get_raw_connection()
    cursor = conn.cursor()
    cursor.execute(query, params)
    rows = cursor.fetchall()
    cursor.close()
    return rows


def _one(query, params=None):
    rows = _sql(query, params)
    assert rows, query
    return rows[0]


def _count(table):
    return _one(f"SELECT COUNT(*) FROM {table}")[0]  # noqa: S608


def _ocr_result(fields):
    return LabelOcrResult(
        provider="baidu",
        raw_text="",
        raw_lines=[],
        fields=fields,
        confidence=0.98,
    )


def _upload_label(client, headers, path):
    return client.post(
        path,
        data={"file": (BytesIO(PNG_BYTES), "pallet-label.png")},
        content_type="multipart/form-data",
        headers=headers,
    )


def _prepare_task(client, headers, monkeypatch, *, suffixes=("1-1", "1-2")):
    """Receive `suffixes` pallets and confirm an outbound task for them."""
    ship_no = f"H{uuid.uuid4().hex[:8].upper()}"
    create_binding(client, headers, ship_no, drawing="D-001")
    create_zone_mapping(client, headers, ship_no)
    preview = upload_manifest(
        client,
        headers,
        single_line_manifest_bytes(
            ship_no,
            quantity=4,
            drawing="D-001",
            material_code=MATERIAL,
            item_name=ITEM_NAME,
            item_spec=ITEM_SPEC,
        ),
        manifest_no=f"IN-EXC-{uuid.uuid4().hex[:10]}",
    )
    assert preview.status_code == 201, preview.get_json()
    ticket = confirm_manifest(
        client,
        headers,
        preview.get_json()["manifest"]["manifest_id"],
    )["tickets"][0]
    connection = get_raw_connection()
    cursor = connection.cursor()
    cursor.execute(
        """
        UPDATE shipyard_cargo_tickets
           SET expected_pallet_count = %s
         WHERE ticket_id = %s
        """,
        (len(suffixes), ticket["ticket_id"]),
    )
    cursor.close()

    inbound_results = [
        _ocr_result(
            {
                "ship_no": ship_no,
                "engineering_no": ship_no,
                "production_drawing_no": "D-001",
                "material_code": MATERIAL,
                "item_name": ITEM_NAME,
                "item_spec": ITEM_SPEC,
                "batch_no": f"{ship_no}-BATCH-1",
                "tag_suffix": suffix,
                "label_quantity": "4",
            }
        )
        for suffix in suffixes
    ]
    monkeypatch.setattr(
        receipt_service,
        "recognize_label_image",
        lambda _content: inbound_results.pop(0),
    )
    pallets = []
    inbound_photo_ids = []
    for suffix in suffixes:
        response = _upload_label(
            client,
            headers,
            f"/api/shipyard/inbound/tickets/{ticket['ticket_id']}/label-recognition",
        )
        assert response.status_code == 201, response.get_json()
        data = response.get_json()
        inbound_photo_ids.append(data["photo"]["photo_id"])
        pallets.append(
            {
                "tag_suffix": suffix,
                "label_recognition_id": data["recognition"]["recognition_id"],
                "photo_id": data["photo"]["photo_id"],
            }
        )
    receipt = client.post(
        f"/api/shipyard/inbound/tickets/{ticket['ticket_id']}/receipts",
        json={
            "idempotency_key": f"receipt-exc-{uuid.uuid4()}",
            "client_device_id": "WX-EXC",
            "received_quantity": 4,
            "pallets": pallets,
        },
        headers=headers,
    )
    assert receipt.status_code == 200, receipt.get_json()

    outbound_preview = upload_outbound_manifest(
        client,
        headers,
        outbound_manifest_bytes(
            ship_no=ship_no,
            material_code=MATERIAL,
            item_name=ITEM_NAME,
            item_spec=ITEM_SPEC,
            demand_quantity=4,
        ),
        file_name="exc-outbound.xlsx",
    )
    assert outbound_preview.status_code == 201, outbound_preview.get_json()
    manifest_id = outbound_preview.get_json()["manifest"]["manifest_id"]
    order = client.post(
        f"/api/shipyard/outbound/formal-manifests/{manifest_id}/confirm",
        json={},
        headers=headers,
    )
    assert order.status_code == 200, order.get_json()
    return {
        "ship_no": ship_no,
        "ticket": ticket,
        "order": order.get_json()["order"],
        "task": order.get_json()["tasks"][0],
        "inbound_photo_ids": inbound_photo_ids,
    }


def _normal_evidence(client, headers, monkeypatch, task_id, ship_no, suffixes):
    results = [
        _ocr_result(
            {
                "material_code": MATERIAL,
                "item_name": ITEM_NAME,
                "item_spec": ITEM_SPEC,
                "batch_no": f"{ship_no}-BATCH-1",
                "tag_suffix": suffix,
                "label_quantity": "4",
            }
        )
        for suffix in suffixes
    ]
    monkeypatch.setattr(
        outbound_turnover_service,
        "recognize_label_image",
        lambda _content: results.pop(0),
    )
    evidence = []
    for suffix in suffixes:
        response = _upload_label(
            client,
            headers,
            f"/api/shipyard/outbound/tasks/{task_id}/label-recognition",
        )
        assert response.status_code == 201, response.get_json()
        data = response.get_json()
        evidence.append(
            {
                "tag_suffix": suffix,
                "label_recognition_id": data["recognition"]["recognition_id"],
                "photo_id": data["photo"]["photo_id"],
            }
        )
    return evidence


def _exception_photos(client, headers, task_id, tag_suffix=None):
    ids = {}
    for kind in ("PALLET", "AREA", "EXCEPTION"):
        data = {
            "photo_kind": kind,
            "file": (BytesIO(PNG_BYTES), f"{kind.lower()}.png"),
        }
        if tag_suffix:
            data["tag_suffix"] = tag_suffix
        response = client.post(
            f"/api/shipyard/outbound/tasks/{task_id}/exception-photos",
            data=data,
            content_type="multipart/form-data",
            headers=headers,
        )
        assert response.status_code == 201, response.get_json()
        photo = response.get_json()["photo"]
        assert photo["photo_kind"] == kind
        ids[kind.lower()] = photo["photo_id"]
    return ids


def _exception(tag_suffix, photo_ids, reason="吊牌破损无法扫码"):
    return {
        "tag_suffix": tag_suffix,
        "reason": reason,
        "physical_photo_id": photo_ids["pallet"],
        "area_photo_id": photo_ids["area"],
        "note_photo_id": photo_ids["exception"],
    }


def _confirm(client, headers, task_id, *, pallets, exceptions, key=None):
    return client.post(
        f"/api/shipyard/outbound/tasks/{task_id}/confirm",
        json={
            "idempotency_key": key or f"outbound-exc-{uuid.uuid4()}",
            "client_device_id": "WX-EXC",
            "pallets": pallets,
            "exceptions": exceptions,
        },
        headers=headers,
    )


def test_migration_101_is_idempotent_and_adds_the_exception_table():
    connection = psycopg2.connect(os.environ["DATABASE_URL"])
    connection.autocommit = True
    try:
        migration = MIGRATION_PATH.read_text(encoding="utf-8")
        connection.cursor().execute(migration)
        connection.cursor().execute(migration)

        cursor = connection.cursor()
        cursor.execute(
            """
            SELECT column_name, data_type, is_nullable,
                   character_maximum_length
              FROM information_schema.columns
             WHERE table_schema = 'public'
               AND table_name = 'shipyard_outbound_exception_pallets'
            """
        )
        columns = {row[0]: row[1:] for row in cursor.fetchall()}
        assert set(columns) == {
            "exception_id",
            "confirmation_id",
            "warehouse_id",
            "ticket_id",
            "pallet_id",
            "tag_suffix",
            "reason",
            "physical_photo_id",
            "area_photo_id",
            "note_photo_id",
            "created_by",
            "created_at",
        }
        for photo_column in (
            "physical_photo_id",
            "area_photo_id",
            "note_photo_id",
        ):
            assert columns[photo_column][:2] == ("uuid", "NO")
        assert columns["reason"] == ("character varying", "NO", 500)
        assert columns["tag_suffix"] == ("character varying", "NO", 32)

        cursor.execute(
            """
            SELECT pg_get_constraintdef(oid)
              FROM pg_constraint
             WHERE conrelid =
                   'shipyard_outbound_exception_pallets'::regclass
               AND contype = 'u'
            """
        )
        unique_defs = [row[0] for row in cursor.fetchall()]
        assert any(
            "(confirmation_id, pallet_id)" in definition
            for definition in unique_defs
        )

        cursor.execute(
            """
            SELECT pg_get_constraintdef(oid)
              FROM pg_constraint
             WHERE conrelid =
                   'shipyard_outbound_exception_pallets'::regclass
               AND contype = 'c'
            """
        )
        check_defs = " ".join(row[0] for row in cursor.fetchall())
        assert "btrim" in check_defs
        assert "physical_photo_id" in check_defs

        cursor.execute(
            """
            SELECT pg_get_constraintdef(oid)
              FROM pg_constraint
             WHERE conrelid =
                   'shipyard_outbound_exception_pallets'::regclass
               AND contype = 'f'
            """
        )
        foreign_defs = [row[0] for row in cursor.fetchall()]
        assert len(foreign_defs) == 7
        assert sum("ON DELETE CASCADE" in row for row in foreign_defs) == 1

        cursor.execute(
            """
            SELECT indexname
              FROM pg_indexes
             WHERE schemaname = 'public'
               AND tablename = 'shipyard_outbound_exception_pallets'
            """
        )
        indexes = {row[0] for row in cursor.fetchall()}
        assert "ix_shipyard_outbound_exception_warehouse" in indexes
        assert "ix_shipyard_outbound_exception_ticket" in indexes

        cursor.execute(
            """
            SELECT pg_get_constraintdef(oid)
              FROM pg_constraint
             WHERE conname = 'shipyard_photo_kind'
            """
        )
        photo_kind = cursor.fetchone()[0]
        cursor.close()
        assert "EXCEPTION" in photo_kind
        assert "PALLET" in photo_kind
    finally:
        connection.close()


def test_schema_sql_carries_the_new_table_and_photo_kind():
    schema = SCHEMA_PATH.read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS shipyard_outbound_exception_pallets (" in schema
    assert "physical_photo_id UUID NOT NULL" in schema
    assert "ix_shipyard_outbound_exception_warehouse" in schema
    assert "'PALLET', 'GROUP', 'AREA', 'DIFFERENCE', 'LOADING', 'EXCEPTION'" in schema


def test_mixed_normal_and_exception_pallets_zero_the_ticket(
    client, auth_headers, monkeypatch
):
    prepared = _prepare_task(client, auth_headers, monkeypatch)
    task = prepared["task"]
    normal = _normal_evidence(
        client,
        auth_headers,
        monkeypatch,
        task["task_id"],
        prepared["ship_no"],
        ("1-1",),
    )
    photos = _exception_photos(
        client, auth_headers, task["task_id"], tag_suffix="1-2"
    )

    confirmed = _confirm(
        client,
        auth_headers,
        task["task_id"],
        pallets=normal,
        exceptions=[_exception("1-2", photos, reason="  吊牌破损无法扫码  ")],
    )

    assert confirmed.status_code == 200, confirmed.get_json()
    data = confirmed.get_json()
    assert data["confirmation"]["balance_after"] == "0.000"
    assert data["exception_count"] == 1
    assert data["exceptions"] == [
        {
            "tag_suffix": "1-2",
            "reason": "吊牌破损无法扫码",
            "photo_ids": {
                "physical": photos["pallet"],
                "area": photos["area"],
                "note": photos["exception"],
            },
            "created_by": "admin",
            "created_at": data["exceptions"][0]["created_at"],
        }
    ]
    evidence = {item["tag_suffix"]: item["evidence"] for item in data["pallets"]}
    assert evidence == {"1-1": "LABEL", "1-2": "EXCEPTION"}
    assert {item["tag_suffix"] for item in data["pallets"]} == {"1-1", "1-2"}
    exception_pallet = next(
        item for item in data["pallets"] if item["tag_suffix"] == "1-2"
    )
    assert exception_pallet["label_recognition"] is None
    assert exception_pallet["photo"]["photo_id"] == photos["pallet"]

    row = _one(
        """
        SELECT confirmation_id, ticket_id, pallet_id, reason,
               physical_photo_id, area_photo_id, note_photo_id,
               created_by
          FROM shipyard_outbound_exception_pallets
         WHERE confirmation_id = %s::uuid
        """,
        (data["confirmation"]["confirmation_id"],),
    )
    assert row[1] == uuid.UUID(prepared["ticket"]["ticket_id"])
    assert row[3] == "吊牌破损无法扫码"
    assert [str(value) for value in row[4:7]] == [
        photos["pallet"],
        photos["area"],
        photos["exception"],
    ]
    assert row[7] == "admin"

    ticket = _one(
        """
        SELECT on_hand_quantity, status
          FROM shipyard_cargo_tickets
         WHERE ticket_id = %s::uuid
        """,
        (prepared["ticket"]["ticket_id"],),
    )
    assert ticket[0] == 0
    assert ticket[1] == "OUTBOUND"
    assert _count("shipyard_outbound_confirmation_pallets") == 2
    assert _count("shipyard_stock_ledger") == 2  # receipt + outbound

    audit = _one(
        """
        SELECT details
          FROM audit_log
         WHERE action_type = %s
        """,
        (EXCEPTION_ACTION,),
    )[0]
    assert audit["tag_suffix"] == "1-2"
    assert audit["reason"] == "吊牌破损无法扫码"
    assert audit["ticket_no"] == prepared["task"]["ticket_no"]
    assert audit["photo_ids"] == {
        "physical": photos["pallet"],
        "area": photos["area"],
        "note": photos["exception"],
    }

    # All three photos belong to the confirmation now.
    bound = _one(
        """
        SELECT COUNT(*)
          FROM shipyard_photos
         WHERE outbound_confirmation_id = %s::uuid
           AND photo_id = ANY(%s::uuid[])
        """,
        (
            data["confirmation"]["confirmation_id"],
            [photos["pallet"], photos["area"], photos["exception"]],
        ),
    )[0]
    assert bound == 3


def test_all_pallets_can_be_released_as_exceptions(client, auth_headers, monkeypatch):
    prepared = _prepare_task(client, auth_headers, monkeypatch)
    task = prepared["task"]
    photos_11 = _exception_photos(client, auth_headers, task["task_id"], "1-1")
    photos_12 = _exception_photos(client, auth_headers, task["task_id"], "1-2")

    confirmed = _confirm(
        client,
        auth_headers,
        task["task_id"],
        pallets=[],
        exceptions=[
            _exception("1-1", photos_11),
            _exception("1-2", photos_12),
        ],
    )

    assert confirmed.status_code == 200, confirmed.get_json()
    data = confirmed.get_json()
    assert data["exception_count"] == 2
    assert {item["evidence"] for item in data["pallets"]} == {"EXCEPTION"}
    assert all(
        item["label_recognition"] is None for item in data["pallets"]
    )
    assert _count("shipyard_outbound_exception_pallets") == 2
    assert _count("shipyard_outbound_confirmation_pallets") == 2
    ticket = _one(
        """
        SELECT on_hand_quantity, status
          FROM shipyard_cargo_tickets
         WHERE ticket_id = %s::uuid
        """,
        (prepared["ticket"]["ticket_id"],),
    )
    assert ticket == (0, "OUTBOUND")


def test_pure_normal_confirmation_keeps_the_b48_payload(
    client, auth_headers, monkeypatch
):
    prepared = _prepare_task(client, auth_headers, monkeypatch)
    task = prepared["task"]
    normal = _normal_evidence(
        client,
        auth_headers,
        monkeypatch,
        task["task_id"],
        prepared["ship_no"],
        ("1-1", "1-2"),
    )

    confirmed = _confirm(
        client, auth_headers, task["task_id"], pallets=normal, exceptions=[]
    )

    assert confirmed.status_code == 200, confirmed.get_json()
    data = confirmed.get_json()
    assert {"confirmation", "pallets", "task", "order", "summary"} <= set(data)
    assert set(data["confirmation"]) == {
        "confirmation_id",
        "task_id",
        "outbound_order_id",
        "ticket_id",
        "idempotency_key",
        "quantity",
        "previous_on_hand",
        "balance_after",
        "bin_id",
        "location_path_snapshot",
        "client_device_id",
        "outbound_by",
        "outbound_at",
    }
    assert data["exception_count"] == 0
    assert data["exceptions"] == []
    assert {item["evidence"] for item in data["pallets"]} == {"LABEL"}
    assert all(item["label_recognition"] for item in data["pallets"])
    assert _count("shipyard_outbound_exception_pallets") == 0


# --- rejections -----------------------------------------------------------


def test_missing_exception_photo_is_rejected(client, auth_headers, monkeypatch):
    prepared = _prepare_task(client, auth_headers, monkeypatch)
    task = prepared["task"]
    photos_11 = _exception_photos(client, auth_headers, task["task_id"], "1-1")
    photos_12 = _exception_photos(client, auth_headers, task["task_id"], "1-2")
    broken = _exception("1-2", photos_12)
    broken["physical_photo_id"] = str(uuid.uuid4())

    response = _confirm(
        client,
        auth_headers,
        task["task_id"],
        pallets=[],
        exceptions=[_exception("1-1", photos_11), broken],
    )

    assert response.status_code == 400, response.get_json()
    body = response.get_json()
    assert body["error"] == "exception_evidence_invalid"
    assert body["message"] == "异常照片不存在"
    assert _count("shipyard_outbound_confirmations") == 0
    assert _count("shipyard_outbound_exception_pallets") == 0


def test_photo_kind_must_match_its_role(client, auth_headers, monkeypatch):
    prepared = _prepare_task(client, auth_headers, monkeypatch)
    task = prepared["task"]
    photos_11 = _exception_photos(client, auth_headers, task["task_id"], "1-1")
    photos_12 = _exception_photos(client, auth_headers, task["task_id"], "1-2")
    swapped = _exception("1-2", photos_12)
    swapped["physical_photo_id"] = photos_12["area"]

    response = _confirm(
        client,
        auth_headers,
        task["task_id"],
        pallets=[],
        exceptions=[_exception("1-1", photos_11), swapped],
    )

    assert response.status_code == 400, response.get_json()
    body = response.get_json()
    assert body["error"] == "exception_evidence_invalid"
    assert body["message"] == "照片类型必须为 PALLET"
    assert body["expected_kind"] == "PALLET"


def test_photo_must_belong_to_the_outbound_task(
    client, auth_headers, monkeypatch
):
    prepared = _prepare_task(client, auth_headers, monkeypatch)
    task = prepared["task"]
    photos_11 = _exception_photos(client, auth_headers, task["task_id"], "1-1")
    photos_12 = _exception_photos(client, auth_headers, task["task_id"], "1-2")
    foreign = _exception("1-2", photos_12)
    # An inbound label photo exists for the same ticket but not for this task.
    foreign["physical_photo_id"] = prepared["inbound_photo_ids"][0]

    response = _confirm(
        client,
        auth_headers,
        task["task_id"],
        pallets=[],
        exceptions=[_exception("1-1", photos_11), foreign],
    )

    assert response.status_code == 400, response.get_json()
    assert response.get_json()["message"] == "照片不属于当前出库任务"


def test_one_photo_cannot_evidence_two_pallets(client, auth_headers, monkeypatch):
    prepared = _prepare_task(client, auth_headers, monkeypatch)
    task = prepared["task"]
    shared = _exception_photos(client, auth_headers, task["task_id"])

    response = _confirm(
        client,
        auth_headers,
        task["task_id"],
        pallets=[],
        exceptions=[
            _exception("1-1", shared),
            _exception("1-2", shared),
        ],
    )

    assert response.status_code == 400, response.get_json()
    assert response.get_json()["message"] == "同一张照片不能用于多个托盘"
    assert _count("shipyard_outbound_exception_pallets") == 0


def test_pallet_outside_the_ticket_is_reported_as_missing(
    client, auth_headers, monkeypatch
):
    prepared = _prepare_task(client, auth_headers, monkeypatch)
    task = prepared["task"]
    photos_11 = _exception_photos(client, auth_headers, task["task_id"], "1-1")
    photos_99 = _exception_photos(client, auth_headers, task["task_id"])

    response = _confirm(
        client,
        auth_headers,
        task["task_id"],
        pallets=[],
        exceptions=[
            _exception("1-1", photos_11),
            _exception("9-9", photos_99),
        ],
    )

    assert response.status_code == 422, response.get_json()
    body = response.get_json()
    assert body["error"] == "outbound_validation_failed"
    assert body["missing_tag_suffixes"] == ["1-2"]
    assert body["unexpected_tag_suffixes"] == ["9-9"]


def test_a_pallet_cannot_be_both_normal_and_exception(
    client, auth_headers, monkeypatch
):
    prepared = _prepare_task(client, auth_headers, monkeypatch)
    task = prepared["task"]
    normal_11 = _normal_evidence(
        client,
        auth_headers,
        monkeypatch,
        task["task_id"],
        prepared["ship_no"],
        ("1-1",),
    )
    photos_11 = _exception_photos(client, auth_headers, task["task_id"], "1-1")

    response = _confirm(
        client,
        auth_headers,
        task["task_id"],
        pallets=normal_11,
        exceptions=[_exception("1-1", photos_11)],
    )

    assert response.status_code == 422, response.get_json()
    body = response.get_json()
    assert body["message"] == "同一托盘不能同时按正常和异常提交"
    assert body["tag_suffixes"] == ["1-1"]
    assert _count("shipyard_outbound_confirmations") == 0


def test_empty_submission_is_rejected(client, auth_headers, monkeypatch):
    prepared = _prepare_task(client, auth_headers, monkeypatch)
    task = prepared["task"]

    response = _confirm(
        client, auth_headers, task["task_id"], pallets=[], exceptions=[]
    )

    assert response.status_code == 400, response.get_json()
    assert response.get_json()["error"] == "outbound_evidence_required"


def test_outbound_role_cannot_release_exceptions(client, auth_headers):
    admin_headers = client.post(
        "/api/auth/login", json={"username": "admin", "password": "admin"}
    )
    admin_headers = {
        "Authorization": f"Bearer {admin_headers.get_json()['token']}",
    }
    username = f"exc-out-{uuid.uuid4().hex[:8]}"
    created = client.post(
        "/api/admin/users",
        json={
            "username": username,
            "password": "RoleDemo2026!",
            "full_name": "exception outbound demo",
            "role": "OUTBOUND",
            "warehouse_ids": [1],
        },
        headers=admin_headers,
    )
    assert created.status_code == 201, created.get_json()
    permissions = client.put(
        f"/api/admin/users/{created.get_json()['user_id']}/permissions",
        json={"page_keys": ["dashboard", "shipyard-outbound"]},
        headers=admin_headers,
    )
    assert permissions.status_code == 200, permissions.get_json()
    login = client.post(
        "/api/auth/login",
        json={"username": username, "password": "RoleDemo2026!"},
    )
    outbound_headers = {
        "Authorization": f"Bearer {login.get_json()['token']}",
    }

    response = _confirm(
        client,
        outbound_headers,
        str(uuid.uuid4()),
        pallets=[],
        exceptions=[
            {
                "tag_suffix": "1-1",
                "reason": "吊牌破损",
                "physical_photo_id": str(uuid.uuid4()),
                "area_photo_id": str(uuid.uuid4()),
                "note_photo_id": str(uuid.uuid4()),
            }
        ],
    )

    assert response.status_code == 403, response.get_json()
    body = response.get_json()
    assert body["error"] == "exception_role_forbidden"
    assert body["required_roles"] == ["SHIPYARD_MANAGER", "ADMIN"]
    assert body["role"] == "OUTBOUND"


# --- idempotency, endpoint contract and the counter-proof -----------------


def test_replay_does_not_duplicate_exception_rows(
    client, auth_headers, monkeypatch
):
    prepared = _prepare_task(client, auth_headers, monkeypatch)
    task = prepared["task"]
    normal = _normal_evidence(
        client,
        auth_headers,
        monkeypatch,
        task["task_id"],
        prepared["ship_no"],
        ("1-1",),
    )
    photos = _exception_photos(client, auth_headers, task["task_id"], "1-2")
    key = f"outbound-exc-{uuid.uuid4()}"

    first = _confirm(
        client,
        auth_headers,
        task["task_id"],
        pallets=normal,
        exceptions=[_exception("1-2", photos)],
        key=key,
    )
    assert first.status_code == 200, first.get_json()
    replay = _confirm(
        client,
        auth_headers,
        task["task_id"],
        pallets=normal,
        exceptions=[_exception("1-2", photos)],
        key=key,
    )

    assert replay.status_code == 200, replay.get_json()
    first_data = first.get_json()
    replay_data = replay.get_json()
    assert (
        replay_data["confirmation"]["confirmation_id"]
        == first_data["confirmation"]["confirmation_id"]
    )
    assert replay_data["exception_count"] == 1
    assert replay_data["exceptions"] == first_data["exceptions"]
    assert _count("shipyard_outbound_confirmation_pallets") == 2
    assert _count("shipyard_outbound_exception_pallets") == 1


def test_exception_photo_endpoint_contract(client, auth_headers, monkeypatch):
    prepared = _prepare_task(client, auth_headers, monkeypatch)
    task = prepared["task"]

    for kind in ("PALLET", "AREA", "EXCEPTION"):
        response = client.post(
            f"/api/shipyard/outbound/tasks/{task['task_id']}/exception-photos",
            data={
                "photo_kind": kind,
                "tag_suffix": "1-1",
                "file": (BytesIO(PNG_BYTES), "evidence.png"),
            },
            content_type="multipart/form-data",
            headers=auth_headers,
        )
        assert response.status_code == 201, response.get_json()
        body = response.get_json()
        assert set(body["photo"]) == {"photo_id", "photo_kind", "tag_suffix"}
        assert body["photo"]["photo_kind"] == kind
        assert body["photo"]["tag_suffix"] == "1-1"

    bad_kind = client.post(
        f"/api/shipyard/outbound/tasks/{task['task_id']}/exception-photos",
        data={
            "photo_kind": "DIFFERENCE",
            "file": (BytesIO(PNG_BYTES), "evidence.png"),
        },
        content_type="multipart/form-data",
        headers=auth_headers,
    )
    assert bad_kind.status_code == 400, bad_kind.get_json()
    assert bad_kind.get_json()["error"] == "invalid_photo_kind"
    assert bad_kind.get_json()["allowed_photo_kinds"] == [
        "PALLET",
        "AREA",
        "EXCEPTION",
    ]

    no_file = client.post(
        f"/api/shipyard/outbound/tasks/{task['task_id']}/exception-photos",
        data={"photo_kind": "PALLET"},
        content_type="multipart/form-data",
        headers=auth_headers,
    )
    assert no_file.status_code == 400
    assert no_file.get_json()["error"] == "file_required"

    not_multipart = client.post(
        f"/api/shipyard/outbound/tasks/{task['task_id']}/exception-photos",
        json={"photo_kind": "PALLET"},
        headers=auth_headers,
    )
    assert not_multipart.status_code == 415
    assert not_multipart.get_json()["error"] == "unsupported_media_type"


def test_no_exception_means_no_exception_rows(client, auth_headers, monkeypatch):
    prepared = _prepare_task(client, auth_headers, monkeypatch)
    task = prepared["task"]
    normal = _normal_evidence(
        client,
        auth_headers,
        monkeypatch,
        task["task_id"],
        prepared["ship_no"],
        ("1-1", "1-2"),
    )

    confirmed = _confirm(
        client, auth_headers, task["task_id"], pallets=normal, exceptions=[]
    )

    assert confirmed.status_code == 200, confirmed.get_json()
    assert _count("shipyard_outbound_exception_pallets") == 0
    assert (
        _one(
            """
            SELECT COUNT(*)
              FROM shipyard_photos
             WHERE ticket_id = %s::uuid
               AND photo_kind = 'EXCEPTION'
            """,
            (prepared["ticket"]["ticket_id"],),
        )[0]
        == 0
    )
    assert _one(
        """
        SELECT COUNT(*)
          FROM shipyard_outbound_confirmation_pallets
         WHERE label_recognition_id IS NULL
        """
    )[0] == 0
