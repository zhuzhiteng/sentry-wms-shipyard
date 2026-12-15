"""Shipyard cycle counts (盘点): sessions, lines, approval and adjustment.

A count is opened for one first-level zone (D-14). Every countable ticket of
that zone -- ``IN_STOCK`` / ``PARTIAL`` with stock on hand -- gets one line
that snapshots its book quantity. Operators record the counted quantity while
the session is ``DRAFT``; submitting locks the detail; approving turns each
difference against the *current* book quantity into one ``ADJUSTMENT`` stock
ledger row and writes the counted quantity back to the ticket (D-15). The
session itself never touches outbound or inbound flows (D-17) and cancelling
never writes a ledger row (D-16).
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import text

from constants import (
    ACTION_SHIPYARD_COUNT_APPROVED,
    ACTION_SHIPYARD_COUNT_CANCELLED,
    ACTION_SHIPYARD_COUNT_CREATED,
    ACTION_SHIPYARD_COUNT_SUBMITTED,
    SHIPYARD_COUNT_APPROVED,
    SHIPYARD_COUNT_CANCELLED,
    SHIPYARD_COUNT_DRAFT,
    SHIPYARD_COUNT_SUBMITTED,
    SHIPYARD_LEDGER_ADJUSTMENT,
    SHIPYARD_TICKET_IN_STOCK,
    SHIPYARD_TICKET_PARTIAL,
)
from services.audit_service import write_audit_log
from services.shipyard.errors import (
    CountLinesIncompleteError,
    CountNotEditableError,
    CountStateConflictError,
    CountWouldGoNegativeError,
    InvalidCountLineError,
    ShipyardCountNotFoundError,
    ZoneNotFoundError,
)

COUNT_STATUSES = (
    SHIPYARD_COUNT_DRAFT,
    SHIPYARD_COUNT_SUBMITTED,
    SHIPYARD_COUNT_APPROVED,
    SHIPYARD_COUNT_CANCELLED,
)

# Only stock that is physically on the floor can be counted (D-14).
COUNTABLE_TICKET_STATUSES = (SHIPYARD_TICKET_IN_STOCK, SHIPYARD_TICKET_PARTIAL)

_SESSION_SELECT = """
    SELECT s.count_id, s.warehouse_id, s.zone_id, s.status, s.note,
           s.created_by, s.created_at, s.submitted_by, s.submitted_at,
           s.resolved_by, s.resolved_at,
           z.zone_code, z.zone_name,
           (SELECT COUNT(*)::int
              FROM shipyard_count_lines l
             WHERE l.count_id = s.count_id) AS line_count,
           (SELECT COUNT(*)::int
              FROM shipyard_count_lines l
             WHERE l.count_id = s.count_id
               AND l.variance_quantity IS NOT NULL
               AND l.variance_quantity <> 0) AS variance_count
      FROM shipyard_count_sessions s
      JOIN zones z ON z.zone_id = s.zone_id
"""

_LINE_SELECT = """
    SELECT l.line_id, l.ticket_id, l.bin_id, l.location_path_snapshot,
           l.expected_quantity, l.counted_quantity, l.variance_quantity,
           l.note, c.ticket_no
      FROM shipyard_count_lines l
      JOIN shipyard_cargo_tickets c ON c.ticket_id = l.ticket_id
"""


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def _decimal_text(value: Any) -> str | None:
    if value is None:
        return None
    return format(Decimal(value), "f")


def _advisory_lock(db, key: str) -> None:
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": key},
    )


def _session_payload(row) -> dict[str, Any]:
    return {
        "count_id": str(row.count_id),
        "warehouse_id": row.warehouse_id,
        "zone_id": row.zone_id,
        "zone_code": row.zone_code,
        "zone_name": row.zone_name,
        "status": row.status,
        "note": row.note,
        "line_count": int(row.line_count),
        "variance_count": int(row.variance_count),
        "created_by": row.created_by,
        "created_at": _iso(row.created_at),
        "submitted_by": row.submitted_by,
        "submitted_at": _iso(row.submitted_at),
        "resolved_by": row.resolved_by,
        "resolved_at": _iso(row.resolved_at),
    }


def _line_payload(row) -> dict[str, Any]:
    return {
        "line_id": str(row.line_id),
        "ticket_id": str(row.ticket_id),
        "ticket_no": row.ticket_no,
        "bin_id": row.bin_id,
        "location_path": row.location_path_snapshot,
        "expected_quantity": _decimal_text(row.expected_quantity),
        "counted_quantity": _decimal_text(row.counted_quantity),
        "variance_quantity": _decimal_text(row.variance_quantity),
        "note": row.note,
    }


def _session_row(db, *, warehouse_id: int, count_id: str, for_update: bool):
    lock = "FOR UPDATE OF s" if for_update else ""
    row = db.execute(
        text(
            f"""
            {_SESSION_SELECT}
             WHERE s.count_id = :count_id
               AND s.warehouse_id = :warehouse_id
             {lock}
            """  # nosec B608
        ),
        {"count_id": count_id, "warehouse_id": warehouse_id},
    ).fetchone()
    if row is None:
        raise ShipyardCountNotFoundError("盘点单不存在")
    return row


def _lines(db, count_id: str) -> list[dict[str, Any]]:
    rows = db.execute(
        text(f"{_LINE_SELECT} WHERE l.count_id = :count_id ORDER BY c.ticket_no"),  # nosec B608
        {"count_id": count_id},
    ).fetchall()
    return [_line_payload(row) for row in rows]


def get_count(db, *, warehouse_id: int, count_id: str) -> dict[str, Any]:
    session = _session_row(db, warehouse_id=warehouse_id, count_id=count_id, for_update=False)
    return {"session": _session_payload(session), "lines": _lines(db, count_id)}


def list_counts(
    db,
    *,
    warehouse_id: int,
    status: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    filters = ["s.warehouse_id = :warehouse_id"]
    params: dict[str, Any] = {"warehouse_id": warehouse_id}
    if status is not None:
        filters.append("s.status = :status")
        params["status"] = status
    where = " AND ".join(filters)
    total = db.execute(
        text(
            f"SELECT COUNT(*) FROM shipyard_count_sessions s WHERE {where}"  # nosec B608
        ),
        params,
    ).scalar()
    rows = db.execute(
        text(
            f"""
            {_SESSION_SELECT}
             WHERE {where}
             ORDER BY s.created_at DESC, s.count_id DESC
             LIMIT :limit OFFSET :offset
            """  # nosec B608
        ),
        {**params, "limit": limit, "offset": offset},
    ).fetchall()
    return {"items": [_session_payload(row) for row in rows], "total": int(total)}


def create_count(
    db,
    *,
    warehouse_id: int,
    zone_id: int,
    note: str | None,
    created_by: str,
) -> dict[str, Any]:
    zone = db.execute(
        text(
            """
            SELECT zone_id, warehouse_id, zone_code, zone_name
              FROM zones
             WHERE zone_id = :zone_id
            """
        ),
        {"zone_id": zone_id},
    ).fetchone()
    if zone is None or zone.warehouse_id != warehouse_id:
        raise ZoneNotFoundError(
            "区域不存在或不属于该仓库",
            {"zone_id": zone_id, "warehouse_id": warehouse_id},
        )

    created = db.execute(
        text(
            """
            INSERT INTO shipyard_count_sessions
                (warehouse_id, zone_id, note, created_by)
            VALUES
                (:warehouse_id, :zone_id, :note, :created_by)
            RETURNING count_id
            """
        ),
        {
            "warehouse_id": warehouse_id,
            "zone_id": zone_id,
            "note": note,
            "created_by": created_by,
        },
    ).fetchone()

    # Snapshot the countable tickets of the zone. Their warehouse is taken
    # from the inbound manifest, the location from the assigned bin, so a
    # ticket parked outside the zone is never counted.
    inserted = db.execute(
        text(
            """
            INSERT INTO shipyard_count_lines
                (count_id, ticket_id, bin_id, location_path_snapshot,
                 expected_quantity)
            SELECT :count_id, c.ticket_id, c.assigned_bin_id,
                   c.location_path_snapshot, c.on_hand_quantity
              FROM shipyard_cargo_tickets c
              JOIN shipyard_inbound_lines il
                ON il.line_id = c.inbound_line_id
              JOIN shipyard_inbound_manifests im
                ON im.manifest_id = il.manifest_id
              JOIN bins b ON b.bin_id = c.assigned_bin_id
             WHERE im.warehouse_id = :warehouse_id
               AND b.zone_id = :zone_id
               AND c.status IN ('IN_STOCK', 'PARTIAL')
               AND c.on_hand_quantity > 0
             ORDER BY c.ticket_no
            """
        ),
        {"count_id": str(created.count_id), "warehouse_id": warehouse_id, "zone_id": zone_id},
    ).rowcount

    write_audit_log(
        db,
        action_type=ACTION_SHIPYARD_COUNT_CREATED,
        entity_type="shipyard_count",
        entity_id=0,
        user_id=created_by,
        warehouse_id=warehouse_id,
        details={
            "count_id": str(created.count_id),
            "warehouse_id": warehouse_id,
            "zone_id": zone_id,
            "zone_code": zone.zone_code,
            "zone_name": zone.zone_name,
            "line_count": int(inserted),
            "note": note,
        },
    )
    db.commit()
    return get_count(db, warehouse_id=warehouse_id, count_id=str(created.count_id))


def update_count_lines(
    db,
    *,
    warehouse_id: int,
    count_id: str,
    lines: list[Any],
) -> dict[str, Any]:
    # Serialise edits and the DRAFT -> SUBMITTED hop on the same count.
    _advisory_lock(db, f"{count_id}:count-lines")
    session = _session_row(db, warehouse_id=warehouse_id, count_id=count_id, for_update=True)
    if session.status != SHIPYARD_COUNT_DRAFT:
        raise CountNotEditableError(
            "盘点单不在草稿状态，不能录入实盘数",
            {"count_id": str(session.count_id), "status": session.status},
        )

    line_ids = [str(entry.line_id) for entry in lines]
    if len(set(line_ids)) != len(line_ids):
        duplicates = sorted({value for value in line_ids if line_ids.count(value) > 1})
        raise InvalidCountLineError(
            "同一行在同一请求里重复出现",
            {"count_id": str(session.count_id), "line_ids": duplicates},
        )

    known = {
        str(row.line_id)
        for row in db.execute(
            text("SELECT line_id FROM shipyard_count_lines WHERE count_id = :count_id"),
            {"count_id": str(session.count_id)},
        ).fetchall()
    }
    for line_id in line_ids:
        if line_id not in known:
            raise InvalidCountLineError(
                "该行不属于此盘点单",
                {"count_id": str(session.count_id), "line_id": line_id},
            )

    for entry in lines:
        has_note = "note" in entry.model_fields_set
        db.execute(
            text(
                """
                UPDATE shipyard_count_lines
                   SET counted_quantity = :counted_quantity,
                       note = CASE WHEN :set_note THEN :note ELSE note END
                 WHERE line_id = :line_id
                   AND count_id = :count_id
                """
            ),
            {
                "counted_quantity": entry.counted_quantity,
                "set_note": has_note,
                "note": entry.note,
                "line_id": str(entry.line_id),
                "count_id": str(session.count_id),
            },
        )

    # Recording quantities is a DRAFT-only edit: the audit trail for a count
    # is its four state transitions (created / submitted / approved /
    # cancelled), so a bulk edit does not add a row of its own.
    db.commit()
    return get_count(db, warehouse_id=warehouse_id, count_id=str(session.count_id))


def submit_count(
    db,
    *,
    warehouse_id: int,
    count_id: str,
    submitted_by: str,
) -> dict[str, Any]:
    _advisory_lock(db, f"{count_id}:count-lines")
    session = _session_row(db, warehouse_id=warehouse_id, count_id=count_id, for_update=True)
    if session.status != SHIPYARD_COUNT_DRAFT:
        raise CountStateConflictError(
            "只有草稿状态的盘点单可以提交",
            {"count_id": str(session.count_id), "status": session.status},
        )

    missing_rows = db.execute(
        text(
            """
            SELECT line_id
              FROM shipyard_count_lines
             WHERE count_id = :count_id
               AND counted_quantity IS NULL
             ORDER BY line_id
            """
        ),
        {"count_id": str(session.count_id)},
    ).fetchall()
    if missing_rows:
        raise CountLinesIncompleteError(
            "仍有盘点行未录入实盘数，不能提交",
            {
                "count_id": str(session.count_id),
                "missing_lines": len(missing_rows),
                "line_ids": [str(row.line_id) for row in missing_rows[:50]],
            },
        )

    db.execute(
        text(
            """
            UPDATE shipyard_count_sessions
               SET status = :status,
                   submitted_by = :submitted_by,
                   submitted_at = NOW()
             WHERE count_id = :count_id
            """
        ),
        {
            "status": SHIPYARD_COUNT_SUBMITTED,
            "submitted_by": submitted_by,
            "count_id": str(session.count_id),
        },
    )
    write_audit_log(
        db,
        action_type=ACTION_SHIPYARD_COUNT_SUBMITTED,
        entity_type="shipyard_count",
        entity_id=0,
        user_id=submitted_by,
        warehouse_id=warehouse_id,
        details={
            "count_id": str(session.count_id),
            "zone_id": session.zone_id,
            "zone_code": session.zone_code,
            "previous_status": SHIPYARD_COUNT_DRAFT,
            "status": SHIPYARD_COUNT_SUBMITTED,
            "line_count": int(session.line_count),
        },
    )
    db.commit()
    return get_count(db, warehouse_id=warehouse_id, count_id=str(session.count_id))


def approve_count(
    db,
    *,
    warehouse_id: int,
    count_id: str,
    approved_by: str,
) -> dict[str, Any]:
    _advisory_lock(db, f"{count_id}:count-approve")
    session = _session_row(db, warehouse_id=warehouse_id, count_id=count_id, for_update=True)
    if session.status != SHIPYARD_COUNT_SUBMITTED:
        raise CountStateConflictError(
            "只有已提交的盘点单可以确认调整",
            {"count_id": str(session.count_id), "status": session.status},
        )

    rows = db.execute(
        text(
            """
            SELECT l.line_id, l.ticket_id, l.expected_quantity,
                   l.counted_quantity, l.bin_id, l.location_path_snapshot,
                   c.ticket_no, c.status AS ticket_status,
                   c.on_hand_quantity, c.assigned_bin_id,
                   c.location_path_snapshot AS ticket_location_path
              FROM shipyard_count_lines l
              JOIN shipyard_cargo_tickets c ON c.ticket_id = l.ticket_id
             WHERE l.count_id = :count_id
             ORDER BY c.ticket_no
             FOR UPDATE OF l, c
            """
        ),
        {"count_id": str(session.count_id)},
    ).fetchall()

    applied: list[dict[str, Any]] = []
    skipped = 0
    for row in rows:
        if row.counted_quantity is None:
            # submit_count already refuses this; keep the guard because a
            # direct DB edit must not turn into a silent no-op.
            raise CountLinesIncompleteError(
                "仍有盘点行未录入实盘数，不能确认",
                {"count_id": str(session.count_id), "line_ids": [str(row.line_id)]},
            )
        if row.ticket_status not in COUNTABLE_TICKET_STATUSES:
            # D-17: the ticket left the floor while counting. Its book
            # quantity is no longer the counted one, so applying the
            # difference would corrupt the outbound result.
            raise CountStateConflictError(
                "盘点期间该票货已不在库，不能按此实盘数调整",
                {
                    "count_id": str(session.count_id),
                    "line_id": str(row.line_id),
                    "ticket_id": str(row.ticket_id),
                    "ticket_no": row.ticket_no,
                    "status": row.ticket_status,
                },
            )

        counted = Decimal(row.counted_quantity)
        current = Decimal(row.on_hand_quantity)
        variance = counted - current
        if variance == 0:
            db.execute(
                text(
                    """
                    UPDATE shipyard_count_lines
                       SET variance_quantity = 0
                     WHERE line_id = :line_id
                    """
                ),
                {"line_id": str(row.line_id)},
            )
            skipped += 1
            continue

        new_balance = current + variance
        if new_balance < 0:
            # Unreachable through the API (counted >= 0), but a negative
            # counted quantity written directly must answer 409 instead of
            # tripping the ledger's balance_after >= 0 CHECK.
            raise CountWouldGoNegativeError(
                "调整后库存会为负，不能确认",
                {
                    "count_id": str(session.count_id),
                    "line_id": str(row.line_id),
                    "ticket_id": str(row.ticket_id),
                    "ticket_no": row.ticket_no,
                    "variance": _decimal_text(variance),
                    "on_hand_quantity": _decimal_text(new_balance),
                },
            )

        db.execute(
            text(
                """
                UPDATE shipyard_cargo_tickets
                   SET on_hand_quantity = :quantity,
                       updated_at = NOW()
                 WHERE ticket_id = :ticket_id
                """
            ),
            {"quantity": new_balance, "ticket_id": str(row.ticket_id)},
        )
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
                "ticket_id": str(row.ticket_id),
                "source_type": SHIPYARD_LEDGER_ADJUSTMENT,
                "source_id": str(row.line_id),
                "quantity_delta": variance,
                "balance_after": new_balance,
                "warehouse_id": warehouse_id,
                "bin_id": row.assigned_bin_id,
                "location_path_snapshot": row.ticket_location_path,
                "actor": approved_by,
            },
        )
        db.execute(
            text(
                """
                UPDATE shipyard_count_lines
                   SET variance_quantity = :variance
                 WHERE line_id = :line_id
                """
            ),
            {"variance": variance, "line_id": str(row.line_id)},
        )
        applied.append(
            {
                "line_id": str(row.line_id),
                "ticket_no": row.ticket_no,
                "variance": _decimal_text(variance),
                "on_hand_quantity": _decimal_text(new_balance),
            }
        )

    db.execute(
        text(
            """
            UPDATE shipyard_count_sessions
               SET status = :status,
                   resolved_by = :resolved_by,
                   resolved_at = NOW()
             WHERE count_id = :count_id
            """
        ),
        {
            "status": SHIPYARD_COUNT_APPROVED,
            "resolved_by": approved_by,
            "count_id": str(session.count_id),
        },
    )
    write_audit_log(
        db,
        action_type=ACTION_SHIPYARD_COUNT_APPROVED,
        entity_type="shipyard_count",
        entity_id=0,
        user_id=approved_by,
        warehouse_id=warehouse_id,
        details={
            "count_id": str(session.count_id),
            "zone_id": session.zone_id,
            "zone_code": session.zone_code,
            "previous_status": SHIPYARD_COUNT_SUBMITTED,
            "status": SHIPYARD_COUNT_APPROVED,
            "line_count": len(rows),
            "applied": applied,
            "skipped": skipped,
        },
    )
    db.commit()
    payload = get_count(db, warehouse_id=warehouse_id, count_id=str(session.count_id))
    return {"session": payload["session"], "applied": applied, "skipped": skipped}


def cancel_count(
    db,
    *,
    warehouse_id: int,
    count_id: str,
    cancelled_by: str,
) -> dict[str, Any]:
    _advisory_lock(db, f"{count_id}:count-lines")
    session = _session_row(db, warehouse_id=warehouse_id, count_id=count_id, for_update=True)
    if session.status not in (SHIPYARD_COUNT_DRAFT, SHIPYARD_COUNT_SUBMITTED):
        raise CountStateConflictError(
            "只有草稿或已提交的盘点单可以取消",
            {"count_id": str(session.count_id), "status": session.status},
        )

    previous_status = session.status
    db.execute(
        text(
            """
            UPDATE shipyard_count_sessions
               SET status = :status,
                   resolved_by = :resolved_by,
                   resolved_at = NOW()
             WHERE count_id = :count_id
            """
        ),
        {
            "status": SHIPYARD_COUNT_CANCELLED,
            "resolved_by": cancelled_by,
            "count_id": str(session.count_id),
        },
    )
    # Cancelling never writes a stock ledger row (D-16).
    write_audit_log(
        db,
        action_type=ACTION_SHIPYARD_COUNT_CANCELLED,
        entity_type="shipyard_count",
        entity_id=0,
        user_id=cancelled_by,
        warehouse_id=warehouse_id,
        details={
            "count_id": str(session.count_id),
            "zone_id": session.zone_id,
            "zone_code": session.zone_code,
            "previous_status": previous_status,
            "status": SHIPYARD_COUNT_CANCELLED,
            "line_count": int(session.line_count),
        },
    )
    db.commit()
    return get_count(db, warehouse_id=warehouse_id, count_id=str(session.count_id))
