"""Returns to stock for a loaded outbound order (退回入库, B53 / D-27).

A loaded order may take a whole ticket back into the warehouse: the ticket goes
``OUTBOUND -> IN_STOCK``, its ``on_hand_quantity`` is restored and one positive
``RETURN`` ledger row records the balance. Since B54 / D-33 the ticket's outbound
task becomes ``RETURNED`` and its pallets go back to ``STORED``, so the ticket
can be allocated to a later outbound order; the order and its loading
confirmation stay exactly as they were.
"""

import os
import uuid
from pathlib import Path

import psycopg2
import pytest

from db_test_context import get_raw_connection
from shipyard.helpers import ensure_outbound_schema
from tests.shipyard.test_outbound_reversals import _load, _outbound_ticket

# The returns tests need both the RETURN ledger kind (102) and the RETURNED task
# status / STORED pallets (103); assert them before collection finishes.
ensure_outbound_schema()

ORDERS_URL = "/api/shipyard/outbound/orders/{order_id}"
RETURNS_URL = ORDERS_URL + "/returns"
UNLOAD_URL = ORDERS_URL + "/unload"
RETURN_ACTION = "SHIPYARD_TICKET_RETURNED"

MIGRATION_PATH = (
    Path(__file__).resolve().parents[3]
    / "db"
    / "migrations"
    / "102_shipyard_outbound_returns.sql"
)
SCHEMA_PATH = Path(__file__).resolve().parents[3] / "db" / "schema.sql"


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


def _return(
    client,
    headers,
    outbound_order_id,
    ticket_id,
    *,
    key=None,
    reason="装错船，退回仓库",
):
    return client.post(
        RETURNS_URL.format(order_id=outbound_order_id),
        json={
            "ticket_id": ticket_id,
            "reason": reason,
            "idempotency_key": key or f"return-{uuid.uuid4()}",
            "client_device_id": "WX-B53",
        },
        headers=headers,
    )


def _loaded_order(client, headers, monkeypatch):
    flow = _outbound_ticket(client, headers, monkeypatch)
    _load(client, headers, flow["order"]["outbound_order_id"])
    return flow


def _ticket_row(ticket_id):
    return _one(
        """
        SELECT status, on_hand_quantity, received_quantity, updated_at
          FROM shipyard_cargo_tickets
         WHERE ticket_id = %s
        """,
        (ticket_id,),
    )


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


def _return_rows(outbound_order_id):
    return _sql(
        """
        SELECT return_id, ticket_id, quantity, reason, returned_by
          FROM shipyard_outbound_returns
         WHERE outbound_order_id = %s
         ORDER BY created_at
        """,
        (outbound_order_id,),
    )


def _order_row(outbound_order_id):
    return _one(
        """
        SELECT status, updated_at
          FROM shipyard_outbound_orders
         WHERE outbound_order_id = %s
        """,
        (outbound_order_id,),
    )


def _loading_rows(outbound_order_id):
    return _sql(
        """
        SELECT loading_confirmation_id, voided_at, loaded_by
          FROM shipyard_outbound_loading_confirmations
         WHERE outbound_order_id = %s
         ORDER BY created_at
        """,
        (outbound_order_id,),
    )


def _task_rows(outbound_order_id):
    return _sql(
        """
        SELECT task_id, status, updated_at
          FROM shipyard_outbound_tasks
         WHERE outbound_order_id = %s
         ORDER BY task_id
        """,
        (outbound_order_id,),
    )


def _pallets(ticket_id):
    return _sql(
        """
        SELECT status, COUNT(*)
          FROM shipyard_pallet_units
         WHERE ticket_id = %s
         GROUP BY status
         ORDER BY status
        """,
        (ticket_id,),
    )


def _audit_rows():
    return _sql(
        """
        SELECT action_type, entity_type, device_id, details
          FROM audit_log
         WHERE action_type = %s
         ORDER BY log_id
        """,
        (RETURN_ACTION,),
    )


def _snapshot(flow):
    """Everything a refused or successful return must (not) change."""
    ticket_id = flow["ticket"]["ticket_id"]
    order_id = flow["order"]["outbound_order_id"]
    return {
        "order": _order_row(order_id),
        "loading": _loading_rows(order_id),
        "tasks": _task_rows(order_id),
        "pallets": _pallets(ticket_id),
        "ticket": _ticket_row(ticket_id),
        "ledger": _ledger_rows(ticket_id),
        "returns": _return_rows(order_id),
        "audit": len(_audit_rows()),
    }


# --- migration and schema -------------------------------------------------


def test_migration_102_is_idempotent_and_adds_the_return_table():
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
               AND table_name = 'shipyard_outbound_returns'
            """
        )
        columns = {row[0]: row[1:] for row in cursor.fetchall()}
        assert set(columns) == {
            "return_id",
            "warehouse_id",
            "outbound_order_id",
            "ticket_id",
            "quantity",
            "reason",
            "idempotency_key",
            "returned_by",
            "created_at",
        }
        assert columns["quantity"] == ("numeric", "NO", None)
        assert columns["reason"] == ("character varying", "NO", 500)
        assert columns["idempotency_key"] == ("character varying", "NO", 128)
        assert columns["returned_by"] == ("character varying", "NO", 100)
        assert columns["created_at"][:2] == ("timestamp with time zone", "NO")

        cursor.execute(
            """
            SELECT pg_get_constraintdef(oid)
              FROM pg_constraint
             WHERE conrelid = 'shipyard_outbound_returns'::regclass
               AND contype = 'u'
            """
        )
        unique_defs = [row[0] for row in cursor.fetchall()]
        assert any(
            "(outbound_order_id, ticket_id)" in definition
            for definition in unique_defs
        )
        assert any(
            "(outbound_order_id, idempotency_key)" in definition
            for definition in unique_defs
        )

        cursor.execute(
            """
            SELECT pg_get_constraintdef(oid)
              FROM pg_constraint
             WHERE conrelid = 'shipyard_outbound_returns'::regclass
               AND contype = 'c'
            """
        )
        check_defs = " ".join(row[0] for row in cursor.fetchall())
        assert "quantity > " in check_defs
        assert "btrim" in check_defs

        cursor.execute(
            """
            SELECT pg_get_constraintdef(oid)
              FROM pg_constraint
             WHERE conrelid = 'shipyard_outbound_returns'::regclass
               AND contype = 'f'
            """
        )
        foreign_defs = [row[0] for row in cursor.fetchall()]
        assert len(foreign_defs) == 3
        assert sum("ON DELETE RESTRICT" in row for row in foreign_defs) == 2

        cursor.execute(
            """
            SELECT indexname
              FROM pg_indexes
             WHERE schemaname = 'public'
               AND tablename = 'shipyard_outbound_returns'
            """
        )
        indexes = {row[0] for row in cursor.fetchall()}
        assert "ix_shipyard_outbound_return_warehouse" in indexes

        cursor.execute(
            """
            SELECT pg_get_constraintdef(oid)
              FROM pg_constraint
             WHERE conname = 'shipyard_stock_ledger_source_type'
            """
        )
        ledger_kind = cursor.fetchone()[0]
        cursor.close()
        assert "RETURN" in ledger_kind
        assert "RESTOCK" in ledger_kind
    finally:
        connection.close()


def test_schema_sql_carries_the_return_table_and_ledger_kind():
    schema = SCHEMA_PATH.read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS shipyard_outbound_returns (" in schema
    assert "idempotency_key    VARCHAR(128) NOT NULL" in schema
    assert "ix_shipyard_outbound_return_warehouse" in schema
    assert "'RECEIPT', 'OUTBOUND', 'ADJUSTMENT', 'RESTOCK', 'RETURN'" in schema


# --- the happy path -------------------------------------------------------


def test_return_puts_the_ticket_back_in_stock_and_writes_one_ledger_row(
    client, auth_headers, monkeypatch
):
    flow = _loaded_order(client, auth_headers, monkeypatch)
    ticket_id = flow["ticket"]["ticket_id"]
    order_id = flow["order"]["outbound_order_id"]
    assert _ticket_row(ticket_id)[:3] == ("OUTBOUND", 0, 4)
    outbound_ledger = [
        row for row in _ledger_rows(ticket_id) if row[0] == "OUTBOUND"
    ]
    assert len(outbound_ledger) == 1
    ledger_before = _ledger_rows(ticket_id)

    response = _return(
        client,
        auth_headers,
        order_id,
        ticket_id,
        reason="  装错船，退回仓库  ",
    )

    assert response.status_code == 200, response.get_json()
    body = response.get_json()
    assert set(body) == {"return", "ticket"}
    returned = body["return"]
    assert set(returned) == {
        "return_id",
        "warehouse_id",
        "outbound_order_id",
        "ticket_id",
        "ticket_no",
        "quantity",
        "reason",
        "returned_by",
        "created_at",
    }
    assert returned["warehouse_id"] == 1
    assert returned["outbound_order_id"] == order_id
    assert returned["ticket_id"] == ticket_id
    assert returned["ticket_no"] == flow["ticket"]["ticket_no"]
    assert returned["quantity"] == "4.000"
    assert returned["reason"] == "装错船，退回仓库"
    assert returned["returned_by"] == "admin"
    assert returned["created_at"]
    assert body["ticket"] == {
        "ticket_id": ticket_id,
        "ticket_no": flow["ticket"]["ticket_no"],
        "status": "IN_STOCK",
        "on_hand_quantity": "4.000",
    }

    assert _ticket_row(ticket_id)[:3] == ("IN_STOCK", 4, 4)
    ledger = _ledger_rows(ticket_id)
    assert len(ledger) == len(ledger_before) + 1
    source_type, source_id, delta, balance, bin_id, location = ledger[-1]
    assert source_type == "RETURN"
    assert str(source_id) == returned["return_id"]
    assert delta == 4
    assert balance == 4
    assert bin_id == outbound_ledger[0][4]
    assert location == outbound_ledger[0][5]

    audit = _audit_rows()
    assert len(audit) == 1
    action_type, entity_type, device_id, details = audit[0]
    assert action_type == RETURN_ACTION
    assert entity_type == "shipyard_cargo_ticket"
    assert device_id == "WX-B53"
    assert details["return_id"] == returned["return_id"]
    assert details["outbound_order_id"] == order_id
    assert details["outbound_order_no"] == flow["order"]["outbound_order_no"]
    assert details["ticket_id"] == ticket_id
    assert details["ticket_no"] == flow["ticket"]["ticket_no"]
    assert details["quantity"] == "4.000"
    assert details["reason"] == "装错船，退回仓库"
    assert details["previous_ticket_status"] == "OUTBOUND"
    assert details["ticket_status"] == "IN_STOCK"
    assert details["balance_after"] == "4.000"

    # D-27 / D-33: the order and its loading stay put; the task becomes history
    # and the pallets are physically back on the floor.
    order = _order_row(order_id)
    assert order[0] == "LOADED"
    assert [row[1] for row in _task_rows(order_id)] == ["RETURNED"]
    loading = _loading_rows(order_id)
    assert len(loading) == 1
    assert loading[0][1] is None
    assert _pallets(ticket_id) == [("STORED", 2)]
    assert details["previous_task_status"] == "OUTBOUND"
    assert details["task_status"] == "RETURNED"
    assert details["restored_pallet_count"] == 2


# --- refusals -------------------------------------------------------------


def test_return_refuses_an_order_that_is_not_loaded(
    client, auth_headers, monkeypatch
):
    flow = _outbound_ticket(client, auth_headers, monkeypatch)
    assert _order_row(flow["order"]["outbound_order_id"])[0] == "OUTBOUND"
    before = _snapshot(flow)

    response = _return(
        client,
        auth_headers,
        flow["order"]["outbound_order_id"],
        flow["ticket"]["ticket_id"],
    )

    assert response.status_code == 409, response.get_json()
    body = response.get_json()
    assert body["error"] == "outbound_order_state_conflict"
    assert body["message"] == "只有已装车的出库单可以退回入库"
    assert body["status"] == "OUTBOUND"
    assert body["outbound_order_id"] == flow["order"]["outbound_order_id"]
    assert body["outbound_order_no"] == flow["order"]["outbound_order_no"]
    assert _snapshot(flow) == before


def test_return_refuses_a_ticket_from_another_order(
    client, auth_headers, monkeypatch
):
    first = _loaded_order(client, auth_headers, monkeypatch)
    second = _loaded_order(client, auth_headers, monkeypatch)
    before = _snapshot(first)

    response = _return(
        client,
        auth_headers,
        first["order"]["outbound_order_id"],
        second["ticket"]["ticket_id"],
    )

    assert response.status_code == 404, response.get_json()
    assert response.get_json()["error"] == "ticket_not_found"
    assert response.get_json()["message"] == "该票货不属于此出库单"
    assert _snapshot(first) == before


def test_return_refuses_a_duplicate_of_the_same_ticket(
    client, auth_headers, monkeypatch
):
    flow = _loaded_order(client, auth_headers, monkeypatch)
    first = _return(
        client,
        auth_headers,
        flow["order"]["outbound_order_id"],
        flow["ticket"]["ticket_id"],
    )
    assert first.status_code == 200, first.get_json()
    before = _snapshot(flow)

    duplicate = _return(
        client,
        auth_headers,
        flow["order"]["outbound_order_id"],
        flow["ticket"]["ticket_id"],
        reason="再退一次",
    )

    assert duplicate.status_code == 409, duplicate.get_json()
    body = duplicate.get_json()
    assert body["error"] == "outbound_return_exists"
    assert body["message"] == "该票货已经退回入库，不能重复退回"
    assert body["return_id"] == first.get_json()["return"]["return_id"]
    assert body["ticket_id"] == flow["ticket"]["ticket_id"]
    assert _snapshot(flow) == before
    assert len(_return_rows(flow["order"]["outbound_order_id"])) == 1
    assert len(_ledger_rows(flow["ticket"]["ticket_id"])) == 3


def test_return_refuses_a_ticket_that_is_not_outbound_any_more(
    client, auth_headers, monkeypatch
):
    flow = _loaded_order(client, auth_headers, monkeypatch)
    ticket_id = flow["ticket"]["ticket_id"]
    order_id = flow["order"]["outbound_order_id"]
    assert _return(client, auth_headers, order_id, ticket_id).status_code == 200
    # Remove the return trail so the duplicate check cannot fire first; this
    # isolates the "ticket is not OUTBOUND" gate from "already returned".
    _execute(
        "DELETE FROM shipyard_outbound_returns WHERE outbound_order_id = %s",
        (order_id,),
    )
    _execute(
        "DELETE FROM shipyard_stock_ledger"
        " WHERE ticket_id = %s AND source_type = 'RETURN'",
        (ticket_id,),
    )
    assert _ticket_row(ticket_id)[0] == "IN_STOCK"

    response = _return(client, auth_headers, order_id, ticket_id)

    assert response.status_code == 409, response.get_json()
    body = response.get_json()
    assert body["error"] == "outbound_state_conflict"
    assert body["message"] == "只有已出库的票货可以退回入库"
    assert body["ticket_status"] == "IN_STOCK"
    assert _return_rows(order_id) == []


def test_return_refuses_a_quantity_that_would_exceed_received(
    client, auth_headers, monkeypatch
):
    flow = _loaded_order(client, auth_headers, monkeypatch)
    ticket_id = flow["ticket"]["ticket_id"]
    _execute(
        "UPDATE shipyard_cargo_tickets SET received_quantity = 2"
        " WHERE ticket_id = %s",
        (ticket_id,),
    )
    ledger_before = _ledger_rows(ticket_id)
    ticket_before = _ticket_row(ticket_id)

    response = _return(
        client,
        auth_headers,
        flow["order"]["outbound_order_id"],
        ticket_id,
    )

    assert response.status_code == 409, response.get_json()
    body = response.get_json()
    assert body["error"] == "outbound_state_conflict"
    assert body["message"] == "退回后库存超过收货数量"
    assert body["quantity"] == "4.000"
    assert body["received_quantity"] == "2.000"
    assert _ledger_rows(ticket_id) == ledger_before
    assert _ticket_row(ticket_id) == ticket_before
    assert _return_rows(flow["order"]["outbound_order_id"]) == []


# --- idempotency ----------------------------------------------------------


def test_replaying_the_idempotency_key_returns_the_same_record(
    client, auth_headers, monkeypatch
):
    flow = _loaded_order(client, auth_headers, monkeypatch)
    order_id = flow["order"]["outbound_order_id"]
    ticket_id = flow["ticket"]["ticket_id"]
    key = f"return-{uuid.uuid4()}"

    first = _return(client, auth_headers, order_id, ticket_id, key=key)
    assert first.status_code == 200, first.get_json()
    replay = _return(client, auth_headers, order_id, ticket_id, key=key)

    assert replay.status_code == 200, replay.get_json()
    assert replay.get_json()["return"] == first.get_json()["return"]
    assert len(_return_rows(order_id)) == 1
    assert len(_ledger_rows(ticket_id)) == 3
    assert len(_audit_rows()) == 1

    # The replay still answers with the original record after the order moved
    # on: idempotency comes before the LOADED gate.
    unload = client.post(
        UNLOAD_URL.format(order_id=order_id),
        json={"reason": "车又走了"},
        headers=auth_headers,
    )
    assert unload.status_code == 200, unload.get_json()
    assert unload.get_json()["order"]["status"] == "OUTBOUND"
    replay_after_unload = _return(
        client, auth_headers, order_id, ticket_id, key=key
    )
    assert replay_after_unload.status_code == 200, replay_after_unload.get_json()
    assert (
        replay_after_unload.get_json()["return"]
        == first.get_json()["return"]
    )
    assert len(_return_rows(order_id)) == 1


def test_the_same_key_cannot_be_reused_for_another_ticket(
    client, auth_headers, monkeypatch
):
    first = _loaded_order(client, auth_headers, monkeypatch)
    second = _loaded_order(client, auth_headers, monkeypatch)
    key = f"return-{uuid.uuid4()}"
    assert (
        _return(
            client,
            auth_headers,
            first["order"]["outbound_order_id"],
            first["ticket"]["ticket_id"],
            key=key,
        ).status_code
        == 200
    )

    response = _return(
        client,
        auth_headers,
        first["order"]["outbound_order_id"],
        second["ticket"]["ticket_id"],
        key=key,
    )

    assert response.status_code == 409, response.get_json()
    body = response.get_json()
    assert body["error"] == "outbound_return_key_conflict"
    assert body["ticket_id"] == first["ticket"]["ticket_id"]
    assert _ticket_row(second["ticket"]["ticket_id"])[0] == "OUTBOUND"


# --- access control and validation ---------------------------------------


def test_return_is_scoped_to_the_order_warehouse_and_role(
    client, auth_headers, monkeypatch
):
    flow = _loaded_order(client, auth_headers, monkeypatch)
    order_id = flow["order"]["outbound_order_id"]
    ticket_id = flow["ticket"]["ticket_id"]

    other_warehouse_user = _create_role_user(
        client,
        auth_headers,
        role="SHIPYARD_MANAGER",
        page_keys=["shipyard-outbound"],
        warehouse_ids=[2],
    )
    denied = _return(client, other_warehouse_user, order_id, ticket_id)
    assert denied.status_code == 403, denied.get_json()
    assert denied.get_json()["error"] == "Access denied for this warehouse"

    receiver = _create_role_user(
        client,
        auth_headers,
        role="RECEIVER",
        page_keys=["shipyard-outbound"],
        warehouse_ids=[1],
    )
    forbidden = _return(client, receiver, order_id, ticket_id)
    assert forbidden.status_code == 403, forbidden.get_json()
    assert forbidden.get_json()["error"] == "role_forbidden"

    outbound_operator = _create_role_user(
        client,
        auth_headers,
        role="OUTBOUND",
        page_keys=["shipyard-outbound"],
        warehouse_ids=[1],
    )
    mobile_forbidden = _return(client, outbound_operator, order_id, ticket_id)
    assert mobile_forbidden.status_code == 403, mobile_forbidden.get_json()
    assert mobile_forbidden.get_json()["error"] == "role_forbidden"

    unknown = _return(client, auth_headers, uuid.uuid4(), ticket_id)
    assert unknown.status_code == 404, unknown.get_json()
    assert unknown.get_json()["error"] == "outbound_order_not_found"

    unknown_ticket = _return(client, auth_headers, order_id, uuid.uuid4())
    assert unknown_ticket.status_code == 404, unknown_ticket.get_json()
    assert unknown_ticket.get_json()["error"] == "ticket_not_found"

    assert _return_rows(order_id) == []
    assert _ticket_row(ticket_id)[0] == "OUTBOUND"


def _login(client, username, password):
    response = client.post(
        "/api/auth/login",
        json={"username": username, "password": password},
    )
    assert response.status_code == 200, response.get_json()
    return {"Authorization": f"Bearer {response.get_json()['token']}"}


def _create_role_user(client, admin_headers, *, role, page_keys, warehouse_ids):
    username = f"ret-{uuid.uuid4().hex[:12]}"
    password = "RoleDemo2026!"
    created = client.post(
        "/api/admin/users",
        json={
            "username": username,
            "password": password,
            "full_name": f"{role} return",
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


@pytest.mark.parametrize(
    "body",
    [
        {"ticket_id": "ticket", "reason": "ok", "idempotency_key": "k" * 8},
        {"reason": "ok", "idempotency_key": "k" * 8},
        {"ticket_id": "00000000-0000-0000-0000-000000000001", "reason": "   ",
         "idempotency_key": "k" * 8},
        {"ticket_id": "00000000-0000-0000-0000-000000000001",
         "reason": "x" * 501, "idempotency_key": "k" * 8},
        {"ticket_id": "00000000-0000-0000-0000-000000000001", "reason": "ok",
         "idempotency_key": "short"},
        {"ticket_id": "00000000-0000-0000-0000-000000000001", "reason": "ok",
         "idempotency_key": "k" * 8, "extra": True},
    ],
)
def test_return_validates_the_body(client, auth_headers, body):
    # Body validation runs before the service, so no real order is needed.
    response = client.post(
        RETURNS_URL.format(order_id=uuid.uuid4()),
        json=body,
        headers=auth_headers,
    )

    assert response.status_code == 400, response.get_json()
    assert response.get_json()["error"] == "validation_error"
    assert _scalar("SELECT COUNT(*) FROM shipyard_outbound_returns") == 0


# --- order detail and the next outbound ----------------------------------


def test_detail_payload_lists_the_return_and_marks_the_ticket(
    client, auth_headers, monkeypatch
):
    flow = _loaded_order(client, auth_headers, monkeypatch)
    order_id = flow["order"]["outbound_order_id"]
    ticket_id = flow["ticket"]["ticket_id"]

    before = client.get(ORDERS_URL.format(order_id=order_id), headers=auth_headers)
    assert before.status_code == 200, before.get_json()
    before_body = before.get_json()
    # B63 / D-36 added the top-level `handovers` list (the receiver's signature,
    # independent of the loading confirmation), so the detail now carries six
    # top-level keys; the other five and every nested key are unchanged.
    assert set(before_body) == {
        "order",
        "lines",
        "tasks",
        "returns",
        "handovers",
        "summary",
    }
    assert before_body["handovers"] == []
    assert before_body["returns"] == []
    before_line = before_body["lines"][0]
    before_task = before_body["tasks"][0]
    assert before_line["returned"] is False
    assert before_task["returned"] is False

    assert _return(client, auth_headers, order_id, ticket_id).status_code == 200

    after = client.get(ORDERS_URL.format(order_id=order_id), headers=auth_headers)
    assert after.status_code == 200, after.get_json()
    after_body = after.get_json()
    assert set(after_body) == set(before_body)
    returns = after_body["returns"]
    assert len(returns) == 1
    assert set(returns[0]) == {
        "return_id",
        "ticket_id",
        "ticket_no",
        "quantity",
        "reason",
        "returned_by",
        "created_at",
    }
    assert returns[0]["ticket_id"] == ticket_id
    assert returns[0]["ticket_no"] == flow["ticket"]["ticket_no"]
    assert returns[0]["quantity"] == "4.000"
    assert returns[0]["reason"] == "装错船，退回仓库"
    assert returns[0]["returned_by"] == "admin"

    after_line = after_body["lines"][0]
    after_task = after_body["tasks"][0]
    assert after_line["returned"] is True
    assert after_task["returned"] is True
    # Existing keys are neither removed nor renamed; only the flag flips.
    assert set(after_line) == set(before_line)
    assert set(after_task) == set(before_task)
    assert set(after_body["order"]) == set(before_body["order"])
    # D-33: the task is history now, so only the live-task counter moves.
    assert after_body["summary"]["outbound_task_count"] == 0
    assert {
        key: value
        for key, value in after_body["summary"].items()
        if key != "outbound_task_count"
    } == {
        key: value
        for key, value in before_body["summary"].items()
        if key != "outbound_task_count"
    }


# B54 / D-33 replaced the old "a returned ticket cannot be allocated again"
# test (which pinned a defect, not a requirement): the re-allocation and
# re-outbound chain now lives in tests/shipyard/test_ticket_active_task.py.
