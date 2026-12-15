"""Shipyard cycle counts: create, record, submit, approve, cancel (B28)."""

import uuid
from io import BytesIO

from db_test_context import get_raw_connection
from shipyard.helpers import (
    PNG_BYTES,
    confirm_manifest,
    create_binding,
    create_zone_mapping,
    first_bin,
    single_line_manifest_bytes,
    upload_manifest,
)

from services.shipyard import receipt_service
from services.shipyard.label_ocr import LabelOcrResult

COUNTS_URL = "/api/shipyard/inventory/counts"
COUNT_URL = "/api/shipyard/inventory/counts/{count_id}"
LINES_URL = "/api/shipyard/inventory/counts/{count_id}/lines"
SUBMIT_URL = "/api/shipyard/inventory/counts/{count_id}/submit"
APPROVE_URL = "/api/shipyard/inventory/counts/{count_id}/approve"
CANCEL_URL = "/api/shipyard/inventory/counts/{count_id}/cancel"
SUFFIXES = ("1-1", "1-2")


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


def _zone_of_bin(bin_id):
    return _sql(
        """
        SELECT b.zone_id, z.zone_code, z.zone_name
          FROM bins b
          JOIN zones z ON z.zone_id = b.zone_id
         WHERE b.bin_id = %s
        """,
        (bin_id,),
    )[0]


def _stocked_ticket(client, headers, monkeypatch, *, quantity):
    """Receive one whole ticket so it sits IN_STOCK in the first bin."""
    bin_id, _bin_code, _zone_code = first_bin()
    ship_no = f"C{uuid.uuid4().hex[:8].upper()}"
    material_code = f"MAT-{ship_no}"
    create_binding(client, headers, ship_no, drawing="D-001")
    create_zone_mapping(client, headers, ship_no)
    preview = upload_manifest(
        client,
        headers,
        single_line_manifest_bytes(
            ship_no,
            quantity=quantity,
            drawing="D-001",
            material_code=material_code,
            item_name="船用支架",
            item_spec="S-CNT",
        ),
        manifest_no=f"IN-CNT-{uuid.uuid4().hex[:10]}",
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

    ocr = [
        _ocr(
            {
                "ship_no": ship_no,
                "engineering_no": ship_no,
                "production_drawing_no": "D-001",
                "material_code": material_code,
                "item_name": "船用支架",
                "item_spec": "S-CNT",
                "batch_no": f"{ship_no}-BATCH-1",
                "tag_suffix": suffix,
                "label_quantity": str(quantity),
            }
        )
        for suffix in SUFFIXES
    ]
    monkeypatch.setattr(
        receipt_service,
        "recognize_label_image",
        lambda _content: ocr.pop(0),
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
            "received_quantity": quantity,
            "pallets": pallets,
        },
        headers=headers,
    )
    assert receipt.status_code == 200, receipt.get_json()
    assert receipt.get_json()["ticket"]["status"] == "IN_STOCK"
    return {**ticket, **receipt.get_json()["ticket"], "bin_id": bin_id}


def _expected_ticket(client, headers):
    """Confirm a manifest without receiving: the ticket stays EXPECTED."""
    ship_no = f"E{uuid.uuid4().hex[:8].upper()}"
    create_binding(client, headers, ship_no, drawing="D-001")
    create_zone_mapping(client, headers, ship_no)
    preview = upload_manifest(
        client,
        headers,
        single_line_manifest_bytes(
            ship_no,
            quantity=3,
            drawing="D-001",
            material_code=f"MAT-{ship_no}",
            item_name="船用支架",
            item_spec="S-CNT",
        ),
        manifest_no=f"IN-CNT-{uuid.uuid4().hex[:10]}",
    )
    assert preview.status_code == 201, preview.get_json()
    confirmed = confirm_manifest(
        client,
        headers,
        preview.get_json()["manifest"]["manifest_id"],
    )
    return confirmed["tickets"][0]


def _create_count(client, headers, zone_id, note=None, warehouse_id=1):
    body = {"warehouse_id": warehouse_id, "zone_id": zone_id}
    if note is not None:
        body["note"] = note
    return client.post(COUNTS_URL, json=body, headers=headers)


def _record(client, headers, count_id, entries, warehouse_id=1):
    return client.put(
        f"{LINES_URL.format(count_id=count_id)}?warehouse_id={warehouse_id}",
        json={"lines": entries},
        headers=headers,
    )


def _submit(client, headers, count_id, warehouse_id=1):
    return client.post(
        f"{SUBMIT_URL.format(count_id=count_id)}?warehouse_id={warehouse_id}",
        headers=headers,
    )


def _approve(client, headers, count_id, warehouse_id=1):
    return client.post(
        f"{APPROVE_URL.format(count_id=count_id)}?warehouse_id={warehouse_id}",
        headers=headers,
    )


def _cancel(client, headers, count_id, warehouse_id=1):
    return client.post(
        f"{CANCEL_URL.format(count_id=count_id)}?warehouse_id={warehouse_id}",
        headers=headers,
    )


def _count_row(count_id):
    return _sql(
        """
        SELECT status, submitted_by, submitted_at, resolved_by, resolved_at
          FROM shipyard_count_sessions
         WHERE count_id = %s
        """,
        (count_id,),
    )[0]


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
               bin_id, location_path_snapshot, actor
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
    username = f"cnt-{uuid.uuid4().hex[:12]}"
    password = "RoleDemo2026!"
    created = client.post(
        "/api/admin/users",
        json={
            "username": username,
            "password": password,
            "full_name": f"{role} count",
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


def test_create_count_snapshots_only_stocked_tickets(client, auth_headers, monkeypatch):
    stocked = _stocked_ticket(client, auth_headers, monkeypatch, quantity=5)
    pending = _expected_ticket(client, auth_headers)
    zone_id, zone_code, zone_name = _zone_of_bin(stocked["bin_id"])

    response = _create_count(client, auth_headers, zone_id, note="  月度盘点  ")

    assert response.status_code == 201, response.get_json()
    payload = response.get_json()
    session = payload["session"]
    assert session["status"] == "DRAFT"
    assert session["warehouse_id"] == 1
    assert session["zone_id"] == zone_id
    assert session["zone_code"] == zone_code
    assert session["zone_name"] == zone_name
    assert session["note"] == "月度盘点"
    assert session["created_by"] == "admin"
    assert session["line_count"] == 1
    assert session["variance_count"] == 0
    assert session["submitted_at"] is None and session["resolved_at"] is None

    [line] = payload["lines"]
    assert line["ticket_id"] == stocked["ticket_id"]
    assert line["ticket_no"] == stocked["ticket_no"]
    assert line["ticket_id"] != pending["ticket_id"]
    assert line["bin_id"] == stocked["bin_id"]
    assert line["location_path"] == stocked["location_path_snapshot"]
    assert line["expected_quantity"] == "5.000"
    assert line["counted_quantity"] is None
    assert line["variance_quantity"] is None
    assert line["note"] is None


def test_create_count_with_empty_zone_is_allowed(client, auth_headers):
    # Zone 6 (QC) has no bin mapped to a ticket: the session is created with
    # zero lines on purpose, the frontend tells the operator it is empty.
    zone_id = _sql("SELECT zone_id FROM zones WHERE zone_code = 'QC'")[0][0]
    response = _create_count(client, auth_headers, zone_id)
    assert response.status_code == 201, response.get_json()
    payload = response.get_json()
    assert payload["session"]["line_count"] == 0
    assert payload["lines"] == []


def test_create_count_rejects_zone_of_another_warehouse(client, auth_headers):
    zone_id = _sql("SELECT zone_id FROM zones WHERE zone_code = 'RCV'")[0][0]
    other_user = _create_role_user(
        client,
        auth_headers,
        role="SHIPYARD_MANAGER",
        page_keys=["inventory"],
        warehouse_ids=[2],
    )
    response = _create_count(
        client, other_user, zone_id, warehouse_id=2
    )
    assert response.status_code == 404, response.get_json()
    assert response.get_json()["error"] == "zone_not_found"


def test_create_count_requires_warehouse_access(client, auth_headers):
    zone_id = _sql("SELECT zone_id FROM zones WHERE zone_code = 'RCV'")[0][0]
    other_user = _create_role_user(
        client,
        auth_headers,
        role="SHIPYARD_MANAGER",
        page_keys=["inventory"],
        warehouse_ids=[2],
    )
    response = _create_count(client, other_user, zone_id, warehouse_id=1)
    assert response.status_code == 403, response.get_json()


def test_mutating_count_endpoints_require_shipyard_manager(client, auth_headers):
    receiver = _create_role_user(
        client,
        auth_headers,
        role="RECEIVER",
        page_keys=["inventory"],
        warehouse_ids=[1],
    )
    zone_id = _sql("SELECT zone_id FROM zones WHERE zone_code = 'RCV'")[0][0]
    response = _create_count(client, receiver, zone_id)
    assert response.status_code == 403, response.get_json()
    assert response.get_json()["error"] == "role_forbidden"


def test_list_counts_filters_status_and_pages(client, auth_headers):
    zone_id = _sql("SELECT zone_id FROM zones WHERE zone_code = 'RCV'")[0][0]
    created = []
    for _ in range(3):
        response = _create_count(client, auth_headers, zone_id)
        assert response.status_code == 201, response.get_json()
        created.append(response.get_json()["session"]["count_id"])
    assert _cancel(client, auth_headers, created[0]).status_code == 200

    all_rows = client.get(f"{COUNTS_URL}?warehouse_id=1", headers=auth_headers)
    assert all_rows.status_code == 200, all_rows.get_json()
    assert all_rows.get_json()["total"] == 3

    draft = client.get(f"{COUNTS_URL}?warehouse_id=1&status=draft", headers=auth_headers)
    assert draft.status_code == 200
    assert draft.get_json()["total"] == 2
    assert {item["count_id"] for item in draft.get_json()["items"]} == set(created[1:])

    cancelled = client.get(
        f"{COUNTS_URL}?warehouse_id=1&status=CANCELLED", headers=auth_headers
    )
    assert cancelled.status_code == 200
    assert cancelled.get_json()["total"] == 1
    assert cancelled.get_json()["items"][0]["count_id"] == created[0]

    page = client.get(
        f"{COUNTS_URL}?warehouse_id=1&limit=1&offset=1", headers=auth_headers
    )
    assert page.status_code == 200
    assert page.get_json()["total"] == 3
    assert len(page.get_json()["items"]) == 1

    assert (
        client.get(f"{COUNTS_URL}?warehouse_id=1&status=LOST", headers=auth_headers)
        .get_json()["error"]
        == "invalid_status"
    )
    assert (
        client.get(f"{COUNTS_URL}?warehouse_id=1&limit=0", headers=auth_headers).status_code
        == 400
    )
    assert (
        client.get(f"{COUNTS_URL}?warehouse_id=1&offset=-1", headers=auth_headers).status_code
        == 400
    )
    missing = client.get(COUNTS_URL, headers=auth_headers)
    assert missing.status_code == 400
    assert missing.get_json()["error"] == "invalid_warehouse_id"


def test_get_count_is_scoped_to_the_warehouse(client, auth_headers):
    zone_id = _sql("SELECT zone_id FROM zones WHERE zone_code = 'RCV'")[0][0]
    created = _create_count(client, auth_headers, zone_id).get_json()["session"]
    other_user = _create_role_user(
        client,
        auth_headers,
        role="SHIPYARD_MANAGER",
        page_keys=["inventory"],
        warehouse_ids=[2],
    )
    detail = client.get(
        f"{COUNT_URL.format(count_id=created['count_id'])}?warehouse_id=2",
        headers=other_user,
    )
    assert detail.status_code == 404, detail.get_json()
    assert detail.get_json()["error"] == "shipyard_count_not_found"

    denied = client.get(
        f"{COUNT_URL.format(count_id=created['count_id'])}?warehouse_id=1",
        headers=other_user,
    )
    assert denied.status_code == 403

    ok = client.get(
        f"{COUNT_URL.format(count_id=created['count_id'])}?warehouse_id=1",
        headers=auth_headers,
    )
    assert ok.status_code == 200
    assert ok.get_json()["session"]["count_id"] == created["count_id"]


def test_record_counted_quantities_on_draft(client, auth_headers, monkeypatch):
    stocked = _stocked_ticket(client, auth_headers, monkeypatch, quantity=5)
    zone_id, _code, _name = _zone_of_bin(stocked["bin_id"])
    payload = _create_count(client, auth_headers, zone_id).get_json()
    line_id = payload["lines"][0]["line_id"]

    response = _record(
        client,
        auth_headers,
        payload["session"]["count_id"],
        [{"line_id": line_id, "counted_quantity": 4, "note": "  现场复核  "}],
    )
    assert response.status_code == 200, response.get_json()
    body = response.get_json()
    assert body["session"]["status"] == "DRAFT"
    [line] = body["lines"]
    assert line["counted_quantity"] == "4.000"
    assert line["variance_quantity"] is None
    assert line["note"] == "现场复核"

    # A null quantity means "not counted yet" and a blank note clears it.
    cleared = _record(
        client,
        auth_headers,
        payload["session"]["count_id"],
        [{"line_id": line_id, "counted_quantity": None, "note": "   "}],
    )
    assert cleared.status_code == 200, cleared.get_json()
    assert cleared.get_json()["lines"][0]["counted_quantity"] is None
    assert cleared.get_json()["lines"][0]["note"] is None


def test_record_lines_rejects_foreign_and_duplicate_lines(
    client, auth_headers, monkeypatch
):
    stocked = _stocked_ticket(client, auth_headers, monkeypatch, quantity=5)
    zone_id, _code, _name = _zone_of_bin(stocked["bin_id"])
    first = _create_count(client, auth_headers, zone_id).get_json()
    second = _create_count(client, auth_headers, zone_id).get_json()
    first_line = first["lines"][0]["line_id"]
    count_id = first["session"]["count_id"]

    foreign = _record(
        client,
        auth_headers,
        count_id,
        [{"line_id": str(uuid.uuid4()), "counted_quantity": 1}],
    )
    assert foreign.status_code == 400, foreign.get_json()
    assert foreign.get_json()["error"] == "invalid_count_line"

    other_count_line = second["lines"][0]["line_id"]
    crossed = _record(
        client,
        auth_headers,
        count_id,
        [{"line_id": other_count_line, "counted_quantity": 1}],
    )
    assert crossed.status_code == 400
    assert crossed.get_json()["error"] == "invalid_count_line"

    duplicated = _record(
        client,
        auth_headers,
        count_id,
        [
            {"line_id": first_line, "counted_quantity": 1},
            {"line_id": first_line, "counted_quantity": 2},
        ],
    )
    assert duplicated.status_code == 400
    assert duplicated.get_json()["error"] == "invalid_count_line"


def test_record_lines_validates_quantities(client, auth_headers, monkeypatch):
    stocked = _stocked_ticket(client, auth_headers, monkeypatch, quantity=5)
    zone_id, _code, _name = _zone_of_bin(stocked["bin_id"])
    payload = _create_count(client, auth_headers, zone_id).get_json()
    count_id = payload["session"]["count_id"]
    line_id = payload["lines"][0]["line_id"]

    for entries in (
        [{"line_id": line_id, "counted_quantity": -1}],
        [{"line_id": line_id, "counted_quantity": "1.2345"}],
        [{"line_id": line_id, "counted_quantity": 1, "unknown": True}],
        [],
    ):
        response = _record(client, auth_headers, count_id, entries)
        assert response.status_code == 400, (entries, response.get_json())
        assert response.get_json()["error"] == "validation_error"

    assert (
        _record(
            client,
            auth_headers,
            str(uuid.uuid4()),
            [{"line_id": line_id, "counted_quantity": 1}],
        ).get_json()["error"]
        == "shipyard_count_not_found"
    )


def test_record_lines_only_on_draft(client, auth_headers, monkeypatch):
    stocked = _stocked_ticket(client, auth_headers, monkeypatch, quantity=5)
    zone_id, _code, _name = _zone_of_bin(stocked["bin_id"])
    payload = _create_count(client, auth_headers, zone_id).get_json()
    count_id = payload["session"]["count_id"]
    line_id = payload["lines"][0]["line_id"]
    assert (
        _record(client, auth_headers, count_id, [{"line_id": line_id, "counted_quantity": 5}])
        .status_code
        == 200
    )
    assert _submit(client, auth_headers, count_id).status_code == 200

    response = _record(
        client, auth_headers, count_id, [{"line_id": line_id, "counted_quantity": 3}]
    )
    assert response.status_code == 409, response.get_json()
    assert response.get_json()["error"] == "count_not_editable"
    assert response.get_json()["status"] == "SUBMITTED"


def test_submit_blocks_on_missing_lines_then_locks(client, auth_headers, monkeypatch):
    first = _stocked_ticket(client, auth_headers, monkeypatch, quantity=5)
    _stocked_ticket(client, auth_headers, monkeypatch, quantity=4)
    zone_id, _code, _name = _zone_of_bin(first["bin_id"])
    payload = _create_count(client, auth_headers, zone_id).get_json()
    count_id = payload["session"]["count_id"]
    assert payload["session"]["line_count"] == 2

    first_line, second_line = payload["lines"][0]["line_id"], payload["lines"][1]["line_id"]
    assert (
        _record(client, auth_headers, count_id, [{"line_id": first_line, "counted_quantity": 5}])
        .status_code
        == 200
    )
    blocked = _submit(client, auth_headers, count_id)
    assert blocked.status_code == 409, blocked.get_json()
    assert blocked.get_json()["error"] == "count_lines_incomplete"
    assert blocked.get_json()["missing_lines"] == 1
    assert blocked.get_json()["line_ids"] == [second_line]

    assert (
        _record(client, auth_headers, count_id, [{"line_id": second_line, "counted_quantity": 4}])
        .status_code
        == 200
    )
    submitted = _submit(client, auth_headers, count_id)
    assert submitted.status_code == 200, submitted.get_json()
    assert submitted.get_json()["session"]["status"] == "SUBMITTED"
    assert submitted.get_json()["session"]["submitted_by"] == "admin"
    assert submitted.get_json()["session"]["submitted_at"] is not None

    again = _submit(client, auth_headers, count_id)
    assert again.status_code == 409
    assert again.get_json()["error"] == "count_state_conflict"


def test_approve_applies_profit_loss_and_skips_zero(
    client, auth_headers, monkeypatch
):
    tickets = [
        _stocked_ticket(client, auth_headers, monkeypatch, quantity=quantity)
        for quantity in (5, 4, 6)
    ]
    zone_id, _code, _name = _zone_of_bin(tickets[0]["bin_id"])
    payload = _create_count(client, auth_headers, zone_id).get_json()
    count_id = payload["session"]["count_id"]
    assert payload["session"]["line_count"] == 3
    lines = {line["ticket_id"]: line for line in payload["lines"]}
    counted = {tickets[0]["ticket_id"]: 7, tickets[1]["ticket_id"]: 2, tickets[2]["ticket_id"]: 6}
    assert (
        _record(
            client,
            auth_headers,
            count_id,
            [
                {
                    "line_id": lines[ticket_id]["line_id"],
                    "counted_quantity": value,
                }
                for ticket_id, value in counted.items()
            ],
        ).status_code
        == 200
    )
    assert _submit(client, auth_headers, count_id).status_code == 200

    response = _approve(client, auth_headers, count_id)
    assert response.status_code == 200, response.get_json()
    body = response.get_json()
    assert body["session"]["status"] == "APPROVED"
    assert body["session"]["resolved_by"] == "admin"
    assert body["session"]["resolved_at"] is not None
    assert body["skipped"] == 1
    assert {item["ticket_no"] for item in body["applied"]} == {
        tickets[0]["ticket_no"],
        tickets[1]["ticket_no"],
    }
    applied = {item["ticket_no"]: item for item in body["applied"]}
    assert applied[tickets[0]["ticket_no"]]["variance"] == "2.000"
    assert applied[tickets[0]["ticket_no"]]["on_hand_quantity"] == "7.000"
    assert applied[tickets[1]["ticket_no"]]["variance"] == "-2.000"
    assert applied[tickets[1]["ticket_no"]]["on_hand_quantity"] == "2.000"

    for index, expected in enumerate(("7.000", "2.000", "6.000")):
        assert str(_ticket_row(tickets[index]["ticket_id"])[1]) == expected
    zero_line = lines[tickets[2]["ticket_id"]]
    assert _sql(
        "SELECT variance_quantity FROM shipyard_count_lines WHERE line_id = %s",
        (zero_line["line_id"],),
    )[0][0] == 0

    profit_ledger = _ledger_rows(tickets[0]["ticket_id"])
    assert [row[0] for row in profit_ledger].count("ADJUSTMENT") == 1
    adjustment = [row for row in profit_ledger if row[0] == "ADJUSTMENT"][0]
    assert str(adjustment[1]) == lines[tickets[0]["ticket_id"]]["line_id"]
    assert str(adjustment[2]) == "2.000"
    assert str(adjustment[3]) == "7.000"
    assert adjustment[4] == tickets[0]["bin_id"]
    assert adjustment[5] == tickets[0]["location_path_snapshot"]
    assert adjustment[6] == "admin"
    assert [row[0] for row in _ledger_rows(tickets[2]["ticket_id"])].count("ADJUSTMENT") == 0

    # The applied session counts as approved: it can no longer be cancelled.
    late_cancel = _cancel(client, auth_headers, count_id)
    assert late_cancel.status_code == 409
    assert late_cancel.get_json()["error"] == "count_state_conflict"

    detail = client.get(
        f"{COUNT_URL.format(count_id=count_id)}?warehouse_id=1", headers=auth_headers
    ).get_json()
    assert detail["session"]["variance_count"] == 2


def test_approve_writes_no_adjustment_before_approval(
    client, auth_headers, monkeypatch
):
    stocked = _stocked_ticket(client, auth_headers, monkeypatch, quantity=5)
    zone_id, _code, _name = _zone_of_bin(stocked["bin_id"])
    payload = _create_count(client, auth_headers, zone_id).get_json()
    count_id = payload["session"]["count_id"]
    assert (
        _record(
            client,
            auth_headers,
            count_id,
            [{"line_id": payload["lines"][0]["line_id"], "counted_quantity": 3}],
        ).status_code
        == 200
    )
    assert _submit(client, auth_headers, count_id).status_code == 200
    # 反证: DRAFT/SUBMITTED never touch the ledger, only approval does.
    assert [row[0] for row in _ledger_rows(stocked["ticket_id"])].count("ADJUSTMENT") == 0
    assert str(_ticket_row(stocked["ticket_id"])[1]) == "5.000"

    assert _approve(client, auth_headers, count_id).status_code == 200
    assert [row[0] for row in _ledger_rows(stocked["ticket_id"])].count("ADJUSTMENT") == 1
    assert str(_ticket_row(stocked["ticket_id"])[1]) == "3.000"


def test_approve_rejects_negative_result(client, auth_headers, monkeypatch):
    stocked = _stocked_ticket(client, auth_headers, monkeypatch, quantity=5)
    zone_id, _code, _name = _zone_of_bin(stocked["bin_id"])
    payload = _create_count(client, auth_headers, zone_id).get_json()
    count_id = payload["session"]["count_id"]
    line_id = payload["lines"][0]["line_id"]
    assert (
        _record(client, auth_headers, count_id, [{"line_id": line_id, "counted_quantity": 3}])
        .status_code
        == 200
    )
    assert _submit(client, auth_headers, count_id).status_code == 200
    # The API refuses negative counts; a hand-written row still must answer
    # 409 instead of tripping the ledger's balance_after CHECK.
    _execute(
        "UPDATE shipyard_count_lines SET counted_quantity = -1 WHERE line_id = %s",
        (line_id,),
    )

    response = _approve(client, auth_headers, count_id)
    assert response.status_code == 409, response.get_json()
    body = response.get_json()
    assert body["error"] == "count_would_go_negative"
    assert body["ticket_no"] == stocked["ticket_no"]
    assert str(_ticket_row(stocked["ticket_id"])[1]) == "5.000"
    assert _count_row(count_id)[0] == "SUBMITTED"
    assert [row[0] for row in _ledger_rows(stocked["ticket_id"])].count("ADJUSTMENT") == 0


def test_approve_and_cancel_require_the_right_state(client, auth_headers, monkeypatch):
    stocked = _stocked_ticket(client, auth_headers, monkeypatch, quantity=5)
    zone_id, _code, _name = _zone_of_bin(stocked["bin_id"])
    draft = _create_count(client, auth_headers, zone_id).get_json()["session"]["count_id"]
    early = _approve(client, auth_headers, draft)
    assert early.status_code == 409
    assert early.get_json()["error"] == "count_state_conflict"

    assert _cancel(client, auth_headers, draft).status_code == 200
    cancelled = _count_row(draft)
    assert cancelled[0] == "CANCELLED"
    assert cancelled[3] == "admin"
    assert cancelled[4] is not None
    assert [row[0] for row in _ledger_rows(stocked["ticket_id"])].count("ADJUSTMENT") == 0

    assert _approve(client, auth_headers, draft).status_code == 409
    assert _cancel(client, auth_headers, draft).status_code == 409
    assert _cancel(client, auth_headers, draft).get_json()["error"] == "count_state_conflict"


def test_cancel_from_submitted_keeps_ledger_clean(client, auth_headers, monkeypatch):
    stocked = _stocked_ticket(client, auth_headers, monkeypatch, quantity=5)
    zone_id, _code, _name = _zone_of_bin(stocked["bin_id"])
    payload = _create_count(client, auth_headers, zone_id).get_json()
    count_id = payload["session"]["count_id"]
    assert (
        _record(
            client,
            auth_headers,
            count_id,
            [{"line_id": payload["lines"][0]["line_id"], "counted_quantity": 8}],
        ).status_code
        == 200
    )
    assert _submit(client, auth_headers, count_id).status_code == 200

    response = _cancel(client, auth_headers, count_id)
    assert response.status_code == 200, response.get_json()
    assert response.get_json()["session"]["status"] == "CANCELLED"
    assert _count_row(count_id)[1] == "admin"  # submitted_by is kept
    assert str(_ticket_row(stocked["ticket_id"])[1]) == "5.000"
    assert [row[0] for row in _ledger_rows(stocked["ticket_id"])].count("ADJUSTMENT") == 0


def test_approve_refuses_ticket_that_left_the_floor(client, auth_headers, monkeypatch):
    stocked = _stocked_ticket(client, auth_headers, monkeypatch, quantity=5)
    zone_id, _code, _name = _zone_of_bin(stocked["bin_id"])
    payload = _create_count(client, auth_headers, zone_id).get_json()
    count_id = payload["session"]["count_id"]
    assert (
        _record(
            client,
            auth_headers,
            count_id,
            [{"line_id": payload["lines"][0]["line_id"], "counted_quantity": 5}],
        ).status_code
        == 200
    )
    assert _submit(client, auth_headers, count_id).status_code == 200
    # D-17: outbound during a count is not blocked. By approval time the
    # ticket is gone, so the counted quantity no longer applies.
    _execute(
        "UPDATE shipyard_cargo_tickets"
        "   SET status = 'OUTBOUND', on_hand_quantity = 0"
        " WHERE ticket_id = %s",
        (stocked["ticket_id"],),
    )

    response = _approve(client, auth_headers, count_id)
    assert response.status_code == 409, response.get_json()
    body = response.get_json()
    assert body["error"] == "count_state_conflict"
    assert body["ticket_no"] == stocked["ticket_no"]
    assert body["status"] == "OUTBOUND"
    assert str(_ticket_row(stocked["ticket_id"])[1]) == "0.000"
    assert _count_row(count_id)[0] == "SUBMITTED"
