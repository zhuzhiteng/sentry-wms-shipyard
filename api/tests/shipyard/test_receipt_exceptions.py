"""Receipt exceptions (收货差异单): auto build, totals, close, backfill (B30).

A manifest is the unit of one exception (D-19). The acceptance sheet fills the
MATERIAL rows and the ticket receipt fills the TICKET rows; both are upserted by
their row key, so re-photographing a sheet or receiving a ticket twice must not
duplicate anything. The sheet fixtures mirror the B16 tests: OCR is patched and
the manifest lines are written directly so the material code of the plan matches
the one on the sheet.
"""

import uuid
from io import BytesIO

from db_test_context import get_raw_connection
from services.shipyard import acceptance_sheet_service, receipt_service
from services.shipyard.label_ocr import LabelOcrResult, TextOcrResult
from shipyard.helpers import (
    PNG_BYTES,
    confirm_manifest,
    create_binding,
    create_zone_mapping,
    first_bin,
    manifest_bytes,
    upload_manifest,
)

EXCEPTIONS_URL = "/api/shipyard/inbound/receipt-exceptions"
DETAIL_URL = "/api/shipyard/inbound/receipt-exceptions/{exception_id}"
CLOSE_URL = "/api/shipyard/inbound/receipt-exceptions/{exception_id}/close"
BACKFILL_URL = "/api/shipyard/inbound/receipt-exceptions/backfill"
SHEETS_URL = "/api/shipyard/inbound/acceptance-sheets"

MATERIAL_CODE = "MAT-B30"
ITEM_SPEC = "S-B30"
DELIVERY_NOTE = "DN-B30"


def _sql(query, params=None):
    conn = get_raw_connection()
    cursor = conn.cursor()
    cursor.execute(query, params)
    rows = cursor.fetchall() if cursor.description is not None else None
    cursor.close()
    return rows


def _execute(query, params=None):
    conn = get_raw_connection()
    cursor = conn.cursor()
    cursor.execute(query, params)
    cursor.close()


def _count(table):
    return int(_sql(f"SELECT COUNT(*) FROM {table}")[0][0])  # nosec B608


def _sheet_lines(
    delivery_note_no,
    *,
    material_code=MATERIAL_CODE,
    spec=ITEM_SPEC,
    supplied=7,
    qualified=7,
    unqualified=1,
    reason="划伤",
):
    return [
        "到货验收单",
        "验收单号：YS-2026-0030",
        f"送货单号：{delivery_note_no}",
        "供应商：测试船舶配件有限公司",
        "送货人：张三",
        "序号",
        "物料编码",
        "物料名称",
        "规格型号",
        "单位",
        "供货数量",
        "订购数量",
        "合格数量",
        "不合格数量",
        "不合格原因",
        "存放位置",
        "1",
        material_code,
        "舾装件",
        spec,
        "件",
        str(supplied),
        str(supplied),
        str(qualified),
        str(unqualified),
        reason,
        "A-01",
    ]


def _patch_ocr(monkeypatch, lines):
    monkeypatch.setattr(
        acceptance_sheet_service,
        "recognize_text_image",
        lambda _content: TextOcrResult(
            provider="baidu",
            raw_text="\n".join(lines),
            raw_lines=list(lines),
            confidence=0.96,
        ),
    )


def _upload_sheet(client, headers, monkeypatch, *, lines, warehouse_id="1"):
    _patch_ocr(monkeypatch, lines)
    return client.post(
        SHEETS_URL,
        data={
            "warehouse_id": str(warehouse_id),
            "file": (BytesIO(PNG_BYTES), f"sheet-{uuid.uuid4().hex[:6]}.png"),
        },
        content_type="multipart/form-data",
        headers=headers,
    )


def _revise_sheet(client, headers, sheet_id, items):
    return client.patch(
        f"{SHEETS_URL}/{sheet_id}",
        json={"items": items},
        headers=headers,
    )


def _item(
    *,
    material_code=MATERIAL_CODE,
    spec=ITEM_SPEC,
    supplied=7,
    qualified=7,
    unqualified=1,
    reason="划伤",
):
    return {
        "material_code": material_code,
        "item_name": "舾装件",
        "item_spec": spec,
        "unit": "件",
        "supplied_quantity": supplied,
        "ordered_quantity": supplied,
        "qualified_quantity": qualified,
        "unqualified_quantity": unqualified,
        "unqualified_reason": reason,
        "storage_location": "A-01",
    }


def _manifest_with_line(
    client,
    headers,
    *,
    quantity=10,
    material_code=MATERIAL_CODE,
    spec=ITEM_SPEC,
    delivery_note_no=DELIVERY_NOTE,
    confirm=True,
):
    """Create a one-line manifest and optionally confirm it (tickets ready)."""
    ship_no = f"B{uuid.uuid4().hex[:8].upper()}"
    create_binding(client, headers, ship_no, drawing="D-001")
    create_zone_mapping(client, headers, ship_no)
    preview = upload_manifest(
        client,
        headers,
        manifest_bytes(),
        manifest_no=f"IN-B30-{uuid.uuid4().hex[:8]}",
    )
    assert preview.status_code == 201, preview.get_json()
    manifest_id = preview.get_json()["manifest"]["manifest_id"]
    _execute("DELETE FROM shipyard_inbound_lines WHERE manifest_id = %s", (manifest_id,))
    _execute(
        "INSERT INTO shipyard_inbound_lines "
        "(manifest_id, source_row_no, ship_no, engineering_no, "
        " production_drawing_no, item_name, item_spec, material_code, "
        " declared_quantity, delivery_note_no) "
        "VALUES (%s, '1', %s, %s, 'D-001', '舾装件', %s, %s, %s, %s)",
        (manifest_id, ship_no, ship_no, spec, material_code, quantity, delivery_note_no),
    )
    confirmed = confirm_manifest(client, headers, manifest_id) if confirm else None
    return manifest_id, ship_no, confirmed


def _ocr_label(fields):
    return LabelOcrResult(
        provider="baidu",
        raw_text="",
        raw_lines=[],
        fields=fields,
        confidence=0.98,
    )


def _receive_ticket(
    client,
    headers,
    monkeypatch,
    *,
    quantity=10,
    received=4,
    expected_pallets=1,
):
    """Confirm a one-line manifest and receive part of its ticket."""
    _manifest_id, ship_no, confirmed = _manifest_with_line(
        client, headers, quantity=quantity
    )
    ticket = confirmed["tickets"][0]
    _execute(
        "UPDATE shipyard_cargo_tickets SET expected_pallet_count = %s "
        " WHERE ticket_id = %s",
        (expected_pallets, ticket["ticket_id"]),
    )
    suffixes = ["1-1"]
    labels = [
        _ocr_label(
            {
                "ship_no": ship_no,
                "engineering_no": ship_no,
                "production_drawing_no": "D-001",
                "material_code": MATERIAL_CODE,
                "item_name": "舾装件",
                "item_spec": ITEM_SPEC,
                "batch_no": f"{ship_no}-BATCH-1",
                "tag_suffix": suffix,
                "label_quantity": str(quantity),
            }
        )
        for suffix in suffixes
    ]
    monkeypatch.setattr(
        receipt_service,
        "recognize_label_image",
        lambda _content: labels.pop(0),
    )
    pallets = []
    for suffix in suffixes:
        response = client.post(
            f"/api/shipyard/inbound/tickets/{ticket['ticket_id']}/label-recognition",
            data={"file": (BytesIO(PNG_BYTES), f"label-{suffix}.png")},
            content_type="multipart/form-data",
            headers=headers,
        )
        assert response.status_code == 201, response.get_json()
        data = response.get_json()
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
            "idempotency_key": f"receipt-{uuid.uuid4()}",
            "received_quantity": received,
            "pallets": pallets,
        },
        headers=headers,
    )
    assert receipt.status_code == 200, receipt.get_json()
    return {"ticket_id": ticket["ticket_id"], "receipt": receipt.get_json()}


def _login(client, username, password):
    response = client.post(
        "/api/auth/login",
        json={"username": username, "password": password},
    )
    assert response.status_code == 200, response.get_json()
    return {"Authorization": f"Bearer {response.get_json()['token']}"}


def _create_role_user(client, admin_headers, *, role, page_keys, warehouse_ids):
    username = f"exception-{uuid.uuid4().hex[:12]}"
    password = "RoleDemo2026!"
    response = client.post(
        "/api/admin/users",
        json={
            "username": username,
            "password": password,
            "full_name": f"{role} exception",
            "role": role,
            "warehouse_ids": warehouse_ids,
        },
        headers=admin_headers,
    )
    assert response.status_code == 201, response.get_json()
    user_id = response.get_json()["user_id"]
    permissions = client.put(
        f"/api/admin/users/{user_id}/permissions",
        json={"page_keys": page_keys},
        headers=admin_headers,
    )
    assert permissions.status_code == 200, permissions.get_json()
    return _login(client, username, password)


def _list(client, headers, **params):
    query = "&".join(f"{key}={value}" for key, value in params.items())
    url = f"{EXCEPTIONS_URL}?{query}" if query else EXCEPTIONS_URL
    return client.get(url, headers=headers)


def _detail(client, headers, exception_id, warehouse_id=1):
    return client.get(
        f"{DETAIL_URL.format(exception_id=exception_id)}?warehouse_id={warehouse_id}",
        headers=headers,
    )


def _close(client, headers, exception_id, body, warehouse_id=1):
    return client.post(
        f"{CLOSE_URL.format(exception_id=exception_id)}?warehouse_id={warehouse_id}",
        json=body,
        headers=headers,
    )


def test_sheet_upload_opens_one_exception_with_material_line(
    client, auth_headers, monkeypatch
):
    manifest_id, _ship_no, _confirmed = _manifest_with_line(client, auth_headers)
    uploaded = _upload_sheet(
        client,
        auth_headers,
        monkeypatch,
        lines=_sheet_lines(DELIVERY_NOTE),
    )
    assert uploaded.status_code == 201, uploaded.get_json()
    assert uploaded.get_json()["matched_manifest"]["manifest_id"] == manifest_id

    listing = _list(client, auth_headers, warehouse_id=1)
    assert listing.status_code == 200
    payload = listing.get_json()
    assert payload["total"] == 1
    item = payload["items"][0]
    assert item["manifest_id"] == manifest_id
    assert item["status"] == "OPEN"
    assert item["material_line_count"] == 1
    assert item["ticket_line_count"] == 0

    detail = _detail(client, auth_headers, item["exception_id"])
    assert detail.status_code == 200
    body = detail.get_json()
    assert body["exception"]["exception_id"] == item["exception_id"]
    assert len(body["material_lines"]) == 1
    line = body["material_lines"][0]
    assert line["line_kind"] == "MATERIAL"
    assert line["material_code"] == MATERIAL_CODE
    assert line["item_spec"] == ITEM_SPEC
    # Planned comes from the manifest, accepted/rejected from the sheet.
    assert line["planned_quantity"] == "10.000"
    assert line["accepted_quantity"] == "7.000"
    assert line["rejected_quantity"] == "1.000"
    assert line["rejected_reason"] == "划伤"
    assert line["received_quantity"] is None
    assert body["ticket_lines"] == []
    assert body["totals"] == {
        "planned": "10.000",
        "accepted": "7.000",
        "rejected": "1.000",
        "received": "0.000",
        "short_delivery": "10.000",
    }

    # Re-uploading the same sheet is a duplicate upload, not a second exception.
    duplicate = _upload_sheet(
        client,
        auth_headers,
        monkeypatch,
        lines=_sheet_lines(DELIVERY_NOTE),
    )
    assert duplicate.status_code == 409
    assert _count("shipyard_receipt_exceptions") == 1
    assert _count("shipyard_receipt_exception_lines") == 1


def test_sheet_correction_overwrites_instead_of_accumulating(
    client, auth_headers, monkeypatch
):
    _manifest_id, _ship_no, _confirmed = _manifest_with_line(client, auth_headers)
    uploaded = _upload_sheet(
        client,
        auth_headers,
        monkeypatch,
        lines=_sheet_lines(DELIVERY_NOTE),
    )
    sheet_id = uploaded.get_json()["sheet"]["sheet_id"]
    exception_id = _list(client, auth_headers, warehouse_id=1).get_json()["items"][0][
        "exception_id"
    ]

    revised = _revise_sheet(
        client,
        auth_headers,
        sheet_id,
        [
            _item(supplied=6, qualified=6, unqualified=0, reason=None),
        ],
    )
    assert revised.status_code == 200, revised.get_json()

    detail = _detail(client, auth_headers, exception_id)
    body = detail.get_json()
    # Same row key (delivery note + code + spec): overwritten, not added.
    assert len(body["material_lines"]) == 1
    line = body["material_lines"][0]
    assert line["accepted_quantity"] == "6.000"
    assert line["rejected_quantity"] == "0.000"
    assert line["rejected_reason"] is None
    assert body["totals"]["accepted"] == "6.000"
    assert body["totals"]["rejected"] == "0.000"
    assert _count("shipyard_receipt_exception_lines") == 1

    # The same row key twice inside one sheet also overwrites (last wins).
    duplicated = _revise_sheet(
        client,
        auth_headers,
        sheet_id,
        [
            _item(supplied=5, qualified=5, unqualified=0, reason=None),
            _item(supplied=4, qualified=4, unqualified=0, reason=None),
        ],
    )
    assert duplicated.status_code == 200, duplicated.get_json()
    detail = _detail(client, auth_headers, exception_id).get_json()
    assert len(detail["material_lines"]) == 1
    assert detail["material_lines"][0]["accepted_quantity"] == "4.000"
    assert _count("shipyard_receipt_exception_lines") == 1

    actions = [
        row[0]
        for row in _sql(
            "SELECT action_type FROM audit_log "
            " WHERE action_type LIKE 'SHIPYARD_RECEIPT_EXCEPTION%' "
            " ORDER BY log_id"
        )
    ]
    assert actions == [
        "SHIPYARD_RECEIPT_EXCEPTION_CREATED",
        "SHIPYARD_RECEIPT_EXCEPTION_UPDATED",
        "SHIPYARD_RECEIPT_EXCEPTION_UPDATED",
    ]


def test_ticket_receipt_backfills_ticket_line_without_touching_stock(
    client, auth_headers, monkeypatch
):
    ledger_before = _count("shipyard_stock_ledger")
    result = _receive_ticket(
        client,
        auth_headers,
        monkeypatch,
        quantity=10,
        received=4,
    )
    assert _count("shipyard_stock_ledger") == ledger_before + 1

    listing = _list(client, auth_headers, warehouse_id=1).get_json()
    assert listing["total"] == 1
    exception_id = listing["items"][0]["exception_id"]
    assert listing["items"][0]["ticket_line_count"] == 1
    assert listing["items"][0]["material_line_count"] == 0

    body = _detail(client, auth_headers, exception_id).get_json()
    assert body["material_lines"] == []
    line = body["ticket_lines"][0]
    assert line["line_kind"] == "TICKET"
    assert line["ticket_id"] == result["ticket_id"]
    assert line["inbound_line_id"] is not None
    assert line["planned_quantity"] == "10.000"
    assert line["received_quantity"] == "4.000"
    assert line["shortage_status"] is not None
    assert body["totals"]["received"] == "4.000"
    assert body["totals"]["short_delivery"] == "6.000"

    # The exception is paperwork: no extra ledger row, ticket quantity intact.
    ticket = _sql(
        "SELECT received_quantity, on_hand_quantity, status "
        "  FROM shipyard_cargo_tickets WHERE ticket_id = %s",
        (result["ticket_id"],),
    )[0]
    assert str(ticket[0]) == "4.000"
    assert str(ticket[1]) == "4.000"
    assert ticket[2] == "PARTIAL"
    assert _count("shipyard_stock_ledger") == ledger_before + 1


def test_sheet_for_unconfirmed_manifest_is_deferred_to_backfill(
    client, auth_headers, monkeypatch
):
    manifest_id, _ship_no, _confirmed = _manifest_with_line(
        client, auth_headers, confirm=False
    )
    uploaded = _upload_sheet(
        client,
        auth_headers,
        monkeypatch,
        lines=_sheet_lines(DELIVERY_NOTE),
    )
    assert uploaded.status_code == 201, uploaded.get_json()
    # The manifest is still PARSED: no exception yet (task book #7).
    assert _count("shipyard_receipt_exceptions") == 0

    confirm_manifest(client, auth_headers, manifest_id)
    backfilled = client.post(
        BACKFILL_URL,
        json={"warehouse_id": 1},
        headers=auth_headers,
    )
    assert backfilled.status_code == 200, backfilled.get_json()
    assert backfilled.get_json()["created"] == 1
    assert _count("shipyard_receipt_exceptions") == 1

    listing = _list(client, auth_headers, warehouse_id=1).get_json()
    detail = _detail(client, auth_headers, listing["items"][0]["exception_id"]).get_json()
    assert len(detail["material_lines"]) == 1
    assert detail["material_lines"][0]["accepted_quantity"] == "7.000"

    # Second run finds nothing to create: the backfill only fills gaps.
    again = client.post(
        BACKFILL_URL,
        json={"warehouse_id": 1},
        headers=auth_headers,
    )
    assert again.status_code == 200, again.get_json()
    assert again.get_json()["created"] == 0
    assert _count("shipyard_receipt_exceptions") == 1


def test_sheet_without_manifest_creates_nothing(client, auth_headers, monkeypatch):
    uploaded = _upload_sheet(
        client,
        auth_headers,
        monkeypatch,
        lines=_sheet_lines("DN-UNKNOWN"),
    )
    assert uploaded.status_code == 201, uploaded.get_json()
    assert any(
        "未匹配到入库清单" in warning
        for warning in uploaded.get_json()["warnings"]
    )
    assert _count("shipyard_receipt_exceptions") == 0
    assert _list(client, auth_headers, warehouse_id=1).get_json()["total"] == 0


def test_close_writes_resolution_and_cannot_reopen(client, auth_headers, monkeypatch):
    _manifest_id, _ship_no, _confirmed = _manifest_with_line(client, auth_headers)
    _upload_sheet(client, auth_headers, monkeypatch, lines=_sheet_lines(DELIVERY_NOTE))
    exception_id = _list(client, auth_headers, warehouse_id=1).get_json()["items"][0][
        "exception_id"
    ]

    closed = _close(
        client,
        auth_headers,
        exception_id,
        {"resolution": "ACCEPTED", "note": "与船厂确认按合格数量收货"},
    )
    assert closed.status_code == 200, closed.get_json()
    body = closed.get_json()
    assert body["exception"]["status"] == "CLOSED"
    assert body["exception"]["resolution"] == "ACCEPTED"
    assert body["exception"]["note"] == "与船厂确认按合格数量收货"
    assert body["exception"]["closed_by"] == "admin"
    assert body["exception"]["closed_at"] is not None
    assert body["totals"]["accepted"] == "7.000"

    again = _close(
        client,
        auth_headers,
        exception_id,
        {"resolution": "RETURNED"},
    )
    assert again.status_code == 409
    assert again.get_json()["error"] == "receipt_exception_state_conflict"

    statuses = [
        row[0]
        for row in _sql(
            "SELECT action_type FROM audit_log "
            " WHERE action_type LIKE 'SHIPYARD_RECEIPT_EXCEPTION%' "
            " ORDER BY log_id"
        )
    ]
    assert statuses[-1] == "SHIPYARD_RECEIPT_EXCEPTION_CLOSED"


def test_closed_exception_ignores_later_sheet_correction(
    client, auth_headers, monkeypatch
):
    _manifest_id, _ship_no, _confirmed = _manifest_with_line(client, auth_headers)
    _upload_sheet(client, auth_headers, monkeypatch, lines=_sheet_lines(DELIVERY_NOTE))
    exception_id = _list(client, auth_headers, warehouse_id=1).get_json()["items"][0][
        "exception_id"
    ]
    assert _close(
        client, auth_headers, exception_id, {"resolution": "REPLENISHED"}
    ).status_code == 200
    sheet_id = _sql("SELECT sheet_id FROM shipyard_acceptance_sheets")[0][0]

    revised = _revise_sheet(
        client,
        auth_headers,
        sheet_id,
        [_item(supplied=1, qualified=1, unqualified=0, reason=None)],
    )
    assert revised.status_code == 200, revised.get_json()

    detail = _detail(client, auth_headers, exception_id).get_json()
    # Closed is frozen: the correction is archived on the sheet, not the exception.
    assert detail["exception"]["status"] == "CLOSED"
    assert detail["material_lines"][0]["accepted_quantity"] == "7.000"


def test_close_rejects_invalid_resolution(client, auth_headers, monkeypatch):
    _manifest_id, _ship_no, _confirmed = _manifest_with_line(client, auth_headers)
    _upload_sheet(client, auth_headers, monkeypatch, lines=_sheet_lines(DELIVERY_NOTE))
    exception_id = _list(client, auth_headers, warehouse_id=1).get_json()["items"][0][
        "exception_id"
    ]

    invalid = _close(client, auth_headers, exception_id, {"resolution": "LOST"})
    assert invalid.status_code == 400
    assert invalid.get_json()["error"] == "validation_error"

    extra = _close(
        client,
        auth_headers,
        exception_id,
        {"resolution": "ACCEPTED", "unknown": 1},
    )
    assert extra.status_code == 400
    assert extra.get_json()["error"] == "validation_error"
    assert _detail(client, auth_headers, exception_id).get_json()["exception"][
        "status"
    ] == "OPEN"


def test_list_filters_status_and_manifest(client, auth_headers, monkeypatch):
    first_id, _ship_no, _confirmed = _manifest_with_line(client, auth_headers)
    _upload_sheet(client, auth_headers, monkeypatch, lines=_sheet_lines(DELIVERY_NOTE))
    exception_id = _list(client, auth_headers, warehouse_id=1).get_json()["items"][0][
        "exception_id"
    ]
    assert _close(
        client, auth_headers, exception_id, {"resolution": "ADJUSTED"}
    ).status_code == 200

    opened = _list(client, auth_headers, warehouse_id=1, status="OPEN").get_json()
    assert opened["total"] == 0
    closed = _list(client, auth_headers, warehouse_id=1, status="CLOSED").get_json()
    assert closed["total"] == 1
    assert closed["items"][0]["resolution"] == "ADJUSTED"
    assert closed["items"][0]["variance_count"] == 1

    by_manifest = _list(
        client,
        auth_headers,
        warehouse_id=1,
        manifest_id=first_id,
    ).get_json()
    assert by_manifest["total"] == 1
    absent = _list(
        client,
        auth_headers,
        warehouse_id=1,
        manifest_id=str(uuid.uuid4()),
    ).get_json()
    assert absent["total"] == 0

    paged = _list(client, auth_headers, warehouse_id=1, limit=1, offset=0).get_json()
    assert len(paged["items"]) == 1


def test_list_rejects_invalid_query(client, auth_headers):
    assert _list(client, auth_headers).get_json()["error"] == "invalid_warehouse_id"
    assert (
        _list(client, auth_headers, warehouse_id="abc").get_json()["error"]
        == "invalid_warehouse_id"
    )
    assert (
        _list(client, auth_headers, warehouse_id=1, status="NOPE").get_json()["error"]
        == "invalid_status"
    )
    assert (
        _list(client, auth_headers, warehouse_id=1, manifest_id="abc").get_json()[
            "error"
        ]
        == "invalid_manifest_id"
    )
    assert (
        _list(client, auth_headers, warehouse_id=1, limit=0).get_json()["error"]
        == "invalid_limit"
    )
    assert (
        _list(client, auth_headers, warehouse_id=1, offset=-1).get_json()["error"]
        == "invalid_offset"
    )


def test_cross_warehouse_is_403_or_404(client, auth_headers, monkeypatch):
    _manifest_id, _ship_no, _confirmed = _manifest_with_line(client, auth_headers)
    _upload_sheet(client, auth_headers, monkeypatch, lines=_sheet_lines(DELIVERY_NOTE))
    exception_id = _list(client, auth_headers, warehouse_id=1).get_json()["items"][0][
        "exception_id"
    ]

    # Admin sees every warehouse, so the id itself must not resolve there.
    assert _detail(client, auth_headers, exception_id, warehouse_id=2).status_code == 404

    scoped = _create_role_user(
        client,
        auth_headers,
        role="SHIPYARD_MANAGER",
        page_keys=["inbound"],
        warehouse_ids=[1],
    )
    assert _list(client, scoped, warehouse_id=2).status_code == 403
    assert _detail(client, scoped, exception_id, warehouse_id=2).status_code == 403
    assert _detail(client, scoped, exception_id).status_code == 200
    assert (
        _close(client, scoped, exception_id, {"resolution": "ACCEPTED"}).status_code
        == 200
    )


def test_write_endpoints_require_manager_role(client, auth_headers, monkeypatch):
    _manifest_id, _ship_no, _confirmed = _manifest_with_line(client, auth_headers)
    _upload_sheet(client, auth_headers, monkeypatch, lines=_sheet_lines(DELIVERY_NOTE))
    exception_id = _list(client, auth_headers, warehouse_id=1).get_json()["items"][0][
        "exception_id"
    ]

    receiver = _create_role_user(
        client,
        auth_headers,
        role="RECEIVER",
        page_keys=["inbound"],
        warehouse_ids=[1],
    )
    # Reads stay open to the page, writes are manager-only.
    assert _list(client, receiver, warehouse_id=1).status_code == 200
    assert _detail(client, receiver, exception_id).status_code == 200
    denied = _close(client, receiver, exception_id, {"resolution": "ACCEPTED"})
    assert denied.status_code == 403
    assert denied.get_json()["error"] == "role_forbidden"
    assert (
        client.post(
            BACKFILL_URL,
            json={"warehouse_id": 1},
            headers=receiver,
        ).status_code
        == 403
    )


def test_detail_short_delivery_negative_means_over_delivery(
    client, auth_headers, monkeypatch
):
    result = _receive_ticket(
        client,
        auth_headers,
        monkeypatch,
        quantity=4,
        received=4,
    )
    exception_id = _list(client, auth_headers, warehouse_id=1).get_json()["items"][0][
        "exception_id"
    ]
    # A receipt can never exceed the declared quantity, so simulate the
    # over-delivery row a later correction would leave behind.
    _execute(
        "UPDATE shipyard_receipt_exception_lines SET received_quantity = 6 "
        " WHERE ticket_id = %s",
        (result["ticket_id"],),
    )
    body = _detail(client, auth_headers, exception_id).get_json()
    assert body["totals"]["planned"] == "4.000"
    assert body["totals"]["received"] == "6.000"
    assert body["totals"]["short_delivery"] == "-2.000"
