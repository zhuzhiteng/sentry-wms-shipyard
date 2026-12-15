"""B39: receiving-time ticket splits (D-25).

One inbound line may own several cargo tickets. A receipt that does not fit
the source bin splits the pallets that go elsewhere into a new ticket with its
own bin, and the source keeps only the rest. The line's plan is preserved:
the tickets' declared quantities always add up to the line's.

Red-first: before 097 the receipt endpoint had no ``splits`` field at all and
``shipyard_cargo_tickets`` allowed exactly one ticket per line.
"""

import uuid
from io import BytesIO
from types import SimpleNamespace

from db_test_context import get_raw_connection

from constants import SHIPYARD_BINDING_MATCHED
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
from services.shipyard.outbound_manifest_service import _allocate_line_tasks

MANUFACTURER = "测试船舶配件有限公司"
MATERIAL_CODE = "MAT-SPLIT"
ITEM_NAME = "船用支架"
ITEM_SPEC = "S-SPLIT"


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


def _confirmed_ticket(
    client,
    headers,
    ship_no,
    *,
    quantity=4,
    pallet_count=2,
    material_code=MATERIAL_CODE,
    item_name=ITEM_NAME,
    item_spec=ITEM_SPEC,
):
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
            item_name=item_name,
            item_spec=item_spec,
        ),
        manifest_no=f"IN-SPLIT-{uuid.uuid4().hex[:10]}",
    )
    assert preview.status_code == 201, preview.get_json()
    manifest_id = preview.get_json()["manifest"]["manifest_id"]
    confirmed = confirm_manifest(client, headers, manifest_id)
    ticket = confirmed["tickets"][0]
    # Payload names the tests below read directly.
    ticket["ship_no"] = ship_no
    ticket["bin_id"] = ticket["assigned_bin_id"]
    _sql(
        "UPDATE shipyard_cargo_tickets SET expected_pallet_count = %s "
        " WHERE ticket_id = %s",
        (pallet_count, ticket["ticket_id"]),
    )
    return manifest_id, ticket


def _labels(ship_no, suffixes, *, quantity):
    return [
        LabelOcrResult(
            provider="baidu",
            raw_text="",
            raw_lines=[],
            fields={
                "ship_no": ship_no,
                "engineering_no": ship_no,
                "production_drawing_no": "D-001",
                "material_code": MATERIAL_CODE,
                "item_name": ITEM_NAME,
                "item_spec": ITEM_SPEC,
                "batch_no": f"{ship_no}-BATCH-1",
                "tag_suffix": suffix,
                "label_quantity": str(quantity),
            },
            confidence=0.98,
        )
        for suffix in suffixes
    ]


def _recognize(client, headers, ticket_id, monkeypatch, labels):
    monkeypatch.setattr(
        receipt_service,
        "recognize_label_image",
        lambda _content: labels.pop(0),
    )
    evidence = []
    for index in range(len(labels)):
        response = client.post(
            f"/api/shipyard/inbound/tickets/{ticket_id}/label-recognition",
            data={"file": (BytesIO(PNG_BYTES), f"label-{index}.png")},
            content_type="multipart/form-data",
            headers=headers,
        )
        assert response.status_code == 201, response.get_json()
        data = response.get_json()
        evidence.append(
            {
                "tag_suffix": data["recognized"]["tag_suffix"],
                "label_recognition_id": data["recognition"]["recognition_id"],
                "photo_id": data["photo"]["photo_id"],
            }
        )
    return evidence


def _receipt(client, headers, ticket_id, *, quantity, evidence, key, splits=None):
    body = {
        "idempotency_key": key,
        "received_quantity": quantity,
        "client_device_id": "WX-TEST",
        "pallets": evidence,
    }
    if splits is not None:
        body["splits"] = splits
    return client.post(
        f"/api/shipyard/inbound/tickets/{ticket_id}/receipts",
        json=body,
        headers=headers,
    )


def _free_bin(*, exclude_zone_id=None, exclude_bin_id=None):
    rows = _sql(
        """
        SELECT b.bin_id, b.bin_code, b.zone_id, z.zone_code
          FROM bins b
          JOIN zones z ON z.zone_id = b.zone_id
         WHERE b.warehouse_id = 1
           AND COALESCE(b.is_active, TRUE)
           AND (%s IS NULL OR z.zone_id <> %s)
           AND (%s IS NULL OR b.bin_id <> %s)
         ORDER BY b.bin_id
        """,
        (exclude_zone_id, exclude_zone_id, exclude_bin_id, exclude_bin_id),
    )
    assert rows, "seed data must carry at least two bins"
    return rows[0]


def _zone_of_bin(bin_id):
    return _sql_one("SELECT zone_id FROM bins WHERE bin_id = %s", (bin_id,))[0]


def _split(bin_id, suffixes, reason="目标区域放不下"):
    return {
        "bin_id": bin_id,
        "tag_suffixes": list(suffixes),
        "reason": reason,
    }


def _tickets_of_line(inbound_line_id):
    return _sql(
        """
        SELECT ticket_id, ticket_no, part_index, split_from_ticket_id,
               declared_quantity, received_quantity, on_hand_quantity,
               assigned_bin_id, expected_pallet_count, status, shortage_status,
               stock_lot_number
          FROM shipyard_cargo_tickets
         WHERE inbound_line_id = %s
         ORDER BY part_index
        """,
        (inbound_line_id,),
    )


def _ticket_row(ticket_id):
    return _sql_one(
        """
        SELECT declared_quantity, received_quantity, on_hand_quantity,
               assigned_bin_id, expected_pallet_count, status
          FROM shipyard_cargo_tickets
         WHERE ticket_id = %s
        """,
        (ticket_id,),
    )


def _split_receipt(client, headers, monkeypatch, *, quantity=4, pallet_count=2):
    """Ticket with ``quantity`` over ``pallet_count`` pallets, first receipt split."""

    ship_no = f"H{uuid.uuid4().hex[:8].upper()}"
    manifest_id, ticket = _confirmed_ticket(
        client,
        headers,
        ship_no,
        quantity=quantity,
        pallet_count=pallet_count,
    )
    suffixes = [f"1-{index}" for index in range(1, pallet_count + 1)]
    evidence = _recognize(
        client,
        headers,
        ticket["ticket_id"],
        monkeypatch,
        _labels(ship_no, suffixes, quantity=quantity),
    )
    return manifest_id, ticket, suffixes, evidence


def test_split_one_group_creates_ticket_record_and_audit(client, auth_headers, monkeypatch):
    manifest_id, ticket, suffixes, evidence = _split_receipt(
        client, auth_headers, monkeypatch
    )
    target = _free_bin(exclude_bin_id=ticket["bin_id"])
    key = f"receipt-split-{uuid.uuid4()}"
    response = _receipt(
        client,
        auth_headers,
        ticket["ticket_id"],
        quantity=4,
        evidence=evidence,
        key=key,
        splits=[_split(target[0], ["1-2"], "B 区放不下")],
    )
    assert response.status_code == 200, response.get_json()
    data = response.get_json()

    assert data["receipt"]["received_quantity"] == "2.000"
    assert data["receipt"]["balance_after"] == "2.000"
    assert data["ticket"]["declared_quantity"] == "2.000"
    assert data["ticket"]["status"] == "IN_STOCK"
    assert data["ticket"]["on_hand_quantity"] == "2.000"
    assert len(data["splits"]) == 1
    split = data["splits"][0]
    assert split["quantity"] == "2.000"
    assert split["pallet_count"] == 1
    assert split["source_balance_after"] == "2.000"
    assert split["bin_code"] == target[1]
    assert split["part_index"] == 2
    assert split["reason"] == "B 区放不下"

    source = _ticket_row(ticket["ticket_id"])
    assert source[0] == 2 and source[1] == 2 and source[2] == 2
    assert source[4] == 1  # expected_pallet_count follows the moved pallet
    new = _sql_one(
        """
        SELECT declared_quantity, received_quantity, on_hand_quantity,
               assigned_bin_id, status, stock_lot_number,
               split_from_ticket_id, expected_pallet_count, part_index, item_id
          FROM shipyard_cargo_tickets
         WHERE ticket_id = %s
        """,
        (split["new_ticket_id"],),
    )
    assert new[0] == 2 and new[1] == 2 and new[2] == 2
    assert new[3] == target[0]
    assert new[4] == "IN_STOCK"
    assert str(new[6]) == ticket["ticket_id"]
    assert new[7] == 1 and new[8] == 2

    pallets = dict(
        _sql(
            "SELECT tag_suffix, ticket_id FROM shipyard_pallet_units "
            " WHERE ticket_id IN (%s, %s) ORDER BY tag_suffix",
            (ticket["ticket_id"], split["new_ticket_id"]),
        )
    )
    assert {suffix: str(ticket_id) for suffix, ticket_id in pallets.items()} == {
        "1-1": ticket["ticket_id"],
        "1-2": split["new_ticket_id"],
    }

    stored = _sql_one(
        """
        SELECT quantity, pallet_count, source_balance_after, reason, split_by
          FROM shipyard_ticket_splits WHERE split_id = %s
        """,
        (split["split_id"],),
    )
    assert stored[0] == 2 and stored[1] == 1 and stored[2] == 2
    assert stored[3] == "B 区放不下"

    audit = _sql(
        """
        SELECT details FROM audit_log
         WHERE action_type = 'SHIPYARD_TICKET_SPLIT'
           AND details->>'split_id' = %s
        """,
        (split["split_id"],),
    )
    assert len(audit) == 1
    assert audit[0][0]["quantity"] == "2.000"
    assert audit[0][0]["tag_suffixes"] == ["1-2"]

    ledger = _sql(
        "SELECT quantity_delta, balance_after FROM shipyard_stock_ledger "
        " WHERE source_type = 'RECEIPT' AND source_id = %s",
        (data["receipt"]["receipt_id"],),
    )
    assert [tuple(row) for row in ledger] == [(2, 2)]

    line = _sql_one(
        "SELECT status FROM shipyard_inbound_lines WHERE line_id = "
        "(SELECT inbound_line_id FROM shipyard_cargo_tickets WHERE ticket_id = %s)",
        (ticket["ticket_id"],),
    )
    assert line[0] == "RECEIVED"
    manifest = _sql_one(
        "SELECT status FROM shipyard_inbound_manifests WHERE manifest_id = %s",
        (manifest_id,),
    )
    assert manifest[0] == "CLOSED"


def test_split_two_groups_keeps_line_total_and_increments_part_index(
    client, auth_headers, monkeypatch
):
    manifest_id, ticket, suffixes, evidence = _split_receipt(
        client, auth_headers, monkeypatch, quantity=6, pallet_count=3
    )
    first = _free_bin(exclude_bin_id=ticket["bin_id"])
    second = _free_bin(exclude_bin_id=first[0])
    response = _receipt(
        client,
        auth_headers,
        ticket["ticket_id"],
        quantity=6,
        evidence=evidence,
        key=f"receipt-split2-{uuid.uuid4()}",
        splits=[
            _split(first[0], ["1-2"]),
            _split(second[0], ["1-3"]),
        ],
    )
    assert response.status_code == 200, response.get_json()
    data = response.get_json()
    assert [item["quantity"] for item in data["splits"]] == ["2.000", "2.000"]
    assert [item["part_index"] for item in data["splits"]] == [2, 3]
    assert data["ticket"]["declared_quantity"] == "2.000"

    line_id = _sql_one(
        "SELECT line_id FROM shipyard_inbound_lines WHERE manifest_id = %s",
        (manifest_id,),
    )[0]
    tickets = _tickets_of_line(line_id)
    assert [row[2] for row in tickets] == [1, 2, 3]
    assert sum(row[4] for row in tickets) == 6
    assert sum(row[5] for row in tickets) == 6
    assert {row[7] for row in tickets} == {
        ticket["bin_id"],
        first[0],
        second[0],
    }
    assert len({row[11] for row in tickets}) == 3  # one stock lot per ticket


def test_split_last_pallet_takes_the_rounding_remainder(
    client, auth_headers, monkeypatch
):
    manifest_id, ticket, suffixes, evidence = _split_receipt(
        client, auth_headers, monkeypatch, quantity=5, pallet_count=3
    )
    target = _free_bin(exclude_bin_id=ticket["bin_id"])
    response = _receipt(
        client,
        auth_headers,
        ticket["ticket_id"],
        quantity=5,
        evidence=evidence,
        key=f"receipt-split-round-{uuid.uuid4()}",
        splits=[_split(target[0], ["1-3"])],
    )
    assert response.status_code == 200, response.get_json()
    data = response.get_json()
    # 5 / 3 -> 1.666 + 1.666 + 1.668, the remainder belongs to the last pallet.
    assert data["splits"][0]["quantity"] == "1.668"
    assert data["splits"][0]["source_balance_after"] == "3.332"
    line_id = _sql_one(
        "SELECT line_id FROM shipyard_inbound_lines WHERE manifest_id = %s",
        (manifest_id,),
    )[0]
    assert sum(row[4] for row in _tickets_of_line(line_id)) == 5


def test_split_rejects_emptying_the_source_declared_quantity(
    client, auth_headers, monkeypatch
):
    _manifest_id, ticket, _suffixes, evidence = _split_receipt(
        client, auth_headers, monkeypatch
    )
    target = _free_bin(exclude_bin_id=ticket["bin_id"])
    response = _receipt(
        client,
        auth_headers,
        ticket["ticket_id"],
        quantity=4,
        evidence=evidence,
        key=f"receipt-split-empty-{uuid.uuid4()}",
        splits=[_split(target[0], ["1-1", "1-2"])],
    )
    assert response.status_code == 422, response.get_json()
    body = response.get_json()
    assert body["error"] == "ticket_split_would_empty_source"
    assert body["reason"] == "DECLARED"
    assert _sql_one(
        "SELECT COUNT(*) FROM shipyard_cargo_tickets WHERE inbound_line_id = "
        "(SELECT inbound_line_id FROM shipyard_cargo_tickets WHERE ticket_id = %s)",
        (ticket["ticket_id"],),
    )[0] == 1
    assert _sql_one(
        "SELECT COUNT(*) FROM shipyard_ticket_splits WHERE source_ticket_id = %s",
        (ticket["ticket_id"],),
    )[0] == 0
    assert _sql_one(
        "SELECT COUNT(*) FROM shipyard_pallet_units WHERE ticket_id = %s",
        (ticket["ticket_id"],),
    )[0] == 0


def test_split_rejects_emptying_this_receipt(client, auth_headers, monkeypatch):
    _manifest_id, ticket, _suffixes, evidence = _split_receipt(
        client, auth_headers, monkeypatch
    )
    target = _free_bin(exclude_bin_id=ticket["bin_id"])
    # Received 2 of 4 and the only submitted pallet carries the whole 2.
    response = _receipt(
        client,
        auth_headers,
        ticket["ticket_id"],
        quantity=2,
        evidence=evidence[:1],
        key=f"receipt-split-empty-received-{uuid.uuid4()}",
        splits=[_split(target[0], ["1-1"])],
    )
    assert response.status_code == 422, response.get_json()
    body = response.get_json()
    assert body["error"] == "ticket_split_would_empty_source"
    assert body["reason"] == "RECEIVED"
    assert _sql_one(
        "SELECT received_quantity FROM shipyard_cargo_tickets WHERE ticket_id = %s",
        (ticket["ticket_id"],),
    )[0] == 0


def test_split_rejects_foreign_and_inactive_bins(client, auth_headers, monkeypatch):
    _manifest_id, ticket, _suffixes, evidence = _split_receipt(
        client, auth_headers, monkeypatch
    )
    code = f"W{uuid.uuid4().hex[:8].upper()}"
    warehouse_id = _sql_one(
        "INSERT INTO warehouses (warehouse_code, warehouse_name) "
        " VALUES (%s, %s) RETURNING warehouse_id",
        (code, code),
    )[0]
    zone_id = _sql_one(
        "INSERT INTO zones (warehouse_id, zone_code, zone_name, zone_type) "
        " VALUES (%s, %s, %s, 'Storage') RETURNING zone_id",
        (warehouse_id, code, code),
    )[0]
    foreign_bin = _sql_one(
        """
        INSERT INTO bins
            (zone_id, warehouse_id, bin_code, bin_barcode, external_id)
        VALUES (%s, %s, %s, %s, gen_random_uuid())
        RETURNING bin_id
        """,
        (zone_id, warehouse_id, f"{code}-B1", f"{code}-BAR1"),
    )[0]
    foreign = _receipt(
        client,
        auth_headers,
        ticket["ticket_id"],
        quantity=4,
        evidence=evidence,
        key=f"receipt-split-foreign-{uuid.uuid4()}",
        splits=[_split(foreign_bin, ["1-2"])],
    )
    assert foreign.status_code == 400, foreign.get_json()
    assert foreign.get_json()["error"] == "shipyard_validation_error"

    inactive_bin = _free_bin(exclude_bin_id=ticket["bin_id"])[0]
    _sql("UPDATE bins SET is_active = FALSE WHERE bin_id = %s", (inactive_bin,))
    inactive = _receipt(
        client,
        auth_headers,
        ticket["ticket_id"],
        quantity=4,
        evidence=evidence,
        key=f"receipt-split-inactive-{uuid.uuid4()}",
        splits=[_split(inactive_bin, ["1-2"])],
    )
    assert inactive.status_code == 409, inactive.get_json()
    assert inactive.get_json()["error"] == "bin_inactive"


def test_split_rejects_unknown_and_duplicated_suffixes(client, auth_headers, monkeypatch):
    _manifest_id, ticket, _suffixes, evidence = _split_receipt(
        client, auth_headers, monkeypatch
    )
    target = _free_bin(exclude_bin_id=ticket["bin_id"])
    other = _free_bin(exclude_bin_id=target[0])

    unknown = _receipt(
        client,
        auth_headers,
        ticket["ticket_id"],
        quantity=4,
        evidence=evidence,
        key=f"receipt-split-unknown-{uuid.uuid4()}",
        splits=[_split(target[0], ["9-9"])],
    )
    assert unknown.status_code == 422, unknown.get_json()
    assert unknown.get_json()["error"] == "pallet_validation_failed"

    doubled = _receipt(
        client,
        auth_headers,
        ticket["ticket_id"],
        quantity=4,
        evidence=evidence,
        key=f"receipt-split-double-{uuid.uuid4()}",
        splits=[_split(target[0], ["1-2"]), _split(other[0], ["1-2"])],
    )
    assert doubled.status_code == 422, doubled.get_json()
    assert doubled.get_json()["tag_suffix"] == "1-2"

    repeated = _receipt(
        client,
        auth_headers,
        ticket["ticket_id"],
        quantity=4,
        evidence=evidence,
        key=f"receipt-split-repeat-{uuid.uuid4()}",
        splits=[_split(target[0], ["1-2", "1-2"])],
    )
    assert repeated.status_code == 422, repeated.get_json()


def test_split_receipt_replay_creates_no_second_ticket(client, auth_headers, monkeypatch):
    manifest_id, ticket, _suffixes, evidence = _split_receipt(
        client, auth_headers, monkeypatch
    )
    target = _free_bin(exclude_bin_id=ticket["bin_id"])
    key = f"receipt-split-replay-{uuid.uuid4()}"
    splits = [_split(target[0], ["1-2"])]
    first = _receipt(
        client,
        auth_headers,
        ticket["ticket_id"],
        quantity=4,
        evidence=evidence,
        key=key,
        splits=splits,
    )
    assert first.status_code == 200, first.get_json()
    again = _receipt(
        client,
        auth_headers,
        ticket["ticket_id"],
        quantity=4,
        evidence=evidence,
        key=key,
        splits=splits,
    )
    assert again.status_code == 200, again.get_json()
    assert (
        again.get_json()["receipt"]["receipt_id"]
        == first.get_json()["receipt"]["receipt_id"]
    )
    assert len(again.get_json()["splits"]) == 1
    line_id = _sql_one(
        "SELECT line_id FROM shipyard_inbound_lines WHERE manifest_id = %s",
        (manifest_id,),
    )[0]
    assert len(_tickets_of_line(line_id)) == 2


def test_manifest_detail_lists_every_ticket_of_the_line(client, auth_headers, monkeypatch):
    manifest_id, ticket, _suffixes, evidence = _split_receipt(
        client, auth_headers, monkeypatch
    )
    target = _free_bin(exclude_bin_id=ticket["bin_id"])
    response = _receipt(
        client,
        auth_headers,
        ticket["ticket_id"],
        quantity=4,
        evidence=evidence,
        key=f"receipt-split-detail-{uuid.uuid4()}",
        splits=[_split(target[0], ["1-2"])],
    )
    assert response.status_code == 200, response.get_json()
    detail = client.get(
        f"/api/shipyard/inbound/manifests/{manifest_id}",
        headers=auth_headers,
    )
    assert detail.status_code == 200, detail.get_json()
    tickets = detail.get_json()["tickets"]
    assert [item["part_index"] for item in tickets] == [1, 2]
    assert {item["inbound_line_id"] for item in tickets} == {ticket["inbound_line_id"]}
    assert tickets[1]["split_from_ticket_id"] == ticket["ticket_id"]
    assert tickets[0]["split_from_ticket_id"] is None
    assert tickets[0]["declared_quantity"] == "2.000"
    assert tickets[1]["declared_quantity"] == "2.000"


def test_undelivered_report_does_not_double_after_split(client, auth_headers, monkeypatch):
    manifest_id, ticket, _suffixes, evidence = _split_receipt(
        client, auth_headers, monkeypatch
    )
    manifest_no = _sql_one(
        "SELECT manifest_no FROM shipyard_inbound_manifests WHERE manifest_id = %s",
        (manifest_id,),
    )[0]

    def rows():
        response = client.get(
            "/api/shipyard/reports/undelivered?warehouse_id=1&limit=200",
            headers=auth_headers,
        )
        assert response.status_code == 200, response.get_json()
        return [
            item
            for item in response.get_json()["items"]
            if item["manifest_no"] == manifest_no
        ]

    before = rows()
    assert len(before) == 1
    assert before[0]["declared_quantity"] == "4.000"
    assert before[0]["pending_quantity"] == "4.000"

    target = _free_bin(exclude_bin_id=ticket["bin_id"])
    response = _receipt(
        client,
        auth_headers,
        ticket["ticket_id"],
        quantity=3,
        evidence=evidence,
        key=f"receipt-split-report-{uuid.uuid4()}",
        splits=[_split(target[0], ["1-2"])],
    )
    assert response.status_code == 200, response.get_json()
    after = rows()
    assert len(after) == 1
    assert after[0]["declared_quantity"] == "4.000"
    assert after[0]["received_quantity"] == "3.000"
    assert after[0]["pending_quantity"] == "1.000"


def test_count_session_snapshots_one_line_per_ticket(client, auth_headers, monkeypatch):
    _manifest_id, ticket, _suffixes, evidence = _split_receipt(
        client, auth_headers, monkeypatch
    )
    source_zone = _zone_of_bin(ticket["bin_id"])
    target = _free_bin(exclude_zone_id=source_zone)
    response = _receipt(
        client,
        auth_headers,
        ticket["ticket_id"],
        quantity=4,
        evidence=evidence,
        key=f"receipt-split-count-{uuid.uuid4()}",
        splits=[_split(target[0], ["1-2"])],
    )
    assert response.status_code == 200, response.get_json()
    new_ticket_id = response.get_json()["splits"][0]["new_ticket_id"]

    created = client.post(
        "/api/shipyard/inventory/counts",
        json={"warehouse_id": 1, "zone_id": source_zone, "note": "拆票盘点"},
        headers=auth_headers,
    )
    assert created.status_code == 201, created.get_json()
    lines = created.get_json()["lines"]
    assert [line["ticket_id"] for line in lines] == [ticket["ticket_id"]]
    assert lines[0]["expected_quantity"] == "2.000"
    assert new_ticket_id not in {line["ticket_id"] for line in lines}


def test_outbound_allocation_takes_both_tickets_of_one_line(
    client, auth_headers, monkeypatch
):
    _manifest_id, ticket, _suffixes, evidence = _split_receipt(
        client, auth_headers, monkeypatch
    )
    target = _free_bin(exclude_bin_id=ticket["bin_id"])
    response = _receipt(
        client,
        auth_headers,
        ticket["ticket_id"],
        quantity=4,
        evidence=evidence,
        key=f"receipt-split-outbound-{uuid.uuid4()}",
        splits=[_split(target[0], ["1-2"])],
    )
    assert response.status_code == 200, response.get_json()
    new_ticket_id = response.get_json()["splits"][0]["new_ticket_id"]

    line = SimpleNamespace(
        demand_quantity=4,
        material_code=MATERIAL_CODE,
        item_name=ITEM_NAME,
        item_spec=ITEM_SPEC,
        ship_no=ticket["ship_no"],
        engineering_no=ticket["ship_no"],
        production_drawing_no="D-001",
        manufacturer_name=MANUFACTURER,
        expected_pallet_count=None,
        expected_tag_suffixes=None,
    )
    binding = {
        "status": SHIPYARD_BINDING_MATCHED,
        "manufacturer_name": MANUFACTURER,
        "message": "",
    }
    session = _db.SessionLocal()
    try:
        allocation = _allocate_line_tasks(
            session,
            warehouse_id=1,
            line=line,
            binding=binding,
            used_ticket_ids=set(),
        )
    finally:
        session.close()
    task_ticket_ids = {task["ticket_id"] for task in allocation["tasks"]}
    assert task_ticket_ids == {ticket["ticket_id"], new_ticket_id}
    assert allocation["allocated_quantity"] == 4
    assert allocation["shortage_quantity"] == 0
