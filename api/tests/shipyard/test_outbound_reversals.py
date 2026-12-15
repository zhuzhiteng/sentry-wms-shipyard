"""Outbound reversal: reverse, list, restock and return (B26)."""

import uuid
from io import BytesIO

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

REVERSE_URL = "/api/shipyard/outbound/tasks/{task_id}/reverse"
REVERSALS_URL = "/api/shipyard/outbound/reversals"
RESTOCK_URL = "/api/shipyard/outbound/reversals/{reversal_id}/restock"
RETURN_URL = "/api/shipyard/outbound/reversals/{reversal_id}/return"
SUFFIXES = ("1-1", "1-2")
QUANTITY = 4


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


def _ocr(fields):
    return LabelOcrResult(
        provider="baidu",
        raw_text="",
        raw_lines=[],
        fields=fields,
        confidence=0.98,
    )


def _outbound_ticket(client, headers, monkeypatch):
    """Receive two pallets and take the whole ticket out, end to end.

    Reversal only makes sense after a real outbound confirmation, so the
    fixture drives the public API instead of seeding half a workflow.
    """
    ship_no = f"H{uuid.uuid4().hex[:8].upper()}"
    create_binding(client, headers, ship_no, drawing="D-001")
    create_zone_mapping(client, headers, ship_no)
    preview = upload_manifest(
        client,
        headers,
        single_line_manifest_bytes(
            ship_no,
            quantity=QUANTITY,
            drawing="D-001",
            material_code="MAT-REV",
            item_name="船用支架",
            item_spec="S-REV",
        ),
        manifest_no=f"IN-REV-{uuid.uuid4().hex[:10]}",
    )
    assert preview.status_code == 201, preview.get_json()
    confirmed = confirm_manifest(
        client,
        headers,
        preview.get_json()["manifest"]["manifest_id"],
    )
    ticket = confirmed["tickets"][0]
    _execute(
        "UPDATE shipyard_cargo_tickets"
        "   SET expected_pallet_count = 2"
        " WHERE ticket_id = %s",
        (ticket["ticket_id"],),
    )

    inbound_ocr = [
        _ocr(
            {
                "ship_no": ship_no,
                "engineering_no": ship_no,
                "production_drawing_no": "D-001",
                "material_code": "MAT-REV",
                "item_name": "船用支架",
                "item_spec": "S-REV",
                "batch_no": f"{ship_no}-BATCH-1",
                "tag_suffix": suffix,
                "label_quantity": str(QUANTITY),
            }
        )
        for suffix in SUFFIXES
    ]
    monkeypatch.setattr(
        receipt_service,
        "recognize_label_image",
        lambda _content: inbound_ocr.pop(0),
    )
    pallets = []
    for suffix in SUFFIXES:
        response = client.post(
            f"/api/shipyard/inbound/tickets/{ticket['ticket_id']}"
            "/label-recognition",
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
            "received_quantity": QUANTITY,
            "pallets": pallets,
        },
        headers=headers,
    )
    assert receipt.status_code == 200, receipt.get_json()
    assert receipt.get_json()["ticket"]["status"] == "IN_STOCK"
    ticket = {**ticket, **receipt.get_json()["ticket"]}

    outbound_preview = upload_outbound_manifest(
        client,
        headers,
        outbound_manifest_bytes(
            ship_no=ship_no,
            material_code="MAT-REV",
            item_name="船用支架",
            item_spec="S-REV",
            demand_quantity=QUANTITY,
        ),
        file_name=f"outbound-{uuid.uuid4().hex}.xlsx",
    )
    assert outbound_preview.status_code == 201, outbound_preview.get_json()
    manifest_id = outbound_preview.get_json()["manifest"]["manifest_id"]
    order_response = client.post(
        f"/api/shipyard/outbound/formal-manifests/{manifest_id}/confirm",
        json={},
        headers=headers,
    )
    assert order_response.status_code == 200, order_response.get_json()
    order = order_response.get_json()
    task = order["tasks"][0]

    outbound_ocr = [
        _ocr(
            {
                "material_code": "MAT-REV",
                "item_name": "船用支架",
                "item_spec": "S-REV",
                "batch_no": f"{ship_no}-BATCH-1",
                "tag_suffix": suffix,
                "label_quantity": str(QUANTITY),
            }
        )
        for suffix in SUFFIXES
    ]
    monkeypatch.setattr(
        outbound_turnover_service,
        "recognize_label_image",
        lambda _content: outbound_ocr.pop(0),
    )
    evidence = []
    for suffix in SUFFIXES:
        response = client.post(
            f"/api/shipyard/outbound/tasks/{task['task_id']}/label-recognition",
            data={"file": (BytesIO(PNG_BYTES), f"label-{suffix}.png")},
            content_type="multipart/form-data",
            headers=headers,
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
    outbound = client.post(
        f"/api/shipyard/outbound/tasks/{task['task_id']}/confirm",
        json={
            "idempotency_key": f"outbound-{uuid.uuid4()}",
            "client_device_id": "TEST-REV",
            "pallets": evidence,
        },
        headers=headers,
    )
    assert outbound.status_code == 200, outbound.get_json()
    payload = outbound.get_json()
    assert payload["confirmation"]["balance_after"] == "0.000"
    assert payload["order"]["status"] == "OUTBOUND"
    return {
        "ship_no": ship_no,
        "ticket": ticket,
        "task": task,
        "order": order["order"],
        "confirmation": payload["confirmation"],
    }


def _reverse(client, headers, task_id, reason="客户要求撤回"):
    return client.post(
        REVERSE_URL.format(task_id=task_id),
        json={"reason": reason},
        headers=headers,
    )


def _ticket_row(ticket_id):
    return _sql(
        """
        SELECT status, on_hand_quantity
          FROM shipyard_cargo_tickets
         WHERE ticket_id = %s
        """,
        (ticket_id,),
    )[0]


def _ledger_rows(ticket_id):
    return _sql(
        """
        SELECT source_type, source_id, quantity_delta, balance_after,
               bin_id, location_path_snapshot
          FROM shipyard_stock_ledger
         WHERE ticket_id = %s
         ORDER BY ledger_id
        """,
        (ticket_id,),
    )


def _login(client, username, password):
    response = client.post(
        "/api/auth/login",
        json={"username": username, "password": password},
    )
    assert response.status_code == 200, response.get_json()
    return {"Authorization": f"Bearer {response.get_json()['token']}"}


def _create_role_user(client, admin_headers, *, role, page_keys, warehouse_ids):
    username = f"rev-{uuid.uuid4().hex[:12]}"
    password = "RoleDemo2026!"
    created = client.post(
        "/api/admin/users",
        json={
            "username": username,
            "password": password,
            "full_name": f"{role} reversal",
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


def test_reverse_marks_task_and_ticket_without_touching_stock(
    client, auth_headers, monkeypatch
):
    flow = _outbound_ticket(client, auth_headers, monkeypatch)
    ticket_id = flow["ticket"]["ticket_id"]
    ledger_before = _ledger_rows(ticket_id)

    response = _reverse(
        client,
        auth_headers,
        flow["task"]["task_id"],
        reason="  客户要求撤回  ",
    )

    assert response.status_code == 200, response.get_json()
    payload = response.get_json()
    reversal = payload["reversal"]
    assert payload["task"] == {
        "task_id": flow["task"]["task_id"],
        "task_no": flow["task"]["task_no"],
        "status": "REVERSED",
    }
    assert reversal["status"] == "ACTIVE"
    assert reversal["warehouse_id"] == 1
    assert reversal["ticket_id"] == ticket_id
    assert reversal["ticket_no"] == flow["ticket"]["ticket_no"]
    assert reversal["task_id"] == flow["task"]["task_id"]
    assert reversal["task_no"] == flow["task"]["task_no"]
    assert reversal["outbound_order_no"] == flow["order"]["outbound_order_no"]
    assert reversal["reason"] == "客户要求撤回"
    assert reversal["reversed_by"] == "admin"
    assert reversal["created_at"]
    assert reversal["resolved_by"] is None
    assert reversal["resolved_at"] is None
    assert reversal["note"] is None
    assert reversal["pending_days"] == 0
    assert reversal["planned_quantity"] == "4.000"

    assert _sql(
        "SELECT status FROM shipyard_outbound_tasks WHERE task_id = %s",
        (flow["task"]["task_id"],),
    )[0][0] == "REVERSED"
    ticket_status, on_hand = _ticket_row(ticket_id)
    assert ticket_status == "EXCEPTION"
    assert format(on_hand, ".3f") == "0.000"
    # Reversing never touches inventory: same ledger rows, same balance.
    assert _ledger_rows(ticket_id) == ledger_before

    audit = _sql(
        """
        SELECT entity_type, warehouse_id, user_id, details
          FROM audit_log
         WHERE action_type = 'SHIPYARD_OUTBOUND_REVERSED'
           AND details->>'reversal_id' = %s
        """,
        (reversal["reversal_id"],),
    )
    assert len(audit) == 1
    assert audit[0][0] == "shipyard_outbound_task"
    assert audit[0][1] == 1
    assert audit[0][2] == "admin"
    assert audit[0][3]["task_no"] == flow["task"]["task_no"]
    assert audit[0][3]["previous_task_status"] == "OUTBOUND"
    assert audit[0][3]["ticket_status"] == "EXCEPTION"
    assert audit[0][3]["on_hand_quantity"] == "0.000"


def test_reverse_rejects_a_task_that_is_not_outbound(
    client, auth_headers, monkeypatch
):
    flow = _outbound_ticket(client, auth_headers, monkeypatch)
    _execute(
        "UPDATE shipyard_outbound_tasks SET status = 'PENDING' WHERE task_id = %s",
        (flow["task"]["task_id"],),
    )

    response = _reverse(client, auth_headers, flow["task"]["task_id"])

    assert response.status_code == 409, response.get_json()
    body = response.get_json()
    assert body["error"] == "outbound_task_not_outbound"
    assert body["status"] == "PENDING"
    assert body["task_id"] == flow["task"]["task_id"]
    assert _sql(
        "SELECT COUNT(*) FROM shipyard_outbound_reversals WHERE task_id = %s",
        (flow["task"]["task_id"],),
    )[0][0] == 0


def test_reverse_rejects_a_second_reversal_of_the_same_task(
    client, auth_headers, monkeypatch
):
    flow = _outbound_ticket(client, auth_headers, monkeypatch)
    first = _reverse(client, auth_headers, flow["task"]["task_id"])
    assert first.status_code == 200, first.get_json()

    response = _reverse(client, auth_headers, flow["task"]["task_id"])

    assert response.status_code == 409, response.get_json()
    body = response.get_json()
    assert body["error"] == "outbound_reversal_exists"
    assert body["reversal_id"] == first.get_json()["reversal"]["reversal_id"]
    assert body["status"] == "ACTIVE"
    assert _sql(
        "SELECT COUNT(*) FROM shipyard_outbound_reversals WHERE task_id = %s",
        (flow["task"]["task_id"],),
    )[0][0] == 1


def test_reverse_has_no_age_window(client, auth_headers, monkeypatch):
    flow = _outbound_ticket(client, auth_headers, monkeypatch)
    # 明文裁决：撤销不设时间窗口，任务处于 OUTBOUND 时任何时候都可撤。
    _execute(
        "UPDATE shipyard_outbound_confirmations"
        "   SET outbound_at = outbound_at - INTERVAL '30 days'"
        " WHERE task_id = %s",
        (flow["task"]["task_id"],),
    )

    response = _reverse(client, auth_headers, flow["task"]["task_id"])

    assert response.status_code == 200, response.get_json()
    assert response.get_json()["reversal"]["status"] == "ACTIVE"
    assert response.get_json()["reversal"]["pending_days"] == 0


def test_reverse_is_scoped_to_the_task_warehouse_and_role(
    client, auth_headers, monkeypatch
):
    flow = _outbound_ticket(client, auth_headers, monkeypatch)

    other_warehouse_user = _create_role_user(
        client,
        auth_headers,
        role="SHIPYARD_MANAGER",
        page_keys=["shipyard-outbound"],
        warehouse_ids=[2],
    )
    denied = _reverse(
        client, other_warehouse_user, flow["task"]["task_id"]
    )
    assert denied.status_code == 403, denied.get_json()
    assert denied.get_json()["error"] == "Access denied for this warehouse"

    receiver = _create_role_user(
        client,
        auth_headers,
        role="RECEIVER",
        page_keys=["shipyard-outbound"],
        warehouse_ids=[1],
    )
    forbidden = _reverse(client, receiver, flow["task"]["task_id"])
    assert forbidden.status_code == 403, forbidden.get_json()
    assert forbidden.get_json()["error"] == "role_forbidden"

    unknown = _reverse(client, auth_headers, uuid.uuid4())
    assert unknown.status_code == 404, unknown.get_json()
    assert unknown.get_json()["error"] == "outbound_task_not_found"


def test_reversal_list_filters_by_warehouse_status_and_pages(
    client, auth_headers, monkeypatch
):
    first = _outbound_ticket(client, auth_headers, monkeypatch)
    second = _outbound_ticket(client, auth_headers, monkeypatch)
    for flow in (first, second):
        assert _reverse(
            client, auth_headers, flow["task"]["task_id"]
        ).status_code == 200

    response = client.get(f"{REVERSALS_URL}?warehouse_id=1", headers=auth_headers)
    assert response.status_code == 200, response.get_json()
    body = response.get_json()
    assert body["total"] == 2
    assert len(body["items"]) == 2
    ids = {item["reversal_id"] for item in body["items"]}
    assert len(ids) == 2

    page = client.get(
        f"{REVERSALS_URL}?warehouse_id=1&limit=1&offset=0",
        headers=auth_headers,
    )
    assert page.status_code == 200, page.get_json()
    assert page.get_json()["total"] == 2
    assert len(page.get_json()["items"]) == 1
    second_page = client.get(
        f"{REVERSALS_URL}?warehouse_id=1&limit=1&offset=1",
        headers=auth_headers,
    )
    assert second_page.status_code == 200
    assert second_page.get_json()["total"] == 2
    assert second_page.get_json()["items"][0]["reversal_id"] != (
        page.get_json()["items"][0]["reversal_id"]
    )

    active = client.get(
        f"{REVERSALS_URL}?warehouse_id=1&status=active", headers=auth_headers
    )
    assert active.status_code == 200
    assert active.get_json()["total"] == 2
    restocked = client.get(
        f"{REVERSALS_URL}?warehouse_id=1&status=RESTOCKED",
        headers=auth_headers,
    )
    assert restocked.status_code == 200
    assert restocked.get_json() == {"items": [], "total": 0}
    foreign = client.get(f"{REVERSALS_URL}?warehouse_id=2", headers=auth_headers)
    assert foreign.status_code == 200
    assert foreign.get_json()["total"] == 0

    assert client.get(
        f"{REVERSALS_URL}?warehouse_id=1&status=LOST", headers=auth_headers
    ).status_code == 400
    assert client.get(
        f"{REVERSALS_URL}?warehouse_id=1&limit=0", headers=auth_headers
    ).status_code == 400
    assert client.get(
        f"{REVERSALS_URL}?warehouse_id=1&offset=-1", headers=auth_headers
    ).status_code == 400


def test_restock_puts_the_quantity_back_and_writes_a_restock_row(
    client, auth_headers, monkeypatch
):
    flow = _outbound_ticket(client, auth_headers, monkeypatch)
    ticket_id = flow["ticket"]["ticket_id"]
    reversal = _reverse(client, auth_headers, flow["task"]["task_id"]).get_json()[
        "reversal"
    ]
    ledger_before = _ledger_rows(ticket_id)

    response = client.post(
        RESTOCK_URL.format(reversal_id=reversal["reversal_id"]),
        json={"note": "  重新上架  "},
        headers=auth_headers,
    )

    assert response.status_code == 200, response.get_json()
    payload = response.get_json()
    assert payload["reversal"]["status"] == "RESTOCKED"
    assert payload["reversal"]["resolved_by"] == "admin"
    assert payload["reversal"]["resolved_at"]
    assert payload["reversal"]["note"] == "重新上架"
    assert payload["reversal"]["pending_days"] is None
    assert payload["ticket"] == {
        "ticket_id": ticket_id,
        "ticket_no": flow["ticket"]["ticket_no"],
        "status": "IN_STOCK",
        "on_hand_quantity": "4.000",
    }

    ticket_status, on_hand = _ticket_row(ticket_id)
    assert ticket_status == "IN_STOCK"
    assert format(on_hand, ".3f") == "4.000"
    rows = _ledger_rows(ticket_id)
    assert len(rows) == len(ledger_before) + 1
    restock_row = rows[-1]
    assert restock_row[0] == "RESTOCK"
    assert str(restock_row[1]) == reversal["reversal_id"]
    assert format(restock_row[2], ".3f") == "4.000"
    assert format(restock_row[3], ".3f") == "4.000"
    assert restock_row[5] == flow["task"]["location_path_snapshot"]

    audit = _sql(
        """
        SELECT details
          FROM audit_log
         WHERE action_type = 'SHIPYARD_OUTBOUND_REVERSAL_RESTOCKED'
           AND details->>'reversal_id' = %s
        """,
        (reversal["reversal_id"],),
    )
    assert len(audit) == 1
    assert audit[0][0]["status"] == "RESTOCKED"
    assert audit[0][0]["ticket_status"] == "IN_STOCK"
    assert audit[0][0]["quantity"] == "4.000"


def test_return_to_customer_cancels_the_ticket_without_a_ledger_row(
    client, auth_headers, monkeypatch
):
    flow = _outbound_ticket(client, auth_headers, monkeypatch)
    ticket_id = flow["ticket"]["ticket_id"]
    reversal = _reverse(client, auth_headers, flow["task"]["task_id"]).get_json()[
        "reversal"
    ]
    ledger_before = _ledger_rows(ticket_id)

    response = client.post(
        RETURN_URL.format(reversal_id=reversal["reversal_id"]),
        json={},
        headers=auth_headers,
    )

    assert response.status_code == 200, response.get_json()
    payload = response.get_json()
    assert payload["reversal"]["status"] == "RETURNED"
    assert payload["reversal"]["resolved_by"] == "admin"
    assert payload["reversal"]["note"] is None
    assert payload["ticket"]["status"] == "CANCELLED"
    assert payload["ticket"]["on_hand_quantity"] == "0.000"

    ticket_status, on_hand = _ticket_row(ticket_id)
    assert ticket_status == "CANCELLED"
    assert format(on_hand, ".3f") == "0.000"
    assert _ledger_rows(ticket_id) == ledger_before

    audit = _sql(
        """
        SELECT details
          FROM audit_log
         WHERE action_type = 'SHIPYARD_OUTBOUND_REVERSAL_RETURNED'
           AND details->>'reversal_id' = %s
        """,
        (reversal["reversal_id"],),
    )
    assert len(audit) == 1
    assert audit[0][0]["status"] == "RETURNED"
    assert audit[0][0]["ticket_status"] == "CANCELLED"
    assert audit[0][0]["quantity"] is None


def test_a_resolved_reversal_cannot_be_resolved_again(
    client, auth_headers, monkeypatch
):
    flow = _outbound_ticket(client, auth_headers, monkeypatch)
    reversal = _reverse(client, auth_headers, flow["task"]["task_id"]).get_json()[
        "reversal"
    ]
    assert client.post(
        RESTOCK_URL.format(reversal_id=reversal["reversal_id"]),
        json={},
        headers=auth_headers,
    ).status_code == 200

    again = client.post(
        RESTOCK_URL.format(reversal_id=reversal["reversal_id"]),
        json={},
        headers=auth_headers,
    )
    assert again.status_code == 409, again.get_json()
    assert again.get_json()["error"] == "reversal_not_active"
    assert again.get_json()["status"] == "RESTOCKED"

    returned = client.post(
        RETURN_URL.format(reversal_id=reversal["reversal_id"]),
        json={},
        headers=auth_headers,
    )
    assert returned.status_code == 409, returned.get_json()
    assert returned.get_json()["error"] == "reversal_not_active"

    # The single restock row is still the only stock movement.
    assert format(_ticket_row(flow["ticket"]["ticket_id"])[1], ".3f") == "4.000"


def test_resolution_is_scoped_to_the_reversal_warehouse_and_role(
    client, auth_headers, monkeypatch
):
    flow = _outbound_ticket(client, auth_headers, monkeypatch)
    reversal = _reverse(client, auth_headers, flow["task"]["task_id"]).get_json()[
        "reversal"
    ]

    other_warehouse_user = _create_role_user(
        client,
        auth_headers,
        role="SHIPYARD_MANAGER",
        page_keys=["shipyard-outbound"],
        warehouse_ids=[2],
    )
    denied = client.post(
        RESTOCK_URL.format(reversal_id=reversal["reversal_id"]),
        json={},
        headers=other_warehouse_user,
    )
    assert denied.status_code == 403, denied.get_json()
    assert denied.get_json()["error"] == "Access denied for this warehouse"

    receiver = _create_role_user(
        client,
        auth_headers,
        role="RECEIVER",
        page_keys=["shipyard-outbound"],
        warehouse_ids=[1],
    )
    forbidden = client.post(
        RETURN_URL.format(reversal_id=reversal["reversal_id"]),
        json={},
        headers=receiver,
    )
    assert forbidden.status_code == 403, forbidden.get_json()
    assert forbidden.get_json()["error"] == "role_forbidden"

    unknown = client.post(
        RESTOCK_URL.format(reversal_id=uuid.uuid4()),
        json={},
        headers=auth_headers,
    )
    assert unknown.status_code == 404, unknown.get_json()
    assert unknown.get_json()["error"] == "outbound_reversal_not_found"


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"reason": "   "},
        {"reason": "x" * 501},
        {"reason": "客户要求撤回", "extra": True},
        {"reason": 123},
    ],
)
def test_reverse_validates_the_reason(client, auth_headers, body, monkeypatch):
    flow = _outbound_ticket(client, auth_headers, monkeypatch)

    response = client.post(
        REVERSE_URL.format(task_id=flow["task"]["task_id"]),
        json=body,
        headers=auth_headers,
    )

    assert response.status_code == 400, response.get_json()
    assert response.get_json()["error"] == "validation_error"
    assert _sql(
        "SELECT COUNT(*) FROM shipyard_outbound_reversals WHERE task_id = %s",
        (flow["task"]["task_id"],),
    )[0][0] == 0


@pytest.mark.parametrize(
    "body",
    [
        {"note": "x" * 501},
        {"note": 42},
        {"note": "ok", "extra": True},
    ],
)
def test_resolution_validates_the_note(client, auth_headers, monkeypatch, body):
    flow = _outbound_ticket(client, auth_headers, monkeypatch)
    reversal = _reverse(client, auth_headers, flow["task"]["task_id"]).get_json()[
        "reversal"
    ]

    response = client.post(
        RESTOCK_URL.format(reversal_id=reversal["reversal_id"]),
        json=body,
        headers=auth_headers,
    )

    assert response.status_code == 400, response.get_json()
    assert response.get_json()["error"] == "validation_error"
    assert _sql(
        "SELECT status FROM shipyard_outbound_reversals WHERE reversal_id = %s",
        (reversal["reversal_id"],),
    )[0][0] == "ACTIVE"


# --- loading gate (B51 / D-32) --------------------------------------------
LOADING_URL = "/api/shipyard/outbound/orders/{order_id}/loading"
UNLOAD_URL = "/api/shipyard/outbound/orders/{order_id}/unload"


def _load(client, headers, outbound_order_id):
    response = client.post(
        LOADING_URL.format(order_id=outbound_order_id),
        json={
            "idempotency_key": f"loading-{uuid.uuid4()}",
            "client_device_id": "WX-B51",
        },
        headers=headers,
    )
    assert response.status_code == 200, response.get_json()
    return response.get_json()


def _unload(client, headers, outbound_order_id, reason="车走错了，需要卸货"):
    return client.post(
        UNLOAD_URL.format(order_id=outbound_order_id),
        json={"reason": reason},
        headers=headers,
    )


def _loading_rows(outbound_order_id):
    return _sql(
        """
        SELECT loading_confirmation_id, voided_at, void_reason
          FROM shipyard_outbound_loading_confirmations
         WHERE outbound_order_id = %s
         ORDER BY created_at
        """,
        (outbound_order_id,),
    )


def _reversal_rows(task_id):
    return _sql(
        """
        SELECT reversal_id, status
          FROM shipyard_outbound_reversals
         WHERE task_id = %s
        """,
        (task_id,),
    )


def _gate_snapshot(flow):
    ticket_id = flow["ticket"]["ticket_id"]
    return {
        "task_status": _sql(
            "SELECT status FROM shipyard_outbound_tasks WHERE task_id = %s",
            (flow["task"]["task_id"],),
        )[0][0],
        "ticket": _ticket_row(ticket_id),
        "ledger": _ledger_rows(ticket_id),
        "reversals": _reversal_rows(flow["task"]["task_id"]),
        "loading": _loading_rows(flow["order"]["outbound_order_id"]),
    }


def test_reverse_is_refused_while_the_order_is_loaded(
    client, auth_headers, monkeypatch
):
    flow = _outbound_ticket(client, auth_headers, monkeypatch)
    loaded = _load(client, auth_headers, flow["order"]["outbound_order_id"])
    assert loaded["order"]["status"] == "LOADED"
    snapshot = _gate_snapshot(flow)

    response = _reverse(client, auth_headers, flow["task"]["task_id"])

    assert response.status_code == 409, response.get_json()
    body = response.get_json()
    assert body["error"] == "outbound_order_loaded"
    assert body["message"] == "该出库单已装车，请先撤销装车"
    assert body["outbound_order_id"] == flow["order"]["outbound_order_id"]
    assert body["outbound_order_no"] == flow["order"]["outbound_order_no"]
    assert body["status"] == "LOADED"

    # Counter-proof: a refused reversal changes nothing at all.
    assert _gate_snapshot(flow) == snapshot
    assert snapshot["task_status"] == "OUTBOUND"
    assert snapshot["ticket"][0] == "OUTBOUND"
    assert snapshot["reversals"] == []
    assert _sql(
        """
        SELECT COUNT(*)
          FROM audit_log
         WHERE action_type = 'SHIPYARD_OUTBOUND_REVERSED'
        """
    )[0][0] == 0


def test_reverse_still_fails_when_only_the_order_status_says_loaded(
    client, auth_headers, monkeypatch
):
    flow = _outbound_ticket(client, auth_headers, monkeypatch)
    _load(client, auth_headers, flow["order"]["outbound_order_id"])
    # Defence in depth: the gate also trusts the order status, so a missing
    # (or damaged) loading row cannot silently reopen reversal.
    _execute(
        "DELETE FROM shipyard_outbound_loading_confirmations"
        " WHERE outbound_order_id = %s",
        (flow["order"]["outbound_order_id"],),
    )

    response = _reverse(client, auth_headers, flow["task"]["task_id"])

    assert response.status_code == 409, response.get_json()
    assert response.get_json()["error"] == "outbound_order_loaded"
    assert response.get_json()["status"] == "LOADED"
    assert _reversal_rows(flow["task"]["task_id"]) == []


def test_reverse_works_again_after_the_loading_is_voided(
    client, auth_headers, monkeypatch
):
    flow = _outbound_ticket(client, auth_headers, monkeypatch)
    _load(client, auth_headers, flow["order"]["outbound_order_id"])
    assert _reverse(
        client, auth_headers, flow["task"]["task_id"]
    ).status_code == 409

    unloaded = _unload(
        client, auth_headers, flow["order"]["outbound_order_id"]
    )
    assert unloaded.status_code == 200, unloaded.get_json()
    assert unloaded.get_json()["order"]["status"] == "OUTBOUND"
    rows = _loading_rows(flow["order"]["outbound_order_id"])
    assert len(rows) == 1
    assert rows[0][1] is not None

    response = _reverse(client, auth_headers, flow["task"]["task_id"])

    assert response.status_code == 200, response.get_json()
    payload = response.get_json()
    assert payload["task"]["status"] == "REVERSED"
    assert payload["reversal"]["status"] == "ACTIVE"
    assert _sql(
        "SELECT status FROM shipyard_cargo_tickets WHERE ticket_id = %s",
        (flow["ticket"]["ticket_id"],),
    )[0][0] == "EXCEPTION"


def test_reverse_without_loading_keeps_the_b48_payload(
    client, auth_headers, monkeypatch
):
    flow = _outbound_ticket(client, auth_headers, monkeypatch)

    response = _reverse(
        client, auth_headers, flow["task"]["task_id"], reason="客户要求撤回"
    )

    assert response.status_code == 200, response.get_json()
    payload = response.get_json()
    assert set(payload) == {"reversal", "task"}
    assert set(payload["task"]) == {"task_id", "task_no", "status"}
    assert payload["task"]["status"] == "REVERSED"
    assert set(payload["reversal"]) == {
        "reversal_id",
        "status",
        "warehouse_id",
        "ticket_id",
        "ticket_no",
        "task_id",
        "task_no",
        "outbound_order_id",
        "outbound_order_no",
        "reason",
        "reversed_by",
        "created_at",
        "resolved_by",
        "resolved_at",
        "note",
        "pending_days",
        "planned_quantity",
    }
    assert payload["reversal"]["reason"] == "客户要求撤回"
    assert _loading_rows(flow["order"]["outbound_order_id"]) == []
