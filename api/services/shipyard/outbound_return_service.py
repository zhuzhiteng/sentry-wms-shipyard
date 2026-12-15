"""Return a ticket of a loaded outbound order to stock (退回入库, B53 / D-27).

The movement is ticket-level, exactly like the outbound it undoes: the ticket
goes ``OUTBOUND -> IN_STOCK``, its ``on_hand_quantity`` is restored and one
positive ``RETURN`` ledger row records the balance. D-33 closes the loop: the
ticket's own outbound task becomes ``RETURNED`` (history, not live work) and all
of its pallets go back to ``STORED``, so the normal allocation path can pick the
ticket up again for a later outbound order. The outbound order and its loading
confirmation stay exactly as they were.

The returned quantity is never supplied by the caller: it is the opposite of
the ticket's latest ``OUTBOUND`` ledger delta, so a return can only undo a
movement the system itself wrote.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import text

from constants import (
    ACTION_SHIPYARD_TICKET_RETURNED,
    SHIPYARD_LEDGER_OUTBOUND,
    SHIPYARD_LEDGER_RETURN,
    SHIPYARD_OUTBOUND_ORDER_LOADED,
    SHIPYARD_OUTBOUND_TASK_EXCEPTION,
    SHIPYARD_OUTBOUND_TASK_OUTBOUND,
    SHIPYARD_OUTBOUND_TASK_PENDING,
    SHIPYARD_OUTBOUND_TASK_RETURNED,
    SHIPYARD_PALLET_OUTBOUND,
    SHIPYARD_PALLET_STORED,
    SHIPYARD_TICKET_IN_STOCK,
    SHIPYARD_TICKET_OUTBOUND,
)
from services.audit_service import write_audit_log
from services.shipyard.errors import (
    OutboundOrderNotFoundError,
    OutboundOrderStateConflictError,
    OutboundReturnExistsError,
    OutboundReturnKeyReuseError,
    OutboundStateError,
    TicketNotFoundError,
)

_RETURN_SELECT = """
    SELECT r.return_id, r.warehouse_id, r.outbound_order_id, r.ticket_id,
           r.quantity, r.reason, r.idempotency_key, r.returned_by,
           r.created_at
      FROM shipyard_outbound_returns r
     WHERE r.outbound_order_id = :outbound_order_id
"""

# D-33: a ticket may hold at most one task in these states; everything else is
# finished history and may coexist with a fresh task.
_ACTIVE_TASK_STATUSES = [
    SHIPYARD_OUTBOUND_TASK_PENDING,
    SHIPYARD_OUTBOUND_TASK_OUTBOUND,
    SHIPYARD_OUTBOUND_TASK_EXCEPTION,
]


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def _decimal_text(value: Any) -> str:
    return format(Decimal(value), "f")


def _advisory_lock(db, key: str) -> None:
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": key},
    )


def _order(db, outbound_order_id: str, *, for_update: bool):
    lock = "FOR UPDATE" if for_update else ""
    return db.execute(
        text(
            f"""
            SELECT outbound_order_id, warehouse_id, outbound_order_no, status
              FROM shipyard_outbound_orders
             WHERE outbound_order_id = :outbound_order_id
             {lock}
            """  # nosec B608
        ),
        {"outbound_order_id": outbound_order_id},
    ).fetchone()


def _ticket(db, *, outbound_order_id: str, ticket_id: str, for_update: bool):
    """Ticket row plus whether it belongs to the order (through a task)."""
    lock = "FOR UPDATE OF c" if for_update else ""
    return db.execute(
        text(
            f"""
            SELECT c.ticket_id, c.ticket_no, c.status, c.on_hand_quantity,
                   c.received_quantity, c.assigned_bin_id,
                   c.location_path_snapshot,
                   EXISTS (
                       SELECT 1
                         FROM shipyard_outbound_tasks t
                        WHERE t.outbound_order_id = :outbound_order_id
                          AND t.ticket_id = c.ticket_id
                   ) AS in_order
              FROM shipyard_cargo_tickets c
             WHERE c.ticket_id = :ticket_id
             {lock}
            """  # nosec B608
        ),
        {"ticket_id": ticket_id, "outbound_order_id": outbound_order_id},
    ).fetchone()


def _return_by_key(db, *, outbound_order_id: str, idempotency_key: str):
    return db.execute(
        text(
            f"{_RETURN_SELECT} AND r.idempotency_key = :idempotency_key"  # nosec B608
        ),
        {
            "outbound_order_id": outbound_order_id,
            "idempotency_key": idempotency_key,
        },
    ).fetchone()


def _return_by_ticket(db, *, outbound_order_id: str, ticket_id: str):
    return db.execute(
        text(f"{_RETURN_SELECT} AND r.ticket_id = :ticket_id"),  # nosec B608
        {"outbound_order_id": outbound_order_id, "ticket_id": ticket_id},
    ).fetchone()


def _return_payload(return_row, ticket) -> dict[str, Any]:
    return {
        "return": {
            "return_id": str(return_row.return_id),
            "warehouse_id": return_row.warehouse_id,
            "outbound_order_id": str(return_row.outbound_order_id),
            "ticket_id": str(return_row.ticket_id),
            "ticket_no": ticket.ticket_no,
            "quantity": _decimal_text(return_row.quantity),
            "reason": return_row.reason,
            "returned_by": return_row.returned_by,
            "created_at": _iso(return_row.created_at),
        },
        "ticket": {
            "ticket_id": str(ticket.ticket_id),
            "ticket_no": ticket.ticket_no,
            "status": ticket.status,
            "on_hand_quantity": _decimal_text(ticket.on_hand_quantity),
        },
    }


def create_outbound_return(
    db,
    *,
    outbound_order_id: str,
    validated,
    returned_by: str,
) -> dict[str, Any]:
    # Serialise attempts on the same (order, ticket) so a concurrent duplicate
    # gets a typed 409 instead of a raw integrity error.
    _advisory_lock(
        db, f"{outbound_order_id}:{validated.ticket_id}:outbound-return"
    )
    order = _order(db, outbound_order_id, for_update=True)
    if order is None:
        raise OutboundOrderNotFoundError("正式出库单不存在")

    # Idempotent replay comes first: the same key must return the same record
    # even if the order has moved on (or been unloaded) since the first call.
    existing_key = _return_by_key(
        db,
        outbound_order_id=outbound_order_id,
        idempotency_key=validated.idempotency_key,
    )
    if existing_key is not None:
        if str(existing_key.ticket_id) != str(validated.ticket_id):
            raise OutboundReturnKeyReuseError(
                "该幂等键已用于另一张票货的退回",
                {
                    "idempotency_key": validated.idempotency_key,
                    "ticket_id": str(existing_key.ticket_id),
                },
            )
        return _return_payload(
            existing_key,
            _ticket(
                db,
                outbound_order_id=outbound_order_id,
                ticket_id=str(existing_key.ticket_id),
                for_update=False,
            ),
        )

    ticket = _ticket(
        db,
        outbound_order_id=outbound_order_id,
        ticket_id=str(validated.ticket_id),
        for_update=True,
    )
    if ticket is None:
        raise TicketNotFoundError(
            "票货不存在", {"ticket_id": str(validated.ticket_id)}
        )
    if not ticket.in_order:
        raise TicketNotFoundError(
            "该票货不属于此出库单",
            {
                "ticket_id": str(ticket.ticket_id),
                "outbound_order_id": outbound_order_id,
            },
        )

    # A second return of the same ticket is the useful answer, not "ticket is
    # not OUTBOUND": the ticket is already back in stock by then.
    existing_ticket = _return_by_ticket(
        db,
        outbound_order_id=outbound_order_id,
        ticket_id=str(ticket.ticket_id),
    )
    if existing_ticket is not None:
        raise OutboundReturnExistsError(
            "该票货已经退回入库，不能重复退回",
            {
                "return_id": str(existing_ticket.return_id),
                "ticket_id": str(ticket.ticket_id),
                "outbound_order_id": outbound_order_id,
            },
        )

    if order.status != SHIPYARD_OUTBOUND_ORDER_LOADED:
        raise OutboundOrderStateConflictError(
            "只有已装车的出库单可以退回入库",
            {
                "outbound_order_id": outbound_order_id,
                "outbound_order_no": order.outbound_order_no,
                "status": order.status,
            },
        )

    if ticket.status != SHIPYARD_TICKET_OUTBOUND:
        raise OutboundStateError(
            "只有已出库的票货可以退回入库",
            {
                "ticket_id": str(ticket.ticket_id),
                "ticket_no": ticket.ticket_no,
                "ticket_status": ticket.status,
            },
        )
    if Decimal(ticket.on_hand_quantity) != 0:
        raise OutboundStateError(
            "票货库存不为零，不能退回入库",
            {
                "ticket_id": str(ticket.ticket_id),
                "on_hand_quantity": _decimal_text(ticket.on_hand_quantity),
            },
        )

    last_outbound = db.execute(
        text(
            """
            SELECT quantity_delta
              FROM shipyard_stock_ledger
             WHERE ticket_id = :ticket_id
               AND source_type = :source_type
             ORDER BY ledger_id DESC
             LIMIT 1
            """
        ),
        {
            "ticket_id": str(ticket.ticket_id),
            "source_type": SHIPYARD_LEDGER_OUTBOUND,
        },
    ).fetchone()
    if last_outbound is None:
        raise OutboundStateError(
            "该票货没有出库流水，无法退回入库",
            {"ticket_id": str(ticket.ticket_id)},
        )
    quantity = -Decimal(last_outbound.quantity_delta)
    if quantity <= 0:
        raise OutboundStateError(
            "出库流水数量异常，无法退回入库",
            {
                "ticket_id": str(ticket.ticket_id),
                "quantity_delta": _decimal_text(last_outbound.quantity_delta),
            },
        )
    balance_after = Decimal(ticket.on_hand_quantity) + quantity
    if balance_after > Decimal(ticket.received_quantity):
        raise OutboundStateError(
            "退回后库存超过收货数量",
            {
                "ticket_id": str(ticket.ticket_id),
                "quantity": _decimal_text(quantity),
                "on_hand_quantity": _decimal_text(ticket.on_hand_quantity),
                "received_quantity": _decimal_text(ticket.received_quantity),
            },
        )

    inserted = db.execute(
        text(
            """
            INSERT INTO shipyard_outbound_returns
                (warehouse_id, outbound_order_id, ticket_id, quantity,
                 reason, idempotency_key, returned_by)
            VALUES
                (:warehouse_id, :outbound_order_id, :ticket_id, :quantity,
                 :reason, :idempotency_key, :returned_by)
             RETURNING return_id, created_at
            """
        ),
        {
            "warehouse_id": order.warehouse_id,
            "outbound_order_id": outbound_order_id,
            "ticket_id": str(ticket.ticket_id),
            "quantity": quantity,
            "reason": validated.reason,
            "idempotency_key": validated.idempotency_key,
            "returned_by": returned_by,
        },
    ).fetchone()
    updated = db.execute(
        text(
            """
            UPDATE shipyard_cargo_tickets
               SET on_hand_quantity = on_hand_quantity + :quantity,
                   status = :in_stock,
                   updated_at = NOW()
             WHERE ticket_id = :ticket_id
             RETURNING ticket_id, ticket_no, status, on_hand_quantity
            """
        ),
        {
            "quantity": quantity,
            "in_stock": SHIPYARD_TICKET_IN_STOCK,
            "ticket_id": str(ticket.ticket_id),
        },
    ).fetchone()
    # D-33: the ticket's live task becomes history and its pallets are back on
    # the floor. Both are needed before the normal allocation can pick it up.
    live_tasks = db.execute(
        text(
            """
            SELECT task_id, task_no, status
              FROM shipyard_outbound_tasks
             WHERE outbound_order_id = :outbound_order_id
               AND ticket_id = :ticket_id
               AND status = ANY(:active_statuses)
             ORDER BY created_at, task_no
             FOR UPDATE
            """
        ),
        {
            "outbound_order_id": outbound_order_id,
            "ticket_id": str(ticket.ticket_id),
            "active_statuses": _ACTIVE_TASK_STATUSES,
        },
    ).fetchall()
    if live_tasks:
        db.execute(
            text(
                """
                UPDATE shipyard_outbound_tasks
                   SET status = :returned, updated_at = NOW()
                 WHERE outbound_order_id = :outbound_order_id
                   AND ticket_id = :ticket_id
                   AND status = ANY(:active_statuses)
                """
            ),
            {
                "returned": SHIPYARD_OUTBOUND_TASK_RETURNED,
                "outbound_order_id": outbound_order_id,
                "ticket_id": str(ticket.ticket_id),
                "active_statuses": _ACTIVE_TASK_STATUSES,
            },
        )
    # D-33: the ticket's live task becomes history and its pallets are back on
    # the floor. Both are needed before the normal allocation can pick it up.
    # Only pallets that actually left the warehouse (OUTBOUND) are restored:
    # an EXCEPTION pallet was flagged at the dock (wrong part / damaged) and
    # its flag must survive the return, so it is deliberately left alone.
    restored_pallets = db.execute(
        text(
            """
            UPDATE shipyard_pallet_units
               SET status = :stored, updated_at = NOW()
             WHERE ticket_id = :ticket_id
               AND status = :outbound
            """
        ),
        {
            "stored": SHIPYARD_PALLET_STORED,
            "outbound": SHIPYARD_PALLET_OUTBOUND,
            "ticket_id": str(ticket.ticket_id),
        },
    ).rowcount
    db.execute(
        text(
            """
            INSERT INTO shipyard_stock_ledger
                (ticket_id, source_type, source_id, quantity_delta,
                 balance_after, warehouse_id, bin_id,
                 location_path_snapshot, actor)
            VALUES
                (:ticket_id, :source_type, :source_id, :quantity_delta,
                 :balance_after, :warehouse_id, :bin_id,
                 :location_path_snapshot, :actor)
            """
        ),
        {
            "ticket_id": str(ticket.ticket_id),
            "source_type": SHIPYARD_LEDGER_RETURN,
            "source_id": str(inserted.return_id),
            "quantity_delta": quantity,
            "balance_after": updated.on_hand_quantity,
            "warehouse_id": order.warehouse_id,
            "bin_id": ticket.assigned_bin_id,
            "location_path_snapshot": ticket.location_path_snapshot,
            "actor": returned_by,
        },
    )
    write_audit_log(
        db,
        action_type=ACTION_SHIPYARD_TICKET_RETURNED,
        entity_type="shipyard_cargo_ticket",
        entity_id=0,
        user_id=returned_by,
        warehouse_id=order.warehouse_id,
        device_id=validated.client_device_id,
        details={
            "return_id": str(inserted.return_id),
            "outbound_order_id": outbound_order_id,
            "outbound_order_no": order.outbound_order_no,
            "ticket_id": str(ticket.ticket_id),
            "ticket_no": ticket.ticket_no,
            "quantity": _decimal_text(quantity),
            "reason": validated.reason,
            "previous_ticket_status": ticket.status,
            "ticket_status": updated.status,
            "balance_after": _decimal_text(updated.on_hand_quantity),
            "ledger_source_id": str(inserted.return_id),
            "task_id": str(live_tasks[0].task_id) if live_tasks else None,
            "task_no": live_tasks[0].task_no if live_tasks else None,
            "previous_task_status": live_tasks[0].status if live_tasks else None,
            "task_status": SHIPYARD_OUTBOUND_TASK_RETURNED if live_tasks else None,
            "returned_task_ids": [
                str(task.task_id) for task in live_tasks
            ],
            "restored_pallet_count": restored_pallets,
        },
    )
    db.commit()
    return {
        "return": {
            "return_id": str(inserted.return_id),
            "warehouse_id": order.warehouse_id,
            "outbound_order_id": outbound_order_id,
            "ticket_id": str(ticket.ticket_id),
            "ticket_no": updated.ticket_no,
            "quantity": _decimal_text(quantity),
            "reason": validated.reason,
            "returned_by": returned_by,
            "created_at": _iso(inserted.created_at),
        },
        "ticket": {
            "ticket_id": str(updated.ticket_id),
            "ticket_no": updated.ticket_no,
            "status": updated.status,
            "on_hand_quantity": _decimal_text(updated.on_hand_quantity),
        },
    }
