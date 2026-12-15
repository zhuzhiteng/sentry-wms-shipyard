"""One active task per ticket (一票一活跃任务, B54 / D-33).

A ticket that came back to stock -- through a return to stock (B53) or through
a reversal restock -- must be allocatable again. Migration 103 replaces the
lifetime ``UNIQUE (ticket_id)`` guard on ``shipyard_outbound_tasks`` with a
partial unique index over live tasks only (``PENDING``/``OUTBOUND``/``EXCEPTION``)
and adds the ``RETURNED`` task status, so the finished task stays as history.
"""

import os
import uuid
from decimal import Decimal
from io import BytesIO
from pathlib import Path

import psycopg2

from db_test_context import get_raw_connection
from shipyard.helpers import (
    PNG_BYTES,
    ensure_outbound_schema,
    mark_pallet_status,
    outbound_manifest_bytes,
    upload_outbound_manifest,
)
from tests.shipyard.test_outbound_returns import (
    _execute,
    _loaded_order,
    _pallets,
    _return,
    _sql,
    _task_rows,
    _ticket_row,
)
from tests.shipyard.test_outbound_reversals import (
    QUANTITY,
    RESTOCK_URL,
    SUFFIXES,
    _ocr,
    _outbound_ticket,
    _reverse,
)

from services.shipyard import outbound_manifest_service, outbound_turnover_service

ORDERS_URL = "/api/shipyard/outbound/orders/{order_id}"
CONFIRM_MANIFEST_URL = (
    "/api/shipyard/outbound/formal-manifests/{manifest_id}/confirm"
)
TASK_LABEL_URL = "/api/shipyard/outbound/tasks/{task_id}/label-recognition"
TASK_CONFIRM_URL = "/api/shipyard/outbound/tasks/{task_id}/confirm"
ACTIVE_INDEX = "uq_shipyard_outbound_task_active_ticket"

MIGRATION_PATH = (
    Path(__file__).resolve().parents[3]
    / "db"
    / "migrations"
    / "103_shipyard_ticket_active_task.sql"
)
RETURN_MIGRATION_PATH = (
    Path(__file__).resolve().parents[3]
    / "db"
    / "migrations"
    / "102_shipyard_outbound_returns.sql"
)
SCHEMA_PATH = Path(__file__).resolve().parents[3] / "db" / "schema.sql"

_TASK_COLUMNS = """
    task_no, outbound_order_id, order_line_id, ticket_id, planned_quantity,
    expected_pallet_count, expected_tag_suffixes, location_path_snapshot,
    material_snapshot, status
"""


def _probe(query, params=None):
    """Run a statement that may fail without poisoning the test transaction."""
    connection = get_raw_connection()
    cursor = connection.cursor()
    cursor.execute("SAVEPOINT b54_probe")
    try:
        cursor.execute(query, params)
    except Exception as exc:  # noqa: BLE001 - the class name is the assertion
        cursor.execute("ROLLBACK TO SAVEPOINT b54_probe")
        cursor.execute("RELEASE SAVEPOINT b54_probe")
        return type(exc).__name__
    cursor.execute("RELEASE SAVEPOINT b54_probe")
    return None


def _copy_task(source_task_id, *, task_no, status):
    return _execute(
        f"""
        INSERT INTO shipyard_outbound_tasks ({_TASK_COLUMNS})
        SELECT %s, outbound_order_id, order_line_id, ticket_id,
               planned_quantity, expected_pallet_count, expected_tag_suffixes,
               location_path_snapshot, material_snapshot, %s
          FROM shipyard_outbound_tasks
         WHERE task_id = %s
        """,  # nosec B608 - the column list is a module constant
        (task_no, status, source_task_id),
    )


def _copy_task_probe(source_task_id, *, task_no, status):
    return _probe(
        f"""
        INSERT INTO shipyard_outbound_tasks ({_TASK_COLUMNS})
        SELECT %s, outbound_order_id, order_line_id, ticket_id,
               planned_quantity, expected_pallet_count, expected_tag_suffixes,
               location_path_snapshot, material_snapshot, %s
          FROM shipyard_outbound_tasks
         WHERE task_id = %s
        """,  # nosec B608 - the column list is a module constant
        (task_no, status, source_task_id),
    )


def _task_history(ticket_id):
    return _sql(
        """
        SELECT status, planned_quantity
          FROM shipyard_outbound_tasks
         WHERE ticket_id = %s
         ORDER BY created_at, task_no
        """,
        (ticket_id,),
    )


def _ledger_rows(ticket_id):
    return _sql(
        """
        SELECT source_type, quantity_delta, balance_after
          FROM shipyard_stock_ledger
         WHERE ticket_id = %s
         ORDER BY ledger_id
        """,
        (ticket_id,),
    )


def _reallocate_and_ship(client, headers, monkeypatch, flow):
    """Allocate the ticket onto a brand new order and confirm the turnover."""
    preview = upload_outbound_manifest(
        client,
        headers,
        outbound_manifest_bytes(
            ship_no=flow["ship_no"],
            factory_shipment_no=f"CX-B54-{uuid.uuid4().hex[:8]}",
            material_code="MAT-REV",
            item_name="船用支架",
            item_spec="S-REV",
            demand_quantity=QUANTITY,
        ),
        file_name=f"outbound-b54-{uuid.uuid4().hex}.xlsx",
    )
    assert preview.status_code == 201, preview.get_json()
    manifest_id = preview.get_json()["manifest"]["manifest_id"]
    confirmed = client.post(
        CONFIRM_MANIFEST_URL.format(manifest_id=manifest_id),
        json={},
        headers=headers,
    )
    assert confirmed.status_code == 200, confirmed.get_json()
    order = confirmed.get_json()
    assert len(order["tasks"]) == 1
    task = order["tasks"][0]

    outbound_ocr = [
        _ocr(
            {
                "material_code": "MAT-REV",
                "item_name": "船用支架",
                "item_spec": "S-REV",
                "batch_no": f"{flow['ship_no']}-BATCH-1",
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
            TASK_LABEL_URL.format(task_id=task["task_id"]),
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
        TASK_CONFIRM_URL.format(task_id=task["task_id"]),
        json={
            "idempotency_key": f"outbound-{uuid.uuid4()}",
            "client_device_id": "TEST-B54",
            "pallets": evidence,
        },
        headers=headers,
    )
    assert outbound.status_code == 200, outbound.get_json()
    return order, outbound.get_json()


# --- migration and schema -------------------------------------------------


def test_migration_103_is_idempotent_and_swaps_the_lifetime_constraint():
    connection = psycopg2.connect(os.environ["DATABASE_URL"])
    connection.autocommit = True
    try:
        migration = MIGRATION_PATH.read_text(encoding="utf-8")
        cursor = connection.cursor()
        # The return ledger kind arrives with 102; keep this file runnable on its
        # own so the chain tests below do not depend on another file's ordering.
        cursor.execute(RETURN_MIGRATION_PATH.read_text(encoding="utf-8"))
        cursor.execute(migration)
        cursor.execute(migration)

        cursor.execute(
            """
            SELECT conname
              FROM pg_constraint
             WHERE conrelid = 'shipyard_outbound_tasks'::regclass
            """
        )
        names = {row[0] for row in cursor.fetchall()}
        assert "uq_shipyard_outbound_task_ticket" not in names
        assert "shipyard_outbound_task_status" in names

        cursor.execute(
            """
            SELECT pg_get_constraintdef(oid)
              FROM pg_constraint
             WHERE conrelid = 'shipyard_outbound_tasks'::regclass
               AND conname = 'shipyard_outbound_task_status'
            """
        )
        status_check = cursor.fetchone()[0]
        assert "'RETURNED'" in status_check
        assert "'REVERSED'" in status_check

        # The lifetime "one confirmation per pallet" guard has to go too, or the
        # second outbound of the same pallets cannot be confirmed.
        cursor.execute(
            """
            SELECT conname
              FROM pg_constraint
             WHERE conrelid = 'shipyard_outbound_confirmation_pallets'::regclass
            """
        )
        assert "uq_shipyard_outbound_confirmation_pallet" not in {
            row[0] for row in cursor.fetchall()
        }

        cursor.execute(
            """
            SELECT indexdef
              FROM pg_indexes
             WHERE schemaname = 'public'
               AND indexname = 'uq_shipyard_outbound_task_active_ticket'
            """
        )
        indexdef = cursor.fetchone()[0]
        assert "(ticket_id)" in indexdef
        assert "WHERE" in indexdef
        assert "'PENDING'" in indexdef
        assert "'OUTBOUND'" in indexdef
        assert "'EXCEPTION'" in indexdef
        assert "'RETURNED'" not in indexdef
    finally:
        connection.close()


def test_schema_sql_carries_the_active_task_index_and_returned_status():
    schema = SCHEMA_PATH.read_text(encoding="utf-8")
    assert f"CREATE UNIQUE INDEX IF NOT EXISTS {ACTIVE_INDEX}" in schema
    assert "DROP CONSTRAINT IF EXISTS uq_shipyard_outbound_task_ticket;" in schema
    assert "'PENDING', 'OUTBOUND', 'EXCEPTION', 'REVERSED', 'RETURNED'" in schema


# --- the whole chain ------------------------------------------------------


def test_return_marks_the_task_returned_and_the_pallets_stored(
    client, auth_headers, monkeypatch
):
    flow = _loaded_order(client, auth_headers, monkeypatch)
    order_id = flow["order"]["outbound_order_id"]
    ticket_id = flow["ticket"]["ticket_id"]

    response = _return(client, auth_headers, order_id, ticket_id)

    assert response.status_code == 200, response.get_json()
    assert [row[1] for row in _task_rows(order_id)] == ["RETURNED"]
    assert _pallets(ticket_id) == [("STORED", 2)]

    detail = client.get(ORDERS_URL.format(order_id=order_id), headers=auth_headers)
    assert detail.status_code == 200, detail.get_json()
    body = detail.get_json()
    assert len(body["tasks"]) == 1
    assert body["tasks"][0]["task_id"] == flow["task"]["task_id"]
    assert body["tasks"][0]["status"] == "RETURNED"
    assert body["tasks"][0]["returned"] is True
    assert body["returns"][0]["ticket_id"] == ticket_id
    # The order itself is history now; only its loading confirmation stays live.
    assert body["order"]["status"] == "LOADED"


def test_a_returned_ticket_can_be_allocated_and_shipped_again(
    client, auth_headers, monkeypatch
):
    flow = _loaded_order(client, auth_headers, monkeypatch)
    old_order_id = flow["order"]["outbound_order_id"]
    ticket_id = flow["ticket"]["ticket_id"]
    assert _return(client, auth_headers, old_order_id, ticket_id).status_code == 200

    order, confirmation = _reallocate_and_ship(
        client, auth_headers, monkeypatch, flow
    )

    assert order["order"]["outbound_order_id"] != old_order_id
    assert order["lines"][0]["status"] == "ALLOCATED"
    new_task = order["tasks"][0]
    assert new_task["ticket_id"] == ticket_id
    assert new_task["planned_quantity"] == "4.000"
    assert new_task["status"] == "PENDING"

    assert confirmation["order"]["status"] == "OUTBOUND"
    assert confirmation["confirmation"]["balance_after"] == "0.000"
    assert _ticket_row(ticket_id)[:3] == ("OUTBOUND", 0, 4)
    assert _pallets(ticket_id) == [("OUTBOUND", 2)]
    ledger = _ledger_rows(ticket_id)
    assert [row[0] for row in ledger] == ["RECEIPT", "OUTBOUND", "RETURN", "OUTBOUND"]
    assert ledger[-1][1] == -QUANTITY
    assert ledger[-1][2] == 0
    # The old order is untouched history and still shows its RETURNED task.
    assert [row[1] for row in _task_rows(old_order_id)] == ["RETURNED"]


def test_a_restocked_ticket_can_be_allocated_and_shipped_again(
    client, auth_headers, monkeypatch
):
    flow = _outbound_ticket(client, auth_headers, monkeypatch)
    ticket_id = flow["ticket"]["ticket_id"]
    reversal = _reverse(client, auth_headers, flow["task"]["task_id"]).get_json()[
        "reversal"
    ]
    restock = client.post(
        RESTOCK_URL.format(reversal_id=reversal["reversal_id"]),
        json={"note": "重新上架"},
        headers=auth_headers,
    )
    assert restock.status_code == 200, restock.get_json()
    assert restock.get_json()["ticket"]["status"] == "IN_STOCK"
    assert _pallets(ticket_id) == [("STORED", 2)]
    assert [row[1] for row in _task_rows(flow["order"]["outbound_order_id"])] == [
        "REVERSED"
    ]

    order, confirmation = _reallocate_and_ship(
        client, auth_headers, monkeypatch, flow
    )

    assert order["tasks"][0]["ticket_id"] == ticket_id
    assert confirmation["confirmation"]["balance_after"] == "0.000"
    assert _ticket_row(ticket_id)[:3] == ("OUTBOUND", 0, 4)
    assert [row[0] for row in _ledger_rows(ticket_id)] == [
        "RECEIPT",
        "OUTBOUND",
        "RESTOCK",
        "OUTBOUND",
    ]


def test_return_keeps_an_exception_pallet_flagged(
    client, auth_headers, monkeypatch
):
    flow = _loaded_order(client, auth_headers, monkeypatch)
    ticket_id = flow["ticket"]["ticket_id"]
    # The dock flags one pallet as an exception (wrong part / damaged) while the
    # rest of the ticket ships normally.
    mark_pallet_status(ticket_id, "EXCEPTION")

    response = _return(
        client, auth_headers, flow["order"]["outbound_order_id"], ticket_id
    )

    assert response.status_code == 200, response.get_json()
    # Only the pallet that actually shipped comes back as STORED; the exception
    # flag is a physical fact about the goods, not a property of the shipment.
    assert _pallets(ticket_id) == [("EXCEPTION", 1), ("STORED", 1)]


def test_restock_keeps_an_exception_pallet_flagged(
    client, auth_headers, monkeypatch
):
    flow = _outbound_ticket(client, auth_headers, monkeypatch)
    ticket_id = flow["ticket"]["ticket_id"]
    mark_pallet_status(ticket_id, "EXCEPTION")
    reversal = _reverse(client, auth_headers, flow["task"]["task_id"]).get_json()[
        "reversal"
    ]

    response = client.post(
        RESTOCK_URL.format(reversal_id=reversal["reversal_id"]),
        json={"note": "重新上架"},
        headers=auth_headers,
    )

    assert response.status_code == 200, response.get_json()
    assert response.get_json()["ticket"]["status"] == "IN_STOCK"
    assert _pallets(ticket_id) == [("EXCEPTION", 1), ("STORED", 1)]


def test_the_ticket_keeps_both_tasks_as_history(
    client, auth_headers, monkeypatch
):
    flow = _loaded_order(client, auth_headers, monkeypatch)
    ticket_id = flow["ticket"]["ticket_id"]
    assert (
        _return(
            client,
            auth_headers,
            flow["order"]["outbound_order_id"],
            ticket_id,
        ).status_code
        == 200
    )
    order, _confirmation = _reallocate_and_ship(
        client, auth_headers, monkeypatch, flow
    )

    history = _task_history(ticket_id)
    assert len(history) == 2
    assert sorted(row[0] for row in history) == ["OUTBOUND", "RETURNED"]
    assert {row[1] for row in history} == {Decimal(4)}
    # The old task is history, the new one is the live task; both rows stay.
    assert _sql(
        "SELECT status FROM shipyard_outbound_tasks WHERE task_id = %s",
        (flow["task"]["task_id"],),
    )[0][0] == "RETURNED"
    assert _sql(
        "SELECT status FROM shipyard_outbound_tasks WHERE task_id = %s",
        (order["tasks"][0]["task_id"],),
    )[0][0] == "OUTBOUND"

    detail = client.get(
        ORDERS_URL.format(order_id=order["order"]["outbound_order_id"]),
        headers=auth_headers,
    ).get_json()
    assert [task["ticket_id"] for task in detail["tasks"]] == [ticket_id]
    assert detail["tasks"][0]["status"] == "OUTBOUND"
    assert detail["tasks"][0]["returned"] is False
    assert detail["returns"] == []


# --- the guard itself -----------------------------------------------------


def test_the_partial_index_rejects_a_second_active_task(
    client, auth_headers, monkeypatch
):
    flow = _outbound_ticket(client, auth_headers, monkeypatch)
    task_id = flow["task"]["task_id"]
    ticket_id = flow["ticket"]["ticket_id"]
    assert _task_history(ticket_id)[0][0] == "OUTBOUND"

    assert (
        _copy_task_probe(task_id, task_no=f"B54-DUP-{uuid.uuid4()}", status="PENDING")
        == "UniqueViolation"
    )
    assert (
        _copy_task_probe(task_id, task_no=f"B54-DUP-{uuid.uuid4()}", status="OUTBOUND")
        == "UniqueViolation"
    )
    assert (
        _copy_task_probe(task_id, task_no=f"B54-DUP-{uuid.uuid4()}", status="EXCEPTION")
        == "UniqueViolation"
    )


def test_finished_tasks_never_block_a_new_active_task(
    client, auth_headers, monkeypatch
):
    flow = _outbound_ticket(client, auth_headers, monkeypatch)
    task_id = flow["task"]["task_id"]
    ticket_id = flow["ticket"]["ticket_id"]
    _execute(
        "UPDATE shipyard_outbound_tasks SET status = 'RETURNED' WHERE task_id = %s",
        (task_id,),
    )

    assert _copy_task_probe(task_id, task_no=f"B54-H1-{uuid.uuid4()}", status="RETURNED") is None
    assert _copy_task_probe(task_id, task_no=f"B54-H2-{uuid.uuid4()}", status="REVERSED") is None
    # Exactly one live task is still allowed, a second one is not.
    assert _copy_task_probe(task_id, task_no=f"B54-A1-{uuid.uuid4()}", status="PENDING") is None
    assert (
        _copy_task_probe(task_id, task_no=f"B54-A2-{uuid.uuid4()}", status="PENDING")
        == "UniqueViolation"
    )


def test_the_task_status_check_rejects_an_unknown_status(
    client, auth_headers, monkeypatch
):
    flow = _outbound_ticket(client, auth_headers, monkeypatch)
    assert (
        _copy_task_probe(
            flow["task"]["task_id"],
            task_no=f"B54-BAD-{uuid.uuid4()}",
            status="LOST",
        )
        == "CheckViolation"
    )


def test_confirm_refuses_a_live_task_that_appeared_after_allocation(
    client, auth_headers, monkeypatch
):
    """D-33 defence in depth: refuse instead of scrapping the live task.

    Allocation already skips tickets with live work, so this window only exists
    for a concurrent writer; the test fakes that window by handing confirm an
    allocation the real query would never return.
    """
    flow = _loaded_order(client, auth_headers, monkeypatch)
    ticket_id = flow["ticket"]["ticket_id"]
    order_id = flow["order"]["outbound_order_id"]
    assert _return(client, auth_headers, order_id, ticket_id).status_code == 200
    live_task_id = flow["task"]["task_id"]
    _execute(
        "UPDATE shipyard_outbound_tasks SET status = 'PENDING' WHERE task_id = %s",
        (live_task_id,),
    )

    preview = upload_outbound_manifest(
        client,
        auth_headers,
        outbound_manifest_bytes(
            ship_no=flow["ship_no"],
            factory_shipment_no=f"CX-B54-RACE-{uuid.uuid4().hex[:8]}",
            material_code="MAT-REV",
            item_name="船用支架",
            item_spec="S-REV",
            demand_quantity=QUANTITY,
        ),
        file_name=f"outbound-b54-race-{uuid.uuid4().hex}.xlsx",
    )
    manifest_id = preview.get_json()["manifest"]["manifest_id"]

    def _fake_allocation(db, *, warehouse_id, line, binding, used_ticket_ids, for_update=False):
        return {
            "tasks": [
                {
                    "ticket_id": ticket_id,
                    "ticket_no": flow["ticket"]["ticket_no"],
                    "expected_pallet_count": 2,
                    "tag_suffixes": list(SUFFIXES),
                    "location_path_snapshot": flow["task"]["location_path_snapshot"],
                    "_quantity": Decimal(QUANTITY),
                }
            ],
            "allocated_quantity": Decimal(QUANTITY),
            "shortage_quantity": Decimal(0),
            "diagnostics": [],
            "candidates": [],
            "binding": {"manufacturer_name": ""},
        }

    monkeypatch.setattr(
        outbound_manifest_service, "_allocate_line_tasks", _fake_allocation
    )
    response = client.post(
        CONFIRM_MANIFEST_URL.format(manifest_id=manifest_id),
        json={},
        headers=auth_headers,
    )

    assert response.status_code == 409, response.get_json()
    body = response.get_json()
    assert body["error"] == "outbound_task_conflict"
    assert body["message"] == "该票货已有进行中的出库任务，不能重复分配"
    assert body["task_id"] == live_task_id
    assert body["status"] == "PENDING"
    assert body["ticket_id"] == ticket_id
    assert body["ticket_no"] == flow["ticket"]["ticket_no"]
    # The refused confirm left no order behind and scrapped nothing.
    assert _sql(
        "SELECT COUNT(*) FROM shipyard_outbound_orders WHERE manifest_id = %s",
        (manifest_id,),
    )[0][0] == 0
    assert _sql(
        "SELECT status FROM shipyard_outbound_tasks WHERE task_id = %s",
        (live_task_id,),
    )[0][0] == "PENDING"
