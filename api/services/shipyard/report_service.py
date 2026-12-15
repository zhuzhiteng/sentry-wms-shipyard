"""Shipyard read-only report aggregates (报表, D-22 / B34).

All seven endpoints answer in one round trip: the aggregation happens here, in
SQL, and never in the admin client on a page of rows (D-22). Nothing in this
module writes -- reports must leave tickets, ledger and exception lines
untouched. No money columns exist on purpose (D-22).

Calibers worth remembering:
- "待收货" is a ticket in ``EXPECTED``/``PARTIAL`` with ``received < declared``.
- "未到货" rows are aggregated per inbound line (B39): one line may own several
  tickets after a split, and the row must not repeat or double count them.
- "缺件" is a shortage state that is still open: ``PENDING_REPORT``, ``REPORTED``,
  ``IN_TRANSIT`` or ``PARTIAL_REPLENISHMENT`` (``NONE``/``REPLENISHED`` closed).
- "按船号库存" only lists ships that still hold stock (``on_hand_quantity > 0``);
  ``pallet_count`` counts every pallet unit of those tickets.
- "在时率" compares the *first* receipt date with the manifest's expected
  arrival date; a missing expected date is excluded from both ends.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from sqlalchemy import text

_DEFAULT_DAYS = 30
_MAX_DAYS = 365

PENDING_TICKET_STATUSES = ("EXPECTED", "PARTIAL")
OPEN_SHORTAGE_STATUSES = (
    "PENDING_REPORT",
    "REPORTED",
    "IN_TRANSIT",
    "PARTIAL_REPLENISHMENT",
)

# Every report scopes tickets through their manifest, which owns warehouse_id.
_TICKET_SCOPE = """
      FROM shipyard_cargo_tickets t
      JOIN shipyard_inbound_lines l ON l.line_id = t.inbound_line_id
      JOIN shipyard_inbound_manifests m ON m.manifest_id = l.manifest_id
     WHERE m.warehouse_id = :warehouse_id
"""


def _decimal_text(value: Any) -> str:
    if value is None:
        return "0.000"
    if isinstance(value, Decimal):
        return f"{value:.3f}"
    return f"{Decimal(str(value)):.3f}"


def _iso(value) -> str | None:
    return value.isoformat() if value is not None else None


def _in_clause(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{value}'" for value in values)


def _as_of(db) -> str:
    return db.execute(text("SELECT CURRENT_DATE::text")).fetchone()[0]


def receiving_summary(db, *, warehouse_id: int) -> dict[str, Any]:
    row = db.execute(
        text(
            f"""
            SELECT
                (SELECT COUNT(*)
                   FROM shipyard_cargo_tickets t
                   JOIN shipyard_inbound_lines l
                     ON l.line_id = t.inbound_line_id
                   JOIN shipyard_inbound_manifests m
                     ON m.manifest_id = l.manifest_id
                  WHERE m.warehouse_id = :warehouse_id
                    AND t.status IN ({_in_clause(PENDING_TICKET_STATUSES)}))
                    AS pending_ticket_count,
                (SELECT COUNT(DISTINCT r.ticket_id)
                   FROM shipyard_receipts r
                   JOIN shipyard_cargo_tickets t ON t.ticket_id = r.ticket_id
                   JOIN shipyard_inbound_lines l
                     ON l.line_id = t.inbound_line_id
                   JOIN shipyard_inbound_manifests m
                     ON m.manifest_id = l.manifest_id
                  WHERE m.warehouse_id = :warehouse_id
                    AND r.received_at >= CURRENT_DATE
                    AND r.received_at < CURRENT_DATE + 1)
                    AS received_ticket_count_today,
                (SELECT COUNT(*)
                   FROM shipyard_cargo_tickets t
                   JOIN shipyard_inbound_lines l
                     ON l.line_id = t.inbound_line_id
                   JOIN shipyard_inbound_manifests m
                     ON m.manifest_id = l.manifest_id
                  WHERE m.warehouse_id = :warehouse_id
                    AND t.shortage_status IN (
                        {_in_clause(OPEN_SHORTAGE_STATUSES)}))
                    AS shortage_ticket_count,
                (SELECT COUNT(*)
                   FROM shipyard_cargo_tickets t
                   JOIN shipyard_inbound_lines l
                     ON l.line_id = t.inbound_line_id
                   JOIN shipyard_inbound_manifests m
                     ON m.manifest_id = l.manifest_id
                  WHERE m.warehouse_id = :warehouse_id
                    AND t.shortage_status = 'PARTIAL_REPLENISHMENT')
                    AS partial_replenishment_ticket_count,
                (SELECT COUNT(*)
                   FROM shipyard_receipt_exceptions e
                  WHERE e.warehouse_id = :warehouse_id
                    AND e.status = 'OPEN') AS open_exception_count
            """
        ),
        {"warehouse_id": warehouse_id},
    ).fetchone()
    return {
        "as_of": _as_of(db),
        "pending_ticket_count": int(row.pending_ticket_count),
        "received_ticket_count_today": int(row.received_ticket_count_today),
        "shortage_ticket_count": int(row.shortage_ticket_count),
        "partial_replenishment_ticket_count": int(
            row.partial_replenishment_ticket_count
        ),
        "open_exception_count": int(row.open_exception_count),
    }


def undelivered_report(
    db, *, warehouse_id: int, limit: int, offset: int
) -> dict[str, Any]:
    params = {"warehouse_id": warehouse_id, "limit": limit, "offset": offset}
    pending = f"""
        t.declared_quantity - t.received_quantity
    """
    overdue = """
        CASE WHEN m.expected_arrival_date IS NULL THEN NULL
             ELSE GREATEST(0, CURRENT_DATE - m.expected_arrival_date)
        END
    """
    filters = f"""
        {_TICKET_SCOPE}
          AND t.status <> 'CANCELLED'
    """
    totals = db.execute(
        text(
            f"""
            SELECT COUNT(*) AS pending_ticket_count,
                   COALESCE(SUM({pending}), 0) AS pending_quantity,
                   COUNT(*) FILTER (
                       WHERE m.expected_arrival_date IS NOT NULL
                         AND m.expected_arrival_date < CURRENT_DATE
                   ) AS overdue_ticket_count
              FROM shipyard_cargo_tickets t
              JOIN shipyard_inbound_lines l ON l.line_id = t.inbound_line_id
              JOIN shipyard_inbound_manifests m
                ON m.manifest_id = l.manifest_id
             WHERE m.warehouse_id = :warehouse_id
               AND t.status IN ({_in_clause(PENDING_TICKET_STATUSES)})
               AND t.received_quantity < t.declared_quantity
            """
        ),
        {"warehouse_id": warehouse_id},
    ).fetchone()
    rows = db.execute(
        text(
            f"""
            SELECT l.source_row_no, m.manifest_no, l.delivery_note_no,
                   l.manufacturer_name, l.ship_no, l.engineering_no,
                   l.material_code, l.item_name, l.unit,
                   SUM(t.declared_quantity) AS declared_quantity,
                   SUM(t.received_quantity) AS received_quantity,
                   SUM({pending}) AS pending_quantity,
                   m.expected_arrival_date, {overdue} AS overdue_days
            {filters}
             GROUP BY l.line_id, m.manifest_id
            HAVING SUM(t.declared_quantity - t.received_quantity) > 0
             ORDER BY overdue_days DESC NULLS LAST,
                      m.expected_arrival_date NULLS LAST,
                      m.manifest_no, l.ship_no, l.source_row_no
             LIMIT :limit OFFSET :offset
            """
        ),
        params,
    ).fetchall()
    items = [
        {
            "manifest_no": row.manifest_no,
            "delivery_note_no": row.delivery_note_no,
            "manufacturer_name": row.manufacturer_name,
            "ship_no": row.ship_no,
            "engineering_no": row.engineering_no,
            "material_code": row.material_code,
            "item_name": row.item_name,
            "unit": row.unit,
            "declared_quantity": _decimal_text(row.declared_quantity),
            "received_quantity": _decimal_text(row.received_quantity),
            "pending_quantity": _decimal_text(row.pending_quantity),
            "expected_arrival_date": _iso(row.expected_arrival_date),
            "overdue_days": (
                int(row.overdue_days) if row.overdue_days is not None else None
            ),
        }
        for row in rows
    ]
    return {
        "items": items,
        "totals": {
            "pending_ticket_count": int(totals.pending_ticket_count),
            "pending_quantity": _decimal_text(totals.pending_quantity),
            "overdue_ticket_count": int(totals.overdue_ticket_count),
        },
        "limit": limit,
        "offset": offset,
    }


def outbound_summary(db, *, warehouse_id: int) -> dict[str, Any]:
    row = db.execute(
        text(
            """
            SELECT
                (SELECT COUNT(*)
                   FROM shipyard_outbound_tasks k
                   JOIN shipyard_outbound_orders o
                     ON o.outbound_order_id = k.outbound_order_id
                  WHERE o.warehouse_id = :warehouse_id
                    AND k.status = 'PENDING') AS pending_task_count,
                COUNT(*) FILTER (WHERE o.status = 'IN_PROGRESS')
                    AS in_progress_order_count,
                COUNT(*) FILTER (WHERE o.status = 'PARTIAL')
                    AS partial_order_count,
                COUNT(*) FILTER (WHERE o.status = 'OUTBOUND')
                    AS outbound_order_count,
                COUNT(*) FILTER (WHERE o.status = 'LOADED')
                    AS loaded_order_count,
                (SELECT COUNT(*)
                   FROM shipyard_outbound_order_lines ol
                   JOIN shipyard_outbound_orders o2
                     ON o2.outbound_order_id = ol.outbound_order_id
                  WHERE o2.warehouse_id = :warehouse_id
                    AND ol.status = 'SHORTAGE') AS shortage_line_count
              FROM shipyard_outbound_orders o
             WHERE o.warehouse_id = :warehouse_id
            """
        ),
        {"warehouse_id": warehouse_id},
    ).fetchone()
    return {
        "as_of": _as_of(db),
        "pending_task_count": int(row.pending_task_count),
        "in_progress_order_count": int(row.in_progress_order_count),
        "partial_order_count": int(row.partial_order_count),
        "outbound_order_count": int(row.outbound_order_count),
        "loaded_order_count": int(row.loaded_order_count),
        "shortage_line_count": int(row.shortage_line_count),
    }


def inventory_by_ship(db, *, warehouse_id: int) -> dict[str, Any]:
    rows = db.execute(
        text(
            """
            SELECT ship_no,
                   COUNT(*)::int AS ticket_count,
                   COALESCE(SUM(pallet_count), 0)::int AS pallet_count,
                   COALESCE(SUM(on_hand_quantity), 0) AS on_hand_quantity
              FROM (
                   SELECT l.ship_no, t.ticket_id, t.on_hand_quantity,
                          (SELECT COUNT(*)
                             FROM shipyard_pallet_units p
                            WHERE p.ticket_id = t.ticket_id) AS pallet_count
                     FROM shipyard_cargo_tickets t
                     JOIN shipyard_inbound_lines l
                       ON l.line_id = t.inbound_line_id
                     JOIN shipyard_inbound_manifests m
                       ON m.manifest_id = l.manifest_id
                    WHERE m.warehouse_id = :warehouse_id
                      AND t.on_hand_quantity > 0
              ) s
             GROUP BY ship_no
             ORDER BY ship_no
            """
        ),
        {"warehouse_id": warehouse_id},
    ).fetchall()
    ships = [
        {
            "ship_no": row.ship_no,
            "ticket_count": int(row.ticket_count),
            "pallet_count": int(row.pallet_count),
            "on_hand_quantity": _decimal_text(row.on_hand_quantity),
        }
        for row in rows
    ]
    return {
        "as_of": _as_of(db),
        "ships": ships,
        "totals": {
            "ship_count": len(ships),
            "ticket_count": sum(ship["ticket_count"] for ship in ships),
            "pallet_count": sum(ship["pallet_count"] for ship in ships),
            "on_hand_quantity": _decimal_text(
                sum(
                    (Decimal(ship["on_hand_quantity"]) for ship in ships),
                    Decimal("0"),
                )
            ),
        },
    }


def exception_aging(db, *, warehouse_id: int) -> dict[str, Any]:
    rows = db.execute(
        text(
            """
            SELECT e.exception_id, e.manifest_id, m.manifest_no,
                   e.created_at,
                   CURRENT_DATE - e.created_at::date AS open_days,
                   (SELECT COUNT(*)
                      FROM shipyard_receipt_exception_lines l
                     WHERE l.exception_id = e.exception_id
                       AND l.line_kind = 'MATERIAL') AS material_line_count,
                   (SELECT COALESCE(SUM(l.rejected_quantity), 0)
                      FROM shipyard_receipt_exception_lines l
                     WHERE l.exception_id = e.exception_id
                       AND l.line_kind = 'MATERIAL') AS rejected_quantity,
                   (SELECT array_agg(DISTINCT l.manufacturer_name)
                      FROM shipyard_receipt_exception_lines l
                     WHERE l.exception_id = e.exception_id
                       AND l.manufacturer_name IS NOT NULL) AS manufacturer_names
              FROM shipyard_receipt_exceptions e
              JOIN shipyard_inbound_manifests m
                ON m.manifest_id = e.manifest_id
             WHERE e.warehouse_id = :warehouse_id
               AND e.status = 'OPEN'
             ORDER BY open_days DESC, e.created_at
            """
        ),
        {"warehouse_id": warehouse_id},
    ).fetchall()
    items = [
        {
            "exception_id": str(row.exception_id),
            "manifest_no": row.manifest_no,
            "manufacturer_names": (
                list(row.manufacturer_names) if row.manufacturer_names else None
            ),
            "open_days": int(row.open_days),
            "created_at": _iso(row.created_at),
            "material_line_count": int(row.material_line_count),
            "rejected_quantity": _decimal_text(row.rejected_quantity),
        }
        for row in rows
    ]
    return {"items": items, "total": len(items)}


def count_accuracy(
    db, *, warehouse_id: int, days: int = _DEFAULT_DAYS
) -> dict[str, Any]:
    if days < 1 or days > _MAX_DAYS:
        raise ValueError("days out of range")
    params = {"warehouse_id": warehouse_id, "days": days}
    window = "created_at >= CURRENT_DATE - CAST(:days AS int) + 1"
    row = db.execute(
        text(
            f"""
            SELECT
                (SELECT COUNT(*)
                   FROM shipyard_count_sessions s
                  WHERE s.warehouse_id = :warehouse_id
                    AND {window}) AS session_count,
                (SELECT COUNT(*)
                   FROM shipyard_count_lines l
                   JOIN shipyard_count_sessions s
                     ON s.count_id = l.count_id
                  WHERE s.warehouse_id = :warehouse_id
                    AND {window}
                    AND COALESCE(l.variance_quantity, 0) <> 0)
                    AS variance_line_count,
                (SELECT COALESCE(SUM(ABS(l.variance_quantity)), 0)
                   FROM shipyard_count_lines l
                   JOIN shipyard_count_sessions s
                     ON s.count_id = l.count_id
                  WHERE s.warehouse_id = :warehouse_id
                    AND {window}
                    AND COALESCE(l.variance_quantity, 0) <> 0)
                    AS variance_quantity_total,
                (SELECT COUNT(*)
                   FROM shipyard_stock_ledger g
                  WHERE g.warehouse_id = :warehouse_id
                    AND g.source_type = 'ADJUSTMENT'
                    AND {window}) AS adjustment_ledger_count
            """
        ),
        params,
    ).fetchone()
    return {
        "days": days,
        "as_of": _as_of(db),
        "session_count": int(row.session_count),
        "variance_line_count": int(row.variance_line_count),
        "variance_quantity_total": _decimal_text(row.variance_quantity_total),
        "adjustment_ledger_count": int(row.adjustment_ledger_count),
    }


def quality_report(db, *, warehouse_id: int) -> dict[str, Any]:
    rows = db.execute(
        text(
            f"""
            WITH ticket_scope AS (
                SELECT l.manufacturer_name, t.ticket_id, t.declared_quantity,
                       t.received_quantity, t.shortage_status,
                       m.expected_arrival_date,
                       (SELECT MIN(r.received_at)
                          FROM shipyard_receipts r
                         WHERE r.ticket_id = t.ticket_id) AS first_receipt_at
                  FROM shipyard_cargo_tickets t
                  JOIN shipyard_inbound_lines l
                    ON l.line_id = t.inbound_line_id
                  JOIN shipyard_inbound_manifests m
                    ON m.manifest_id = l.manifest_id
                 WHERE m.warehouse_id = :warehouse_id
            ),
            mismatch_scope AS (
                SELECT manufacturer_name, COUNT(*)::int AS mismatch_count
                  FROM shipyard_label_mismatches
                 WHERE warehouse_id = :warehouse_id
                 GROUP BY manufacturer_name
            )
            SELECT s.manufacturer_name,
                   COUNT(*) FILTER (WHERE s.received_quantity > 0)::int
                       AS received_ticket_count,
                   COUNT(*) FILTER (
                       WHERE s.shortage_status IN (
                           {_in_clause(OPEN_SHORTAGE_STATUSES)})
                   )::int AS shortage_ticket_count,
                   COALESCE(SUM(
                       CASE WHEN s.shortage_status IN (
                                {_in_clause(OPEN_SHORTAGE_STATUSES)})
                            THEN s.declared_quantity - s.received_quantity
                       END
                   ), 0) AS shortage_quantity,
                   COALESCE(MAX(ms.mismatch_count), 0)::int
                       AS label_mismatch_count,
                   COUNT(*) FILTER (
                       WHERE s.first_receipt_at IS NOT NULL
                         AND s.expected_arrival_date IS NOT NULL
                         AND s.first_receipt_at::date <= s.expected_arrival_date
                   )::int AS on_time_ticket_count,
                   COUNT(*) FILTER (
                       WHERE s.first_receipt_at IS NOT NULL
                         AND s.expected_arrival_date IS NOT NULL
                         AND s.first_receipt_at::date > s.expected_arrival_date
                   )::int AS late_ticket_count
              FROM ticket_scope s
              LEFT JOIN mismatch_scope ms
                ON ms.manufacturer_name IS NOT DISTINCT FROM s.manufacturer_name
             GROUP BY s.manufacturer_name
             ORDER BY s.manufacturer_name
            """
        ),
        {"warehouse_id": warehouse_id},
    ).fetchall()
    manufacturers = []
    for row in rows:
        on_time = int(row.on_time_ticket_count)
        late = int(row.late_ticket_count)
        denominator = on_time + late
        manufacturers.append(
            {
                "manufacturer_name": row.manufacturer_name,
                "received_ticket_count": int(row.received_ticket_count),
                "shortage_ticket_count": int(row.shortage_ticket_count),
                "shortage_quantity": _decimal_text(row.shortage_quantity),
                "label_mismatch_count": int(row.label_mismatch_count),
                "on_time_ticket_count": on_time,
                "late_ticket_count": late,
                "on_time_rate": (
                    f"{on_time / denominator:.4f}" if denominator else None
                ),
            }
        )
    return {"as_of": _as_of(db), "manufacturers": manufacturers}
