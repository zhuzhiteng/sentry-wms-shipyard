"""Outbound reversal (出库撤销) and reversal resolution for shipyard tasks.

A reversal undoes one whole-ticket outbound confirmation: the outbound task
goes ``OUTBOUND -> REVERSED``, the cargo ticket becomes ``EXCEPTION`` (待处置)
and inventory is left exactly as it was -- no ``on_hand_quantity`` change, no
stock ledger row, no touch of the outbound order or its loading confirmation.

The reversal row is the operator trail. It stays ``ACTIVE`` until someone
resolves it by putting the stock back on the floor (``RESTOCKED``, writes one
positive ``RESTOCK`` ledger row) or by returning it to the customer
(``RETURNED``, ticket ``CANCELLED``, inventory untouched).
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import text

from constants import (
    ACTION_SHIPYARD_OUTBOUND_REVERSAL_RESTOCKED,
    ACTION_SHIPYARD_OUTBOUND_REVERSAL_RETURNED,
    ACTION_SHIPYARD_OUTBOUND_REVERSED,
    SHIPYARD_LEDGER_RESTOCK,
    SHIPYARD_OUTBOUND_ORDER_LOADED,
    SHIPYARD_OUTBOUND_REVERSAL_ACTIVE,
    SHIPYARD_OUTBOUND_REVERSAL_RESTOCKED,
    SHIPYARD_OUTBOUND_REVERSAL_RETURNED,
    SHIPYARD_OUTBOUND_TASK_OUTBOUND,
    SHIPYARD_OUTBOUND_TASK_REVERSED,
    SHIPYARD_PALLET_OUTBOUND,
    SHIPYARD_PALLET_STORED,
    SHIPYARD_TICKET_CANCELLED,
    SHIPYARD_TICKET_EXCEPTION,
    SHIPYARD_TICKET_IN_STOCK,
)
from services.audit_service import write_audit_log
from services.shipyard.errors import (
    OutboundOrderLoadedError,
    OutboundReversalExistsError,
    OutboundReversalNotActiveError,
    OutboundReversalNotFoundError,
    OutboundStateError,
    OutboundTaskNotOutboundError,
    OutboundTaskNotFoundError,
)

REVERSAL_STATUSES = (
    SHIPYARD_OUTBOUND_REVERSAL_ACTIVE,
    SHIPYARD_OUTBOUND_REVERSAL_RESTOCKED,
    SHIPYARD_OUTBOUND_REVERSAL_RETURNED,
)

_REVERSAL_SELECT = """
    SELECT r.reversal_id, r.warehouse_id, r.ticket_id, r.task_id,
           r.outbound_order_id, r.reason, r.reversed_by, r.created_at,
           r.status, r.resolved_by, r.resolved_at, r.note,
           t.ticket_no, o.outbound_order_no, k.task_no,
           k.planned_quantity,
           CASE WHEN r.status = 'ACTIVE'
                THEN FLOOR(
                    EXTRACT(EPOCH FROM (NOW() - r.created_at)) / 86400
                )::int
                ELSE NULL END AS pending_days
      FROM shipyard_outbound_reversals r
      JOIN shipyard_cargo_tickets t ON t.ticket_id = r.ticket_id
      JOIN shipyard_outbound_orders o
        ON o.outbound_order_id = r.outbound_order_id
      JOIN shipyard_outbound_tasks k ON k.task_id = r.task_id
"""


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def _decimal_text(value: Any) -> str:
    return format(Decimal(value), "f")


def _reversal_payload(row) -> dict[str, Any]:
    return {
        "reversal_id": str(row.reversal_id),
        "status": row.status,
        "warehouse_id": row.warehouse_id,
        "ticket_id": str(row.ticket_id),
        "ticket_no": row.ticket_no,
        "task_id": str(row.task_id),
        "task_no": row.task_no,
        "outbound_order_id": str(row.outbound_order_id),
        "outbound_order_no": row.outbound_order_no,
        "reason": row.reason,
        "reversed_by": row.reversed_by,
        "created_at": _iso(row.created_at),
        "resolved_by": row.resolved_by,
        "resolved_at": _iso(row.resolved_at),
        "note": row.note,
        "pending_days": row.pending_days,
        "planned_quantity": _decimal_text(row.planned_quantity),
    }


def _task_ticket(db, task_id: str, *, for_update: bool):
    lock = "FOR UPDATE OF t, c" if for_update else ""
    return db.execute(
        text(
            f"""
            SELECT t.task_id, t.task_no, t.status AS task_status,
                   t.planned_quantity, t.outbound_order_id,
                   c.ticket_id, c.ticket_no, c.status AS ticket_status,
                   c.on_hand_quantity, c.assigned_bin_id,
                   c.location_path_snapshot,
                   im.warehouse_id, o.outbound_order_no, o.status
                       AS order_status
              FROM shipyard_outbound_tasks t
              JOIN shipyard_cargo_tickets c ON c.ticket_id = t.ticket_id
              JOIN shipyard_outbound_orders o
                ON o.outbound_order_id = t.outbound_order_id
              JOIN shipyard_inbound_lines il
                ON il.line_id = c.inbound_line_id
              JOIN shipyard_inbound_manifests im
                ON im.manifest_id = il.manifest_id
             WHERE t.task_id = :task_id
             {lock}
            """  # nosec B608
        ),
        {"task_id": task_id},
    ).fetchone()


def _ticket(db, ticket_id: str, *, for_update: bool):
    lock = "FOR UPDATE" if for_update else ""
    return db.execute(
        text(
            f"""
            SELECT c.ticket_id, c.ticket_no, c.status, c.on_hand_quantity,
                   c.assigned_bin_id, c.location_path_snapshot,
                   im.warehouse_id
              FROM shipyard_cargo_tickets c
              JOIN shipyard_inbound_lines il
                ON il.line_id = c.inbound_line_id
              JOIN shipyard_inbound_manifests im
                ON im.manifest_id = il.manifest_id
             WHERE c.ticket_id = :ticket_id
             {lock}
            """  # nosec B608
        ),
        {"ticket_id": ticket_id},
    ).fetchone()


def _locked_reversal(db, reversal_id: str):
    row = db.execute(
        text(
            f"""
            {_REVERSAL_SELECT}
             WHERE r.reversal_id = :reversal_id
             FOR UPDATE OF r
            """  # nosec B608
        ),
        {"reversal_id": reversal_id},
    ).fetchone()
    if row is None:
        raise OutboundReversalNotFoundError("撤销单不存在")
    return row


def _advisory_lock(db, key: str) -> None:
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": key},
    )


def _ticket_summary(row) -> dict[str, Any]:
    return {
        "ticket_id": str(row.ticket_id),
        "ticket_no": row.ticket_no,
        "status": row.status,
        "on_hand_quantity": _decimal_text(row.on_hand_quantity),
    }


def get_outbound_reversal(db, reversal_id: str) -> dict[str, Any]:
    row = db.execute(
        text(f"{_REVERSAL_SELECT} WHERE r.reversal_id = :reversal_id"),  # nosec B608
        {"reversal_id": reversal_id},
    ).fetchone()
    if row is None:
        raise OutboundReversalNotFoundError("撤销单不存在")
    return _reversal_payload(row)


def list_outbound_reversals(
    db,
    *,
    warehouse_id: int,
    status: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    filters = ["r.warehouse_id = :warehouse_id"]
    params: dict[str, Any] = {"warehouse_id": warehouse_id}
    if status is not None:
        filters.append("r.status = :status")
        params["status"] = status
    where = " AND ".join(filters)
    total = db.execute(
        text(
            f"SELECT COUNT(*) FROM shipyard_outbound_reversals r WHERE {where}"  # nosec B608
        ),
        params,
    ).scalar()
    rows = db.execute(
        text(
            f"""
            {_REVERSAL_SELECT}
             WHERE {where}
             ORDER BY r.created_at DESC, r.reversal_id DESC
             LIMIT :limit OFFSET :offset
            """  # nosec B608
        ),
        {**params, "limit": limit, "offset": offset},
    ).fetchall()
    return {"items": [_reversal_payload(row) for row in rows], "total": int(total)}


def reverse_outbound_task(
    db,
    *,
    task_id: str,
    reason: str,
    reversed_by: str,
) -> dict[str, Any]:
    # Serialise concurrent reverse attempts on the same task so the UNIQUE
    # (task_id) below answers 409 instead of a raw integrity error.
    _advisory_lock(db, f"{task_id}:outbound-reverse")
    context = _task_ticket(db, task_id, for_update=True)
    if context is None:
        raise OutboundTaskNotFoundError("出库任务不存在")
    # A reversed task is no longer OUTBOUND, so the duplicate check has to
    # come first: "already reversed" is the useful answer, not "not outbound".
    existing = db.execute(
        text(
            """
            SELECT reversal_id, status
              FROM shipyard_outbound_reversals
             WHERE task_id = :task_id
            """
        ),
        {"task_id": task_id},
    ).fetchone()
    if existing is not None:
        raise OutboundReversalExistsError(
            "该出库任务已经撤销过，不能重复撤销",
            {
                "task_id": str(context.task_id),
                "reversal_id": str(existing.reversal_id),
                "status": existing.status,
            },
        )
    if context.task_status != SHIPYARD_OUTBOUND_TASK_OUTBOUND:
        raise OutboundTaskNotOutboundError(
            "只有已出库的任务可以撤销",
            {
                "task_id": str(context.task_id),
                "task_no": context.task_no,
                "status": context.task_status,
            },
        )
    # D-32: loading comes first in the undo order. A live loading confirmation
    # (or, defensively, the LOADED order status) blocks reversal until the
    # loading is voided; nothing below this gate changes.
    loading = db.execute(
        text(
            """
            SELECT 1
              FROM shipyard_outbound_loading_confirmations
             WHERE outbound_order_id = :outbound_order_id
               AND voided_at IS NULL
             LIMIT 1
            """
        ),
        {"outbound_order_id": str(context.outbound_order_id)},
    ).fetchone()
    if (
        context.order_status == SHIPYARD_OUTBOUND_ORDER_LOADED
        or loading is not None
    ):
        raise OutboundOrderLoadedError(
            "该出库单已装车，请先撤销装车",
            {
                "outbound_order_id": str(context.outbound_order_id),
                "outbound_order_no": context.outbound_order_no,
                "status": context.order_status,
            },
        )
    reversal = db.execute(
        text(
            """
            INSERT INTO shipyard_outbound_reversals
                (warehouse_id, ticket_id, task_id, outbound_order_id,
                 reason, reversed_by)
            VALUES
                (:warehouse_id, :ticket_id, :task_id, :outbound_order_id,
                 :reason, :reversed_by)
            RETURNING reversal_id
            """
        ),
        {
            "warehouse_id": context.warehouse_id,
            "ticket_id": str(context.ticket_id),
            "task_id": str(context.task_id),
            "outbound_order_id": str(context.outbound_order_id),
            "reason": reason,
            "reversed_by": reversed_by,
        },
    ).fetchone()
    # Inventory is deliberately untouched: no on_hand change, no ledger row.
    db.execute(
        text(
            """
            UPDATE shipyard_outbound_tasks
               SET status = :reversed, updated_at = NOW()
             WHERE task_id = :task_id
            """
        ),
        {
            "reversed": SHIPYARD_OUTBOUND_TASK_REVERSED,
            "task_id": str(context.task_id),
        },
    )
    db.execute(
        text(
            """
            UPDATE shipyard_cargo_tickets
               SET status = :exception, updated_at = NOW()
             WHERE ticket_id = :ticket_id
            """
        ),
        {
            "exception": SHIPYARD_TICKET_EXCEPTION,
            "ticket_id": str(context.ticket_id),
        },
    )
    write_audit_log(
        db,
        action_type=ACTION_SHIPYARD_OUTBOUND_REVERSED,
        entity_type="shipyard_outbound_task",
        entity_id=0,
        user_id=reversed_by,
        warehouse_id=context.warehouse_id,
        details={
            "reversal_id": str(reversal.reversal_id),
            "task_id": str(context.task_id),
            "task_no": context.task_no,
            "ticket_id": str(context.ticket_id),
            "ticket_no": context.ticket_no,
            "outbound_order_id": str(context.outbound_order_id),
            "outbound_order_no": context.outbound_order_no,
            "reason": reason,
            "previous_task_status": context.task_status,
            "task_status": SHIPYARD_OUTBOUND_TASK_REVERSED,
            "ticket_status": SHIPYARD_TICKET_EXCEPTION,
            "on_hand_quantity": _decimal_text(context.on_hand_quantity),
        },
    )
    db.commit()
    return {
        "reversal": get_outbound_reversal(db, str(reversal.reversal_id)),
        "task": {
            "task_id": str(context.task_id),
            "task_no": context.task_no,
            "status": SHIPYARD_OUTBOUND_TASK_REVERSED,
        },
    }


def _resolve(
    db,
    *,
    reversal_id: str,
    note: str | None,
    resolved_by: str,
    restock: bool,
) -> dict[str, Any]:
    _advisory_lock(db, f"{reversal_id}:outbound-reversal-resolve")
    reversal = _locked_reversal(db, reversal_id)
    if reversal.status != SHIPYARD_OUTBOUND_REVERSAL_ACTIVE:
        raise OutboundReversalNotActiveError(
            "撤销单已经处置，不能重复处置",
            {
                "reversal_id": str(reversal.reversal_id),
                "status": reversal.status,
            },
        )
    ticket = _ticket(db, str(reversal.ticket_id), for_update=True)
    if ticket is None:
        raise OutboundStateError(
            "撤销单对应的票货不存在",
            {"reversal_id": str(reversal.reversal_id)},
        )
    if ticket.status != SHIPYARD_TICKET_EXCEPTION:
        raise OutboundStateError(
            "票货不在待处置状态",
            {
                "ticket_id": str(ticket.ticket_id),
                "status": ticket.status,
            },
        )
    quantity = Decimal(reversal.planned_quantity)
    restored_pallets = None
    if restock:
        if Decimal(ticket.on_hand_quantity) != 0:
            raise OutboundStateError(
                "票货库存不为零，不能重新入库",
                {
                    "ticket_id": str(ticket.ticket_id),
                    "on_hand_quantity": _decimal_text(ticket.on_hand_quantity),
                },
            )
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
                "source_type": SHIPYARD_LEDGER_RESTOCK,
                "source_id": str(reversal.reversal_id),
                "quantity_delta": quantity,
                "balance_after": updated.on_hand_quantity,
                "warehouse_id": reversal.warehouse_id,
                "bin_id": ticket.assigned_bin_id,
                "location_path_snapshot": ticket.location_path_snapshot,
                "actor": resolved_by,
            },
        )
        new_status = SHIPYARD_OUTBOUND_REVERSAL_RESTOCKED
        action = ACTION_SHIPYARD_OUTBOUND_REVERSAL_RESTOCKED
        # D-33: the goods are physically back, so the pallets are on the floor
        # again and the ticket can be allocated to a later outbound order.
        # Only pallets that actually shipped (OUTBOUND) come back: an EXCEPTION
        # pallet was flagged at the dock and keeps that flag.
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
    else:
        updated = db.execute(
            text(
                """
                UPDATE shipyard_cargo_tickets
                   SET status = :cancelled, updated_at = NOW()
                 WHERE ticket_id = :ticket_id
                RETURNING ticket_id, ticket_no, status, on_hand_quantity
                """
            ),
            {
                "cancelled": SHIPYARD_TICKET_CANCELLED,
                "ticket_id": str(ticket.ticket_id),
            },
        ).fetchone()
        new_status = SHIPYARD_OUTBOUND_REVERSAL_RETURNED
        action = ACTION_SHIPYARD_OUTBOUND_REVERSAL_RETURNED
    db.execute(
        text(
            """
            UPDATE shipyard_outbound_reversals
               SET status = :status,
                   resolved_by = :resolved_by,
                   resolved_at = NOW(),
                   note = COALESCE(:note, note)
             WHERE reversal_id = :reversal_id
            """
        ),
        {
            "status": new_status,
            "resolved_by": resolved_by,
            "note": note,
            "reversal_id": str(reversal.reversal_id),
        },
    )
    write_audit_log(
        db,
        action_type=action,
        entity_type="shipyard_outbound_reversal",
        entity_id=0,
        user_id=resolved_by,
        warehouse_id=reversal.warehouse_id,
        details={
            "reversal_id": str(reversal.reversal_id),
            "task_id": str(reversal.task_id),
            "task_no": reversal.task_no,
            "ticket_id": str(ticket.ticket_id),
            "ticket_no": ticket.ticket_no,
            "outbound_order_no": reversal.outbound_order_no,
            "previous_status": SHIPYARD_OUTBOUND_REVERSAL_ACTIVE,
            "status": new_status,
            "previous_ticket_status": ticket.status,
            "ticket_status": updated.status,
            "quantity": _decimal_text(quantity) if restock else None,
            "restored_pallet_count": restored_pallets,
            "note": note,
        },
    )
    db.commit()
    return {
        "reversal": get_outbound_reversal(db, str(reversal.reversal_id)),
        "ticket": _ticket_summary(updated),
    }


def restock_outbound_reversal(
    db,
    *,
    reversal_id: str,
    note: str | None,
    resolved_by: str,
) -> dict[str, Any]:
    return _resolve(
        db,
        reversal_id=reversal_id,
        note=note,
        resolved_by=resolved_by,
        restock=True,
    )


def return_outbound_reversal(
    db,
    *,
    reversal_id: str,
    note: str | None,
    resolved_by: str,
) -> dict[str, Any]:
    return _resolve(
        db,
        reversal_id=reversal_id,
        note=note,
        resolved_by=resolved_by,
        restock=False,
    )
