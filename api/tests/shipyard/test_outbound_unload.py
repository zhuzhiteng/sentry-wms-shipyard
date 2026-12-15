"""Unload a loaded outbound order (撤装车, B41 / D-26)."""

import uuid
from io import BytesIO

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

UNLOAD_URL = "/api/shipyard/outbound/orders/{order_id}/unload"
LOADING_URL = "/api/shipyard/outbound/orders/{order_id}/loading"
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


def _loaded_order(client, headers, monkeypatch, *, load=True, loading_key=None):
    """Drive one order to LOADED through the public API.

    Unloading only makes sense after a real loading confirmation, so the
    fixture builds the whole chain instead of seeding a fake status.
    ``load=False`` stops one step earlier, at OUTBOUND, for the case where
    nothing has been loaded yet.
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
            material_code="MAT-UNL",
            item_name="船用支架",
            item_spec="S-UNL",
        ),
        manifest_no=f"IN-UNL-{uuid.uuid4().hex[:10]}",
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
                "material_code": "MAT-UNL",
                "item_name": "船用支架",
                "item_spec": "S-UNL",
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
    ticket = {**ticket, **receipt.get_json()["ticket"]}

    outbound_preview = upload_outbound_manifest(
        client,
        headers,
        outbound_manifest_bytes(
            ship_no=ship_no,
            material_code="MAT-UNL",
            item_name="船用支架",
            item_spec="S-UNL",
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
                "material_code": "MAT-UNL",
                "item_name": "船用支架",
                "item_spec": "S-UNL",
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
            "client_device_id": "TEST-UNL",
            "pallets": evidence,
        },
        headers=headers,
    )
    assert outbound.status_code == 200, outbound.get_json()
    assert outbound.get_json()["order"]["status"] == "OUTBOUND"

    order_id = order["order"]["outbound_order_id"]
    if not load:
        return {
            "ship_no": ship_no,
            "ticket": ticket,
            "task": task,
            "order": outbound.get_json()["order"],
            "loading": None,
            "loading_key": None,
        }
    loaded = _load(client, headers, order_id, key=loading_key)
    assert loaded["order"]["status"] == "LOADED"
    return {
        "ship_no": ship_no,
        "ticket": ticket,
        "task": task,
        "order": loaded["order"],
        "loading": loaded["order"]["loading"],
        "loading_key": loading_key,
    }


def _load(client, headers, outbound_order_id, key=None):
    response = client.post(
        LOADING_URL.format(order_id=outbound_order_id),
        json={
            "idempotency_key": key or f"loading-{uuid.uuid4()}",
            "client_device_id": "WX-UNL",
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


def _confirmation_rows(loading_confirmation_id):
    return _sql(
        """
        SELECT voided_at, voided_by, void_reason, loaded_by, loaded_at
          FROM shipyard_outbound_loading_confirmations
         WHERE loading_confirmation_id = %s
        """,
        (loading_confirmation_id,),
    )


def _ticket_snapshot(ticket_id):
    return _sql(
        """
        SELECT status, declared_quantity, received_quantity, on_hand_quantity
          FROM shipyard_cargo_tickets
         WHERE ticket_id = %s
        """,
        (ticket_id,),
    )[0]


def _ledger_count(ticket_id):
    return _sql(
        "SELECT COUNT(*) FROM shipyard_stock_ledger WHERE ticket_id = %s",
        (ticket_id,),
    )[0][0]


def test_unload_voids_loading_and_returns_order_to_outbound(
    client, auth_headers, monkeypatch
):
    flow = _loaded_order(client, auth_headers, monkeypatch)
    order_id = flow["order"]["outbound_order_id"]

    response = _unload(
        client,
        auth_headers,
        order_id,
        reason="  车走错了，需要卸货  ",
    )

    assert response.status_code == 200, response.get_json()
    payload = response.get_json()
    assert set(payload) == {"order", "unload"}
    assert payload["order"]["status"] == "OUTBOUND"
    assert payload["order"]["loading"] is None
    assert payload["unload"]["confirmation_id"] == (
        flow["loading"]["loading_confirmation_id"]
    )
    assert payload["unload"]["voided_at"]

    order_status = _sql(
        "SELECT status FROM shipyard_outbound_orders"
        " WHERE outbound_order_id = %s",
        (order_id,),
    )[0][0]
    assert order_status == "OUTBOUND"

    rows = _confirmation_rows(flow["loading"]["loading_confirmation_id"])
    assert len(rows) == 1
    voided_at, voided_by, void_reason, loaded_by, loaded_at = rows[0]
    assert voided_at is not None
    assert voided_by == "admin"
    assert void_reason == "车走错了，需要卸货"
    # The original loading record keeps who loaded it and when.
    assert loaded_by == "admin"
    assert loaded_at is not None

    audit = _sql(
        """
        SELECT entity_type, warehouse_id, user_id, details
          FROM audit_log
         WHERE action_type = 'SHIPYARD_OUTBOUND_UNLOADED'
           AND details->>'loading_confirmation_id' = %s
        """,
        (flow["loading"]["loading_confirmation_id"],),
    )
    assert len(audit) == 1
    assert audit[0][0] == "shipyard_outbound_order"
    assert audit[0][1] == 1
    assert audit[0][2] == "admin"
    details = audit[0][3]
    assert details["outbound_order_id"] == order_id
    assert details["outbound_order_no"] == flow["order"]["outbound_order_no"]
    assert details["reason"] == "车走错了，需要卸货"
    assert details["previous_status"] == "LOADED"
    assert details["loaded_by"] == "admin"
    assert details["loaded_at"]
    assert details["voided_at"]


def test_unload_rejects_an_order_that_is_not_loaded(
    client, auth_headers, monkeypatch
):
    flow = _loaded_order(client, auth_headers, monkeypatch)
    order_id = flow["order"]["outbound_order_id"]
    assert _unload(client, auth_headers, order_id).status_code == 200

    response = _unload(client, auth_headers, order_id)

    assert response.status_code == 409, response.get_json()
    body = response.get_json()
    assert body["error"] == "outbound_order_not_loaded"
    assert body["status"] == "OUTBOUND"
    # Only the first unload voided anything.
    rows = _sql(
        """
        SELECT COUNT(*)
          FROM shipyard_outbound_loading_confirmations
         WHERE outbound_order_id = %s
           AND voided_at IS NOT NULL
        """,
        (order_id,),
    )
    assert rows[0][0] == 1


def test_unload_rejects_an_order_that_was_never_loaded(
    client, auth_headers, monkeypatch
):
    flow = _loaded_order(client, auth_headers, monkeypatch, load=False)
    order_id = flow["order"]["outbound_order_id"]
    assert flow["order"]["status"] == "OUTBOUND"

    response = _unload(client, auth_headers, order_id)

    assert response.status_code == 409, response.get_json()
    assert response.get_json()["error"] == "outbound_order_not_loaded"
    assert response.get_json()["status"] == "OUTBOUND"
    assert _sql(
        "SELECT COUNT(*) FROM audit_log"
        " WHERE action_type = 'SHIPYARD_OUTBOUND_UNLOADED'"
        "   AND details->>'outbound_order_id' = %s",
        (order_id,),
    )[0][0] == 0


def test_unload_does_not_touch_tickets_or_stock(
    client, auth_headers, monkeypatch
):
    flow = _loaded_order(client, auth_headers, monkeypatch)
    ticket_id = flow["ticket"]["ticket_id"]
    before = _ticket_snapshot(ticket_id)
    ledger_before = _ledger_count(ticket_id)
    pallets_before = _sql(
        """
        SELECT COUNT(*), COUNT(DISTINCT ticket_id)
          FROM shipyard_pallet_units
         WHERE ticket_id = %s
        """,
        (ticket_id,),
    )[0][0]

    assert _unload(
        client, auth_headers, flow["order"]["outbound_order_id"]
    ).status_code == 200

    assert _ticket_snapshot(ticket_id) == before
    assert _ledger_count(ticket_id) == ledger_before
    assert _sql(
        """
        SELECT COUNT(*), COUNT(DISTINCT ticket_id)
          FROM shipyard_pallet_units
         WHERE ticket_id = %s
        """,
        (ticket_id,),
    )[0][0] == pallets_before


def test_order_can_be_loaded_again_after_unload(
    client, auth_headers, monkeypatch
):
    flow = _loaded_order(
        client,
        auth_headers,
        monkeypatch,
        loading_key="loading-replay-key-001",
    )
    order_id = flow["order"]["outbound_order_id"]
    first_key = flow["loading_key"]
    assert _unload(client, auth_headers, order_id).status_code == 200

    # Replaying the very same idempotency key must work: the voided row is
    # excluded from both unique rules.
    reloaded = _load(client, auth_headers, order_id, key=first_key)

    assert reloaded["order"]["status"] == "LOADED"
    assert reloaded["order"]["loading"]["loading_confirmation_id"] != (
        flow["loading"]["loading_confirmation_id"]
    )
    # The voided confirmation must not duplicate the task rows.
    assert len(reloaded["tasks"]) == 1
    assert len(reloaded["lines"]) == 1

    rows = _sql(
        """
        SELECT loading_confirmation_id, voided_at, void_reason
          FROM shipyard_outbound_loading_confirmations
         WHERE outbound_order_id = %s
         ORDER BY loaded_at
        """,
        (order_id,),
    )
    assert len(rows) == 2
    assert str(rows[0][0]) == flow["loading"]["loading_confirmation_id"]
    assert rows[0][1] is not None
    assert rows[0][2] == "车走错了，需要卸货"
    assert str(rows[1][0]) == (
        reloaded["order"]["loading"]["loading_confirmation_id"]
    )
    assert rows[1][1] is None
    assert rows[1][2] is None


def test_unload_is_scoped_to_the_order_warehouse_and_role(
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
    denied = _unload(client, other_warehouse_user, order_id)
    assert denied.status_code == 403, denied.get_json()

    receiver = _create_role_user(
        client,
        auth_headers,
        role="RECEIVER",
        page_keys=["shipyard-outbound"],
        warehouse_ids=[1],
    )
    forbidden = _unload(client, receiver, order_id)
    assert forbidden.status_code == 403, forbidden.get_json()
    assert forbidden.get_json()["error"] == "role_forbidden"

    unknown = _unload(client, auth_headers, uuid.uuid4())
    assert unknown.status_code == 404, unknown.get_json()
    assert unknown.get_json()["error"] == "outbound_order_not_found"

    # Nothing was voided by any of the rejected calls.
    assert _confirmation_rows(
        flow["loading"]["loading_confirmation_id"]
    )[0][0] is None


def test_unload_body_accepts_only_a_reason(client, auth_headers, monkeypatch):
    flow = _loaded_order(client, auth_headers, monkeypatch)
    order_id = flow["order"]["outbound_order_id"]

    blank = client.post(
        UNLOAD_URL.format(order_id=order_id), json={"reason": "   "}, headers=auth_headers
    )
    assert blank.status_code == 400, blank.get_json()
    assert blank.get_json()["error"] == "validation_error"

    missing = client.post(
        UNLOAD_URL.format(order_id=order_id), json={}, headers=auth_headers
    )
    assert missing.status_code == 400, missing.get_json()
    assert missing.get_json()["error"] == "validation_error"

    extra = client.post(
        UNLOAD_URL.format(order_id=order_id),
        json={"reason": "卸货", "location": "A-01"},
        headers=auth_headers,
    )
    assert extra.status_code == 400, extra.get_json()
    assert extra.get_json()["details"][0]["type"] == "extra_forbidden"
    assert extra.get_json()["details"][0]["loc"] == ["location"]

    too_long = client.post(
        UNLOAD_URL.format(order_id=order_id),
        json={"reason": "x" * 501},
        headers=auth_headers,
    )
    assert too_long.status_code == 400, too_long.get_json()

    # The order is still LOADED: no rejected call changed anything.
    assert _sql(
        "SELECT status FROM shipyard_outbound_orders"
        " WHERE outbound_order_id = %s",
        (order_id,),
    )[0][0] == "LOADED"


def _login(client, username, password):
    response = client.post(
        "/api/auth/login",
        json={"username": username, "password": password},
    )
    assert response.status_code == 200, response.get_json()
    return {"Authorization": f"Bearer {response.get_json()['token']}"}


def _create_role_user(client, admin_headers, *, role, page_keys, warehouse_ids):
    username = f"unl-{uuid.uuid4().hex[:12]}"
    password = "RoleDemo2026!"
    created = client.post(
        "/api/admin/users",
        json={
            "username": username,
            "password": password,
            "full_name": f"{role} unload",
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
